"""e-Gov 法令 API v2 の law_full_text（XML由来JSON木）を Markdown に変換する。

方針:
- 条文の文字は変えない。見出し記号・アンカー・目次・ヘッダ表・リンクの付加のみ。
- 条見出し直前に <a name="art-709"></a> 形式の安定アンカーを置く。
  附則の条は本則と番号が重なるため suppl-{n}-art-{num} と名前空間を分ける。
- 表は Markdown 表（見出し行は空）に。結合セル等がある表は HTML 表に。
- 図・様式は e-Gov の添付ファイルへのリンクに。添付がないものはその旨を表示。
- 未知タグは子要素をそのまま描画し、統計に記録する（文字を落とさない）。
- 大きい法令向けに、編・章・附則・別表単位のセグメント分割に対応する。
"""
from __future__ import annotations

import html
import json
import re
from collections import Counter
from dataclasses import dataclass, field

SPLIT_THRESHOLD_BYTES = 400 * 1024   # GitHub 表示上限 500KiB に対する分割判定
SEGMENT_TARGET_BYTES = 340 * 1024    # 分割後1ファイルの目安

LAW_TYPE_JA = {
    "Constitution": "憲法", "Act": "法律", "CabinetOrder": "政令",
    "ImperialOrder": "勅令", "MinisterialOrdinance": "府省令", "Rule": "規則",
}
LAW_TYPE_SLUG = {
    "Constitution": "constitution", "Act": "act", "CabinetOrder": "cabinet-order",
    "ImperialOrder": "imperial-order", "MinisterialOrdinance": "ministerial-ordinance",
    "Rule": "rule",
}

def normalize_law_type(law_type: str) -> str:
    """'Act,CabinetOrder' のような複合種別は先頭を主種別とする。"""
    return (law_type or "").split(",")[0].strip()


STRUCTURE_TAGS = {"Part", "Chapter", "Section", "Subsection", "Division"}
TITLE_TAGS = {"PartTitle", "ChapterTitle", "SectionTitle", "SubsectionTitle", "DivisionTitle"}
ATTACHMENT_TAGS = {"Fig": "図", "Style": "様式", "Format": "様式"}


def _children(node: dict) -> list:
    return node.get("children") or []


def _attr(node: dict) -> dict:
    return node.get("attr") or {}


def text_of(node) -> str:
    """配下の全テキストを連結する（Rt=ルビ読みは除く）。"""
    if isinstance(node, str):
        return node
    if not isinstance(node, dict):
        return ""
    if node.get("tag") == "Rt":
        return ""
    return "".join(text_of(c) for c in _children(node))


def escape_md(text: str) -> str:
    return text.replace("\\", "\\\\").replace("<", "&lt;").replace(">", "&gt;")


def escape_cell(text: str) -> str:
    return escape_md(text).replace("|", "\\|").replace("\n", "<br>")


def estimate_bytes(node) -> int:
    """描画後サイズの粗い見積もり（分割判定用）。"""
    if isinstance(node, str):
        return len(node.encode("utf-8"))
    if not isinstance(node, dict):
        return 0
    total = sum(estimate_bytes(c) for c in _children(node))
    tag = node.get("tag")
    if tag == "Article":
        total += 90
    elif tag in STRUCTURE_TAGS or tag in ("SupplProvision",):
        total += 60
    elif tag == "TableColumn":
        total += 10
    return total


@dataclass
class RenderStats:
    articles: int = 0
    anchors: list[str] = field(default_factory=list)
    tables_md: int = 0
    tables_html: int = 0
    figures: int = 0
    figures_missing: int = 0
    unknown_tags: Counter = field(default_factory=Counter)
    bytes: int = 0

    @property
    def needs_split(self) -> bool:
        return self.bytes > SPLIT_THRESHOLD_BYTES


@dataclass
class Segment:
    seg_id: str            # ファイル名の素（例: part-3, suppl, appdx-1）
    title: str
    nodes: list
    depth: int = 0         # 描画時の見出し深さオフセット
    body: str = ""         # 描画後 Markdown
    in_readme: bool = False


