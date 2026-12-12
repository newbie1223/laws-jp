"""変換結果の簡易検証。

- 条文が落ちていないか: 元JSONの Sentence 等のテキストが Markdown に含まれるか
- アンカーの重複がないか
- ファイルサイズと分割要否
"""
from __future__ import annotations

import re
from collections import Counter

from .render import SPLIT_THRESHOLD_BYTES, text_of

# 本文として現れるべきタグ（TOC配下と LawNum/LawTitle は除く）
TEXT_TAGS = {"Sentence", "ArticleTitle", "ArticleCaption", "ParagraphCaption",
             "ItemTitle", "Subitem1Title", "Subitem2Title", "Subitem3Title",
             "PartTitle", "ChapterTitle", "SectionTitle", "SubsectionTitle",
             "DivisionTitle", "EnactStatement", "SupplProvisionLabel",
             "AppdxTableTitle", "RelatedArticleNum"}


def collect_source_texts(node, in_toc: bool = False) -> list[str]:
    out: list[str] = []
    if not isinstance(node, dict):
        return out
    tag = node.get("tag")
    if tag == "TOC":
        in_toc = True
    if not in_toc and tag in TEXT_TAGS:
        t = text_of(node).strip()
        if t:
            out.append(t)
        return out  # 配下は二重に数えない
    for c in node.get("children") or []:
        out.extend(collect_source_texts(c, in_toc))
    return out


def normalize(md: str) -> str:
    md = re.sub(r"<[^>]+>", "", md)
    md = (md.replace("&lt;", "<").replace("&gt;", ">")
            .replace("&amp;", "&").replace("\\|", "|"))
    md = re.sub(r"[#>*`\-]", "", md)
    return re.sub(r"\s+", "", md)


def verify(data: dict, md: str) -> dict:
    texts = collect_source_texts(data["law_full_text"])
    haystack = normalize(md)
    missing = [t for t in texts if re.sub(r"\s+", "", t) not in haystack]
    anchors = re.findall(r'<a name="([^"]+)"></a>', md)
    dup = [a for a, n in Counter(anchors).items() if n > 1]
    size = len(md.encode("utf-8"))
    return {
        "source_texts": len(texts),
        "missing": missing,
        "anchors": len(anchors),
        "duplicate_anchors": dup,
        "bytes": size,
        "needs_split": size > SPLIT_THRESHOLD_BYTES,
    }
