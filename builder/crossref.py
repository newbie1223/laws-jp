"""相互参照のリンク化。

誤リンクを避けるため、確信度の高いパターンだけを対象にする:
- 自法内の「第X条」「第X条のY」（その条のアンカーが実在する場合のみ）
- 他法の「正式名（法令番号）第X条」「正式名第X条」「略称第X条」
  （正式名・略称が法令索引に完全一致する場合のみ。リンク先は法令トップ）

「前条」「同法第X条」等の文脈依存参照は対象外。
条文の文字は変えず、リンク記法で包むだけ。
"""
from __future__ import annotations

import re
from pathlib import PurePosixPath

_KANJI_DIGITS = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5,
                 "六": 6, "七": 7, "八": 8, "九": 9}
_KANJI_UNITS = {"十": 10, "百": 100, "千": 1000}
KANJI_NUM = "一二三四五六七八九十百千万"


def kanji_to_int(text: str) -> int | None:
    if not text or any(c not in _KANJI_DIGITS and c not in _KANJI_UNITS and c != "万"
                       for c in text):
        return None
    total = 0
    section = 0
    digit = 0
    for c in text:
        if c in _KANJI_DIGITS:
            digit = _KANJI_DIGITS[c]
        elif c in _KANJI_UNITS:
            section += (digit or 1) * _KANJI_UNITS[c]
            digit = 0
        elif c == "万":
            section = (section + digit) * 10000
            total += section
            section = 0
            digit = 0
    return total + section + digit


def relative_link(from_path: str, to_path: str) -> str:
    """リポジトリ内パス同士の相対リンク（POSIX）。"""
    from_dir = PurePosixPath(from_path).parent.parts
    to_parts = PurePosixPath(to_path).parts
    common = 0
    while (common < len(from_dir) and common < len(to_parts)
           and from_dir[common] == to_parts[common]):
        common += 1
    ups = [".."] * (len(from_dir) - common)
    return "/".join(ups + list(to_parts[common:]))


class TitleIndex:
    """正式名・略称 -> law_id。重複する名前は曖昧なので登録しない。"""

    def __init__(self) -> None:
        self._map: dict[str, str] = {}
        self._ambiguous: set[str] = set()

    def add(self, name: str | None, law_id: str) -> None:
        if not name or len(name) < 2:
            return
        if name in self._map and self._map[name] != law_id:
            self._ambiguous.add(name)
            del self._map[name]
        elif name not in self._ambiguous:
            self._map[name] = law_id

    def lookup_candidate(self, candidate: str) -> tuple[str, str] | None:
        """候補文字列の接尾辞で最長一致を探す。(一致した名前, law_id)"""
        for start in range(len(candidate)):
            name = candidate[start:]
            if len(name) < 2:
                break
            if name in self._map:
                return name, self._map[name]
        return None

    def __len__(self) -> int:
        return len(self._map)


_ARTICLE = rf"第([{KANJI_NUM}]+)条(?:の([{KANJI_NUM}]+))?"
# 他法参照: 候補名 + 任意の（法令番号）+ 条
_CROSS_RE = re.compile(
    rf"(?P<cand>[一-龥々ヶ・ーぁ-ん]{{1,40}}?(?:法律|法|政令|省令|府令|規則|憲法|条例|典|令))"
    rf"(?P<num>（[^）]{{3,40}}?号）)?{_ARTICLE}")
_SELF_RE = re.compile(_ARTICLE)


def _article_anchor(num: str, branch: str | None) -> str | None:
    n = kanji_to_int(num)
    if n is None:
        return None
    anchor = f"art-{n}"
    if branch:
        b = kanji_to_int(branch)
        if b is None:
            return None
        anchor += f"-{b}"
    return anchor


def linkify(text: str, *, self_law_id: str, self_anchors: set[str],
            title_index: TitleIndex, path_of_law, current_path: str,
            anchor_files: dict[str, str] | None = None) -> str:
    """Markdown 本文中の参照をリンク化する。

    path_of_law: law_id -> リポジトリ内トップパス（str | None）
    見出し行・表・既存リンク・frontmatter は対象外。
    """
    lines = text.split("\n")
    out: list[str] = []
    in_frontmatter = bool(lines and lines[0] == "---")
    in_details = False
    in_suppl = False
    for i, line in enumerate(lines):
        if in_frontmatter:
            out.append(line)
            if i > 0 and line == "---":
                in_frontmatter = False
            continue
        if line.startswith("<details>"):
            in_details = True
        if in_details:
            out.append(line)
            if line.startswith("</details>"):
                in_details = False
            continue
        if line.startswith("## "):
            in_suppl = "附" in line and "則" in line
        if (not line or "条" not in line or line.startswith("#")
                or line.startswith("|")
                or line.startswith("<a name=") or "](" in line):
            out.append(line)
            continue
        out.append(_linkify_line(line, self_law_id, self_anchors,
                                 title_index, path_of_law, current_path,
                                 anchor_files or {}, in_suppl))
    return "\n".join(out)


def _linkify_line(line, self_law_id, self_anchors, title_index,
                  path_of_law, current_path, anchor_files, in_suppl=False) -> str:
    # 他法参照を先に処理し、処理済み範囲をマスクする
    pieces: list[str] = []
    pos = 0
    for m in _CROSS_RE.finditer(line):
        cand = m.group("cand")
        found = title_index.lookup_candidate(cand)
        if not found:
            continue
        name, law_id = found
        # 候補のうち名前より前の部分は通常テキストとして残す
        name_start = m.start("cand") + (len(cand) - len(name))
        if name_start < pos:
            continue
        anchor = _article_anchor(m.group(3), m.group(4))
        if law_id == self_law_id:
            if not anchor or anchor not in self_anchors:
                continue
            link = f"[{line[name_start:m.end()]}]({_anchor_href(anchor, current_path, anchor_files)})"
        else:
            target = path_of_law(law_id)
            if not target:
                continue
            link = f"[{line[name_start:m.end()]}]({relative_link(current_path, target)})"
        pieces.append(_linkify_self(line[pos:name_start], self_anchors, current_path, anchor_files, in_suppl))
        pieces.append(link)
        pos = m.end()
    pieces.append(_linkify_self(line[pos:], self_anchors, current_path, anchor_files, in_suppl))
    return "".join(pieces)


def _anchor_href(anchor: str, current_path: str, anchor_files: dict[str, str]) -> str:
    target = anchor_files.get(anchor)
    if not target or target == current_path:
        return f"#{anchor}"
    return f"{relative_link(current_path, target)}#{anchor}"


def _linkify_self(segment: str, self_anchors: set[str], current_path: str,
                  anchor_files: dict[str, str], in_suppl: bool = False) -> str:
    if in_suppl:
        return segment
    def repl(m: re.Match) -> str:
        # 「附則第X条」「同法第X条」等、直前が漢字の場合は文脈依存として触らない
        start = m.start()
        if start > 0 and re.match(r"[一-龥々]", segment[start - 1]):
            return m.group(0)
        if "附則" in segment[max(0, start - 4):start]:
            return m.group(0)
        anchor = _article_anchor(m.group(1), m.group(2))
        if anchor and anchor in self_anchors:
            return f"[{m.group(0)}]({_anchor_href(anchor, current_path, anchor_files)})"
        return m.group(0)

    return _SELF_RE.sub(repl, segment)