@dataclass
class TocEntry:
    depth: int
    title: str
    anchor: str
    article_range: str
    segment_id: str = ""


@dataclass
class RenderedLaw:
    frontmatter: str
    header: str
    toc: list[TocEntry]
    segments: list[Segment]
    stats: RenderStats
    title: str
    law_id: str


class Renderer:
    def __init__(self, revision_id: str = "", attached_srcs: set[str] | None = None):
        self.stats = RenderStats()
        self.revision_id = revision_id
        self.attached_srcs = attached_srcs
        self._anchor_seen: Counter = Counter()
        self._suppl_index = 0
        self._appdx_index = 0
        self._structure_seq: Counter = Counter()
        self.toc: list[TocEntry] = []

    def _unique_anchor(self, base: str) -> str:
        self._anchor_seen[base] += 1
        anchor = base if self._anchor_seen[base] == 1 else f"{base}-{self._anchor_seen[base]}"
        self.stats.anchors.append(anchor)
        return anchor

    @staticmethod
    def _article_num_slug(num: str) -> str:
        return re.sub(r"[^0-9A-Za-z]+", "-", str(num)).strip("-")

    # ---------- 添付ファイル ----------
    def attachment_md(self, node: dict) -> str:
        src = _attr(node).get("src", "")
        label = ATTACHMENT_TAGS.get(node.get("tag"), "図")
        if not src or (self.attached_srcs is not None and src not in self.attached_srcs):
            self.stats.figures_missing += 1
            return f"（{label}：e-Gov に画像なし）"
        self.stats.figures += 1
        name = src.rsplit("/", 1)[-1]
        url = f"https://laws.e-gov.go.jp/api/2/attachment/{self.revision_id}?src={src}"
        return f"[{name}]({url})"

    # ---------- インライン ----------
    def inline(self, node) -> str:
        if isinstance(node, str):
            return escape_md(node)
        if not isinstance(node, dict):
            return ""
        tag = node.get("tag")
        if tag == "Ruby":
            base = "".join(self.inline(c) for c in _children(node)
                           if not (isinstance(c, dict) and c.get("tag") == "Rt"))
            rt = "".join(text_of(c) for c in _children(node)
                         if isinstance(c, dict) and c.get("tag") == "Rt")
            return f"<ruby>{base}<rt>{escape_md(rt)}</rt></ruby>" if rt else base
        if tag == "Rt":
            return ""
        if tag in ATTACHMENT_TAGS:
            return self.attachment_md(node)
        return "".join(self.inline(c) for c in _children(node))

    def _sentence_text(self, node: dict) -> str:
        parts = []
        for c in _children(node):
            if isinstance(c, dict) and c.get("tag") == "Column":
                parts.append(self.inline(c).strip())
            else:
                parts.append(self.inline(c))
        return "　".join(p for p in parts if p != "") if len(parts) > 1 else "".join(parts)

    # ---------- 表 ----------
    def render_table(self, node: dict) -> list[str]:
        rows: list[list[dict]] = []
        merged = False

        def collect(n):
            nonlocal merged
            if not isinstance(n, dict):
                return
            if n.get("tag") == "TableRow":
                cells = [c for c in _children(n)
                         if isinstance(c, dict) and c.get("tag") == "TableColumn"]
                for cell in cells:
                    a = _attr(cell)
                    if int(a.get("colspan", 1) or 1) > 1 or int(a.get("rowspan", 1) or 1) > 1:
                        merged = True
                rows.append(cells)
                return
            for c in _children(n):
                collect(c)

        collect(node)
        if not rows:
            return []
        width = max(len(r) for r in rows)
        if merged or any(len(r) != width for r in rows):
            self.stats.tables_html += 1
            lines = ["<table>"]
            for r in rows:
                lines.append("<tr>")
                for cell in r:
                    a = _attr(cell)
                    attrs = ""
                    if int(a.get("colspan", 1) or 1) > 1:
                        attrs += f' colspan="{a["colspan"]}"'
                    if int(a.get("rowspan", 1) or 1) > 1:
                        attrs += f' rowspan="{a["rowspan"]}"'
                    lines.append(f"<td{attrs}>{html.escape(text_of(cell).strip())}</td>")
                lines.append("</tr>")
            lines.append("</table>")
            return lines
        self.stats.tables_md += 1
        lines = ["| " + " | ".join("" for _ in range(width)) + " |",
                 "|" + "---|" * width]
        for r in rows:
            lines.append("| " + " | ".join(escape_cell(text_of(c).strip()) for c in r) + " |")
        return lines

    # ---------- ブロック ----------
    def render_blocks(self, nodes, depth: int, in_suppl: int) -> list[str]:
        lines: list[str] = []
        for node in nodes:
            lines.extend(self.render_node(node, depth, in_suppl))
        return lines

    def render_node(self, node, depth: int, in_suppl: int) -> list[str]:
        if isinstance(node, str):
            t = node.strip()
            return [escape_md(t), ""] if t else []
        if not isinstance(node, dict):
            return []
        tag = node.get("tag")

        if tag in ("Law", "LawBody", "MainProvision"):
            return self.render_blocks(_children(node), depth, in_suppl)
        if tag in ("LawNum", "LawTitle", "TOC"):
            return []
        if tag == "EnactStatement":
            return [escape_md(text_of(node).strip()), ""]
        if tag == "Preamble":
            anchor = self._unique_anchor("preamble")
            self.toc.append(TocEntry(0, "前文", anchor, ""))
            return [f'<a name="{anchor}"></a>', "", "## 前文", ""] + \
                self.render_blocks(_children(node), depth, in_suppl)
        if tag in STRUCTURE_TAGS:
            return self._render_structure(node, depth, in_suppl)
        if tag in TITLE_TAGS:  # 分割で単独になった編・章・節のタイトル
            level = min(2 + depth, 6)
            return [f"{'#' * level} {escape_md(text_of(node).strip())}", ""]
        if tag == "Article":
            return self._render_article(node, depth, in_suppl)
        if tag == "Paragraph":
            return self._render_paragraph(node, depth, in_suppl)
        if tag in ("Item", "Subitem1", "Subitem2", "Subitem3", "Subitem4", "Subitem5"):
            level = {"Item": 0, "Subitem1": 1, "Subitem2": 2, "Subitem3": 3,
                     "Subitem4": 4, "Subitem5": 5}[tag]
            return self._render_item(node, level, depth, in_suppl)
        if tag == "SupplProvision":
            return self._render_suppl(node, depth)
        if tag.startswith("Appdx") or tag.startswith("SupplProvisionAppdx"):
            return self._render_appdx(node, depth, in_suppl)
        if tag == "TableStruct":
            lines = []
            for c in _children(node):
                if isinstance(c, dict) and c.get("tag") == "TableStructTitle":
                    lines += [f"**{escape_md(text_of(c).strip())}**", ""]
                elif isinstance(c, dict) and c.get("tag") == "Table":
                    lines += self.render_table(c) + [""]
                else:  # Remarks（備考）等を落とさない
                    lines += self.render_node(c, depth, in_suppl)
            return lines
        if tag == "Table":
            return self.render_table(node) + [""]
        if tag in ("FigStruct", "StyleStruct", "FormatStruct"):
            lines = []
            for c in _children(node):
                if isinstance(c, dict) and c.get("tag") in ATTACHMENT_TAGS:
                    lines += [self.attachment_md(c), ""]
                else:
                    lines += self.render_node(c, depth, in_suppl)
            return lines
        if tag in ATTACHMENT_TAGS:
            return [self.attachment_md(node), ""]
        if tag in ("List", "Sublist1", "Sublist2", "Sublist3"):
            lines = []
            for c in _children(node):
                if isinstance(c, dict) and (c.get("tag") or "").endswith("Sentence"):
                    lines += [f"- {self._sentence_text(c).strip()}", ""]
                else:
                    lines += self.render_node(c, depth, in_suppl)
            return lines
        if tag in ("NoteStruct", "Remarks"):
            lines = []
            for c in _children(node):
                if isinstance(c, dict) and (c.get("tag") or "").endswith("Label"):
                    lines += [f"**{escape_md(text_of(c).strip())}**", ""]
                else:
                    lines += self.render_node(c, depth, in_suppl)
            return lines

        self.stats.unknown_tags[tag] += 1
        children = _children(node)
        if children and all(isinstance(c, str) for c in children):
            t = "".join(children).strip()
            return [escape_md(t), ""] if t else []
        return self.render_blocks(children, depth, in_suppl)

    def _article_range(self, node: dict) -> str:
        titles = []

        def walk(n):
            if isinstance(n, dict):
                if n.get("tag") == "Article":
                    for c in _children(n):
                        if isinstance(c, dict) and c.get("tag") == "ArticleTitle":
                            titles.append(text_of(c).strip())
                    return
                for c in _children(n):
                    walk(c)

        walk(node)
        if not titles:
            return ""
        if titles[0] == titles[-1]:
            return f"（{titles[0]}）"
        last = titles[-1]
        if "から" in last:
            last = last.split("から", 1)[1].replace("まで", "").strip()
        return f"（{titles[0]}〜{last}）"

    def _render_structure(self, node: dict, depth: int, in_suppl: int) -> list[str]:
        tag = node["tag"]
        title = ""
        rest = []
        for c in _children(node):
            if isinstance(c, dict) and c.get("tag") in TITLE_TAGS and not title:
                title = text_of(c).strip()
            else:
                rest.append(c)
        self._structure_seq[tag] += 1
        prefix = {"Part": "part", "Chapter": "chap", "Section": "sec",
                  "Subsection": "subsec", "Division": "div"}[tag]
        anchor = self._unique_anchor(f"{prefix}-{self._structure_seq[tag]}")
        level = min(2 + depth, 6)
        if tag in ("Part", "Chapter") and not in_suppl:
            self.toc.append(TocEntry(depth, title, anchor, self._article_range(node)))
        lines = [f'<a name="{anchor}"></a>', "", f"{'#' * level} {escape_md(title)}", ""]
        lines += self.render_blocks(rest, depth + 1, in_suppl)
        return lines

    def _render_article(self, node: dict, depth: int, in_suppl: int) -> list[str]:
        self.stats.articles += 1
        caption = title = ""
        rest = []
        for c in _children(node):
            if isinstance(c, dict) and c.get("tag") == "ArticleCaption":
                caption = text_of(c).strip()
            elif isinstance(c, dict) and c.get("tag") == "ArticleTitle":
                title = text_of(c).strip()
            else:
                rest.append(c)
        num = self._article_num_slug(_attr(node).get("Num", ""))
        base = f"suppl-{in_suppl}-art-{num}" if in_suppl else f"art-{num}"
        anchor = self._unique_anchor(base)
        heading = title + caption if caption else title
        level = min(max(3, 2 + depth), 6)
        lines = [f'<a name="{anchor}"></a>', "", f"{'#' * level} {escape_md(heading)}", ""]
        lines += self.render_blocks(rest, depth, in_suppl)
        return lines

    def _render_paragraph(self, node: dict, depth: int, in_suppl: int) -> list[str]:
        caption = num = ""
        body_parts: list[str] = []
        rest = []
        for c in _children(node):
            if not isinstance(c, dict):
                continue
            t = c.get("tag")
            if t == "ParagraphCaption":
                caption = text_of(c).strip()
            elif t == "ParagraphNum":
                num = text_of(c).strip()
            elif t == "ParagraphSentence":
                body_parts.append(self._sentence_text(c).strip())
            else:
                rest.append(c)
        lines: list[str] = []
        if caption:
            lines += [f"**{escape_md(caption)}**", ""]
        body = "".join(body_parts)
        if body:
            prefix = f"{escape_md(num)}　" if num else ""
            lines += [prefix + body, ""]
        lines += self.render_blocks(rest, depth, in_suppl)
        return lines

    def _render_item(self, node: dict, level: int, depth: int, in_suppl: int) -> list[str]:
        title = body = ""
        rest = []
        for c in _children(node):
            if not isinstance(c, dict):
                continue
            t = c.get("tag") or ""
            if t.endswith("Title"):
                title = text_of(c).strip()
            elif t.endswith("Sentence"):
                body = self._sentence_text(c).strip()
            else:
                rest.append(c)
        indent = "  " * level
        head = f"{escape_md(title)}　" if title else ""
        lines = [f"{indent}- {head}{body}".rstrip(), ""]
        for c in rest:
            sub = self.render_node(c, depth, in_suppl)
            lines += [("  " * (level + 1) + s) if s else s for s in sub]
        return lines

    def _render_suppl(self, node: dict, depth: int) -> list[str]:
        self._suppl_index += 1
        idx = self._suppl_index
        label = "附　則"
        rest = []
        for c in _children(node):
            if isinstance(c, dict) and c.get("tag") == "SupplProvisionLabel":
                label = text_of(c).strip() or label
            else:
                rest.append(c)
        amend = _attr(node).get("AmendLawNum", "")
        extract = _attr(node).get("Extract") == "true"
        heading = label
        if amend:
            heading += f"（{amend}{'　抄' if extract else ''}）"
        elif extract:
            heading += "　抄"
        anchor = self._unique_anchor(f"suppl-{idx}")
        self.toc.append(TocEntry(0, heading, anchor, ""))
        lines = [f'<a name="{anchor}"></a>', "", f"## {escape_md(heading)}", ""]
        lines += self.render_blocks(rest, 1, idx)
        return lines

    def _render_appdx(self, node: dict, depth: int, in_suppl: int) -> list[str]:
        self._appdx_index += 1
        title = related = ""
        rest = []
        for c in _children(node):
            if not isinstance(c, dict):
                continue
            t = c.get("tag") or ""
            if t.endswith("Title") and not title:
                title = text_of(c).strip()
            elif t == "RelatedArticleNum":
                related = text_of(c).strip()
            else:
                rest.append(c)
        heading = (title or "別表") + related
        anchor = self._unique_anchor(f"appdx-{self._appdx_index}")
        self.toc.append(TocEntry(0, heading, anchor, ""))
        lines = [f'<a name="{anchor}"></a>', "", f"## {escape_md(heading)}", ""]
        lines += self.render_blocks(rest, 1, in_suppl)
        return lines


