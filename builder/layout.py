"""法令ファイルの配置と組み立て。

- 小さい法令: laws/{種別}/{公布年3文字}/{law_id}.md （1ファイル）
- 大きい法令: laws/{種別}/{公布年3文字}/{law_id}/README.md（トップ）
  + 編・章・附則・別表ごとのセグメントファイル
  一度分割したら以後も分割を維持する（sticky。ファイルの往復を防ぐ）
"""
from __future__ import annotations

import re

from .crossref import TitleIndex, linkify, relative_link
from .render import (LAW_TYPE_SLUG, SPLIT_THRESHOLD_BYTES, RenderedLaw,
                     estimate_bytes, normalize_law_type, render_law, toc_markdown)


def law_dir(law_type: str, law_id: str) -> str:
    slug = LAW_TYPE_SLUG.get(normalize_law_type(law_type), "other")
    return f"laws/{slug}/{law_id[:3]}"


def law_top_path(law_type: str, law_id: str, split: bool) -> str:
    base = law_dir(law_type, law_id)
    return f"{base}/{law_id}/README.md" if split else f"{base}/{law_id}.md"


def guess_top_path(law_type: str, law_id: str) -> str:
    return law_top_path(law_type, law_id, split=False)


def build_law_files(data: dict, *, sticky_split: bool = False,
                    repo_slug: str = "newbie1223/laws-jp",
                    title_index: TitleIndex | None = None,
                    path_of_law=None) -> tuple[dict[str, str], RenderedLaw, bool]:
    """law_data -> {リポジトリ内パス: Markdown} と描画結果、分割したか。"""
    law_info = data.get("law_info") or {}
    rev = data.get("revision_info") or {}
    law_id = law_info.get("law_id", "")
    law_type = rev.get("law_type") or law_info.get("law_type", "")
    estimated = estimate_bytes(data["law_full_text"]) + 4000
    split = sticky_split or estimated > SPLIT_THRESHOLD_BYTES
    top_path = law_top_path(law_type, law_id, split)
    rendered = render_law(data, repo_slug=repo_slug, law_top_path=top_path)
    if not split and rendered.stats.bytes > SPLIT_THRESHOLD_BYTES:
        # 見積もりが外れて上限を超えたら分割し直す
        split = True
        top_path = law_top_path(law_type, law_id, split)
        rendered = render_law(data, repo_slug=repo_slug, law_top_path=top_path)

    files: dict[str, str] = {}
    anchor_files: dict[str, str] = {}
    if not split:
        body = "\n".join(seg.body for seg in rendered.segments)
        text = rendered.frontmatter + "\n" + rendered.header + \
            toc_markdown(rendered, None) + body
        files[top_path] = _cleanup(text)
        anchor_files = {a: top_path for a in rendered.stats.anchors}
    else:
        base_dir = f"{law_dir(law_type, law_id)}/{law_id}"
        segment_files: dict[str, str] = {}
        for seg in rendered.segments:
            # 前文等の小さい main セグメントはトップ README に含める
            if seg.seg_id.startswith("main") and len(seg.body.encode()) < 60 * 1024:
                seg.in_readme = True
                segment_files[seg.seg_id] = "README.md"
            else:
                segment_files[seg.seg_id] = f"{seg.seg_id}.md"
        # アンカー -> ファイル対応（目次と条アンカーから推定）
        seg_of_anchor = {}
        for entry in rendered.toc:
            seg_of_anchor[entry.anchor] = entry.segment_id
        for seg in rendered.segments:
            path = f"{base_dir}/{segment_files[seg.seg_id]}"
            for anchor in re.findall(r'<a name="([^"]+)"></a>', seg.body):
                anchor_files[anchor] = path
        readme_parts = [rendered.frontmatter, rendered.header,
                        toc_markdown(rendered, segment_files)]
        for seg in rendered.segments:
            if seg.in_readme:
                readme_parts.append(seg.body)
        readme_parts.append("## 本文\n")
        for seg in rendered.segments:
            if not seg.in_readme:
                size_kb = len(seg.body.encode()) // 1024
                readme_parts.append(
                    f"- [{seg.title}]({segment_files[seg.seg_id]})（{size_kb} KiB）")
        readme_parts.append("")
        files[top_path] = _cleanup("\n".join(readme_parts))
        for seg in rendered.segments:
            if seg.in_readme:
                continue
            path = f"{base_dir}/{segment_files[seg.seg_id]}"
            nav = (f"[← {rendered.title} トップ](README.md)　"
                   f"**{seg.title}**\n\n")
            files[path] = _cleanup(nav + seg.body)

    if title_index is not None and path_of_law is not None:
        self_anchors = set(rendered.stats.anchors)
        for path in list(files):
            files[path] = linkify(
                files[path], self_law_id=law_id, self_anchors=self_anchors,
                title_index=title_index, path_of_law=path_of_law,
                current_path=path, anchor_files=anchor_files)
    return files, rendered, split


def _cleanup(text: str) -> str:
    return re.sub(r"\n{3,}", "\n\n", text).rstrip() + "\n"