# ---------- セグメント分割計画 ----------

def _node_title(node: dict) -> str:
    for c in _children(node):
        if isinstance(c, dict) and (c.get("tag") in TITLE_TAGS
                                    or (c.get("tag") or "").endswith("Title")):
            return text_of(c).strip()
    return ""


def plan_segments(data: dict) -> list[Segment]:
    """法令木を編・章・附則・別表単位のセグメントに分ける（描画前）。"""
    root = data["law_full_text"]
    body = root
    for c in _children(root):
        if isinstance(c, dict) and c.get("tag") == "LawBody":
            body = c
    units: list[Segment] = []
    counters: Counter = Counter()

    def next_id(kind: str) -> str:
        counters[kind] += 1
        return f"{kind}-{counters[kind]}" if counters[kind] > 1 or kind in ("part", "chap", "appdx") else kind

    def add_main(nodes: list) -> None:
        if nodes:
            units.append(Segment(next_id("main"), "本則", nodes))

    for child in _children(body):
        if not isinstance(child, dict):
            continue
        tag = child.get("tag")
        if tag == "MainProvision":
            pending: list = []
            for sub in _children(child):
                stag = sub.get("tag") if isinstance(sub, dict) else None
                if stag == "Part":
                    add_main(pending); pending = []
                    units.append(Segment(next_id("part"), _node_title(sub), [sub]))
                elif stag == "Chapter":
                    add_main(pending); pending = []
                    units.append(Segment(next_id("chap"), _node_title(sub), [sub]))
                else:
                    pending.append(sub)
            add_main(pending)
        elif tag == "SupplProvision":
            units.append(Segment("suppl", "附則", [child]))
        elif tag.startswith("Appdx") or tag.startswith("SupplProvisionAppdx"):
            units.append(Segment(next_id("appdx"), _node_title(child) or "別表", [child]))
        elif tag in ("LawNum", "LawTitle", "TOC"):
            continue
        else:
            units.append(Segment(next_id("main"), "前文等", [child]))

    # 附則はまとめてからサイズで割る
    merged: list[Segment] = []
    suppl_nodes: list = []
    for seg in units:
        if seg.seg_id == "suppl":
            suppl_nodes.extend(seg.nodes)
        else:
            if suppl_nodes:
                merged.append(Segment("suppl", "附則", suppl_nodes)); suppl_nodes = []
            merged.append(seg)
    if suppl_nodes:
        merged.append(Segment("suppl", "附則", suppl_nodes))

    result: list[Segment] = []
    for seg in merged:
        result.extend(_split_segment(seg))
    # ID の重複を解消
    seen: Counter = Counter()
    for seg in result:
        seen[seg.seg_id] += 1
        if seen[seg.seg_id] > 1:
            seg.seg_id = f"{seg.seg_id}-{seen[seg.seg_id]}"
    return result


def _split_segment(seg: Segment) -> list[Segment]:
    size = sum(estimate_bytes(n) for n in seg.nodes)
    if size <= SEGMENT_TARGET_BYTES:
        return [seg]
    # 単一の構造ノードなら子単位に割る
    if len(seg.nodes) == 1 and isinstance(seg.nodes[0], dict) \
            and seg.nodes[0].get("tag") in STRUCTURE_TAGS:
        node = seg.nodes[0]
        title_nodes = [c for c in _children(node)
                       if isinstance(c, dict) and c.get("tag") in TITLE_TAGS]
        children = [c for c in _children(node)
                    if not (isinstance(c, dict) and c.get("tag") in TITLE_TAGS)]
        groups = _chunk_nodes(children)
        if title_nodes and groups:
            groups[0] = title_nodes + groups[0]
        if len(groups) <= 1:
            return [seg]
        out = []
        for i, group in enumerate(groups, 1):
            title = seg.title
            first_title = _node_title(group[0]) if group and isinstance(group[0], dict) else ""
            if first_title:
                title = f"{seg.title}　{first_title}"
            out.append(Segment(f"{seg.seg_id}-{i}", title, group,
                               depth=seg.depth + 1))
        return out
    # 複数ノードはサイズでチャンク化
    groups = _chunk_nodes(seg.nodes)
    if len(groups) <= 1:
        return [seg]
    return [Segment(f"{seg.seg_id}-{i}" if i > 1 else seg.seg_id,
                    seg.title, group, depth=seg.depth)
            for i, group in enumerate(groups, 1)]


def _chunk_nodes(nodes: list) -> list[list]:
    groups: list[list] = []
    current: list = []
    current_size = 0
    for node in nodes:
        size = estimate_bytes(node)
        if current and current_size + size > SEGMENT_TARGET_BYTES:
            groups.append(current)
            current, current_size = [], 0
        current.append(node)
        current_size += size
    if current:
        groups.append(current)
    # まだ大きい単一ノードは再帰的に割る
    out: list[list] = []
    for group in groups:
        if len(group) == 1 and estimate_bytes(group[0]) > SEGMENT_TARGET_BYTES \
                and isinstance(group[0], dict) \
                and group[0].get("tag") in STRUCTURE_TAGS:
            seg = Segment("x", _node_title(group[0]), group)
            for sub in _split_segment(seg):
                out.append(sub.nodes)
        else:
            out.append(group)
    return out


# ---------- 法令全体 ----------

def _yaml_str(value) -> str:
    if value is None:
        return "null"
    return json.dumps(str(value), ensure_ascii=False)


def render_law(data: dict, *, repo_slug: str = "newbie1223/laws-jp",
               law_top_path: str = "") -> RenderedLaw:
    law_info = data.get("law_info") or {}
    rev = data.get("revision_info") or {}
    law_id = law_info.get("law_id", "")
    title = rev.get("law_title", "")
    law_type = rev.get("law_type") or law_info.get("law_type", "")

    attached = data.get("attached_files_info") or {}
    attached_srcs = None
    if attached.get("attached_files") is not None:
        attached_srcs = {f.get("src") for f in attached["attached_files"]}
    renderer = Renderer(revision_id=rev.get("law_revision_id", ""),
                        attached_srcs=attached_srcs)
    segments = plan_segments(data)
    for seg in segments:
        toc_start = len(renderer.toc)
        lines: list[str] = []
        for node in seg.nodes:
            lines.extend(renderer.render_node(node, seg.depth, 0))
        seg.body = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip() + "\n"
        for entry in renderer.toc[toc_start:]:
            entry.segment_id = seg.seg_id

    fm = [
        "---",
        f"law_id: {_yaml_str(law_id)}",
        f"law_num: {_yaml_str(law_info.get('law_num'))}",
        f"title: {_yaml_str(title)}",
        f"title_kana: {_yaml_str(rev.get('law_title_kana'))}",
        f"abbrev: {_yaml_str(rev.get('abbrev'))}",
        f"law_type: {_yaml_str(law_type)}",
        f"category: {_yaml_str(rev.get('category'))}",
        f"revision_id: {_yaml_str(rev.get('law_revision_id'))}",
        "amendment:",
        f"  law_id: {_yaml_str(rev.get('amendment_law_id'))}",
        f"  law_num: {_yaml_str(rev.get('amendment_law_num'))}",
        f"  title: {_yaml_str(rev.get('amendment_law_title'))}",
        f"  promulgated: {rev.get('amendment_promulgate_date') or 'null'}",
        f"  enforced: {rev.get('amendment_enforcement_date') or 'null'}",
    ]
    if rev.get("amendment_enforcement_comment"):
        fm.append(f"  enforcement_comment: {_yaml_str(rev['amendment_enforcement_comment'])}")
    if rev.get("repeal_status") not in (None, "None"):
        fm.append(f"repealed: {{status: {_yaml_str(rev.get('repeal_status'))}, "
                  f"date: {rev.get('repeal_date') or 'null'}}}")
    fm.append(f"source: {_yaml_str(f'https://laws.e-gov.go.jp/law/{law_id}')}")
    fm.append("---")

    enforced = rev.get("amendment_enforcement_date") or ""
    amend_title = rev.get("amendment_law_title") or ""
    amend_num = rev.get("amendment_law_num") or ""
    enforced_label = enforced
    if amend_title:
        enforced_label += f"（{amend_title}{'・' + amend_num if amend_num else ''}による）"
    links = [f"[e-Gov](https://laws.e-gov.go.jp/law/{law_id})"]
    if law_top_path:
        links.append(f"[改正履歴](https://github.com/{repo_slug}/commits/main/{law_top_path})")
        links.append(f"[未施行の改正](https://github.com/{repo_slug}/blob/upcoming/{law_top_path})")
    header = "\n".join([
        f"# {escape_md(title)}",
        "",
        "| | |",
        "|---|---|",
        f"| 法令番号 | {escape_cell(law_info.get('law_num') or '')} |",
        f"| 種別 | {escape_cell(LAW_TYPE_JA.get(law_type, law_type))} |",
        f"| この版の施行日 | {escape_cell(enforced_label)} |",
        f"| revision_id | `{rev.get('law_revision_id', '')}` |",
        f"| リンク | {' ・ '.join(links)} |",
        "",
    ])
    stats = renderer.stats
    stats.bytes = sum(len(s.body.encode("utf-8")) for s in segments)
    return RenderedLaw(frontmatter="\n".join(fm) + "\n", header=header,
                       toc=renderer.toc, segments=segments, stats=stats,
                       title=title, law_id=law_id)


def toc_markdown(rendered: RenderedLaw, segment_files: dict[str, str] | None) -> str:
    """目次。segment_files が None なら同一ファイル内アンカー。"""
    if not rendered.toc:
        return ""
    lines = ["<details>", "<summary>目次</summary>", ""]
    for entry in rendered.toc:
        if segment_files and entry.segment_id in segment_files:
            href = f"{segment_files[entry.segment_id]}#{entry.anchor}"
        else:
            href = f"#{entry.anchor}"
        lines.append(f"{'  ' * entry.depth}- [{escape_md(entry.title)}]({href})"
                     f"{escape_md(entry.article_range)}")
    lines += ["", "</details>", ""]
    return "\n".join(lines)
