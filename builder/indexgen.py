"""索引とトップ README（ポータル）の生成。

GitHub の Markdown 表示上限 500KiB を超えないよう、索引は
種別 × 五十音などで分割する。生成物はすべて相対リンク。
"""
from __future__ import annotations

from collections import defaultdict
from pathlib import Path

from .crossref import relative_link
from .layout import law_top_path
from .manifest import is_in_force
from .render import (LAW_TYPE_JA, LAW_TYPE_SLUG, escape_cell, escape_md,
                     normalize_law_type)

TYPE_ORDER = ["Constitution", "Act", "CabinetOrder", "ImperialOrder",
              "MinisterialOrdinance", "Rule"]
KANA_ROWS = ["あ", "か", "さ", "た", "な", "は", "ま", "や", "ら", "わ", "その他"]
_ROW_MAP = {}
for _row, _chars in {
    "あ": "あいうえおぁぃぅぇぉ", "か": "かきくけこがぎぐげご",
    "さ": "さしすせそこざじずぜぞ", "た": "たちつてとだぢづでどっ",
    "な": "なにぬねの", "は": "はひふへほばびぶべぼぱぴぷぺぽ",
    "ま": "まみむめも", "や": "やゆよゃゅょ", "ら": "らりるれろ",
    "わ": "わをんゎ",
}.items():
    for _c in _chars:
        _ROW_MAP[_c] = _row
ERA_JA = {"Meiji": "明治", "Taisho": "大正", "Showa": "昭和",
          "Heisei": "平成", "Reiwa": "令和"}


def kana_row(kana: str) -> str:
    if not kana:
        return "その他"
    return _ROW_MAP.get(kana[0], "その他")


def _law_line(from_path: str, law_id: str, entry: dict) -> str:
    top = entry["files"][0] if entry.get("files") else \
        law_top_path(entry["law_type"], law_id, entry.get("split", False))
    # files の先頭がトップとは限らないので README / 本体を優先
    for f in entry.get("files", []):
        if f.endswith("README.md") or f.endswith(f"{law_id}.md"):
            top = f
            break
    label = escape_md(entry["title"])
    suffix = f"（{escape_md(entry['law_num'])}）" if entry.get("law_num") else ""
    abbrev = f"［{escape_md(entry['abbrev'])}］" if entry.get("abbrev") else ""
    return f"- [{label}]({relative_link(from_path, top)}){suffix}{abbrev}"


def write_generated(repo_dir: Path, files: dict[str, str]) -> None:
    """生成物を書き、索引の古いファイル（分割方法の変更等）を消す。"""
    index_dir = repo_dir / "index"
    if index_dir.exists():
        for old in index_dir.rglob("*.md"):
            rel = old.relative_to(repo_dir).as_posix()
            if rel not in files:
                old.unlink()
    for path, content in files.items():
        target = repo_dir / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")


def _recent_sorted(events: list) -> list:
    """最近の改正を施行日の新しい順にし、同一イベントの重複を除く。

    日次更新は新規分を先頭へ差し込むため、state の並びは全体では
    日付順にならない（古い施行日の訂正が新しい改正より前に来る）。
    また訂正で再適用された改正は bootstrap 分と重複しうる。
    """
    seen = set()
    unique = []
    for event in events:
        key = (event.get("date") or "",
               event.get("amendment_title") or "",
               tuple((l.get("title") or "", l.get("path") or "")
                     for l in event.get("laws", [])))
        if key in seen:
            continue
        seen.add(key)
        unique.append(event)
    # 同じ施行日の中では元の並び（新しい差し込みが先）を保つ
    return sorted(unique, key=lambda e: e.get("date") or "", reverse=True)


def _upcoming_sorted(revisions: list, today: str) -> list:
    """未施行改正を施行日の早い順にし、見分けのつかない重複行を除く。

    e-Gov には、同じ法令・同じ改正法令・同じ施行日のリビジョンが
    複数並ぶことがある（例: 2027-01-01 の所得税法が4件）。一覧の
    列（施行日・法令・改正した法令）では区別できないため、表示上は
    1件に畳む。state や upcoming ブランチのリビジョン自体は変えない。
    """
    seen = set()
    unique = []
    for rev in revisions:
        date = rev.get("scheduled_date") or rev.get("enforcement_date") or ""
        key = (date, rev.get("law_id") or "", rev.get("title") or "",
               rev.get("amendment_title") or "", rev.get("comment") or "")
        if key in seen:
            continue
        seen.add(key)
        unique.append(rev)
    # e-Gov には施行日を過ぎても未施行扱いのまま残る古いリビジョンがある。
    # 一覧には施行日が今日より後のもの（日付未定含む）だけを出す。
    return sorted(
        (r for r in unique
         if (r.get("scheduled_date") or r.get("enforcement_date")
             or "9999-12-31") > today),
        key=lambda r: (r.get("scheduled_date") or r.get("enforcement_date")
                       or "9999-12-31", r["law_id"]))


def generate_indexes(state: dict, today: str) -> dict[str, str]:
    """{リポジトリ内パス: Markdown} を返す（README.md ポータル含む）。"""
    laws: dict = state["manifest"].get("laws", {})
    upcoming: list = state["upcoming"].get("revisions", [])
    recent: list = _recent_sorted(state["recent"].get("events", []))
    in_force = {lid: e for lid, e in laws.items() if is_in_force(e, today)}
    repealed = {lid: e for lid, e in laws.items() if not is_in_force(e, today)}
    files: dict[str, str] = {}

    by_type: dict[str, list[tuple[str, dict]]] = defaultdict(list)
    for lid, entry in in_force.items():
        by_type[normalize_law_type(entry["law_type"])].append((lid, entry))

    # ---- 種別 × 五十音 ----
    for law_type in TYPE_ORDER:
        entries = sorted(by_type.get(law_type, []),
                         key=lambda x: (x[1].get("title_kana") or "", x[0]))
        slug = LAW_TYPE_SLUG[law_type]
        ja = LAW_TYPE_JA[law_type]
        rows: dict[str, list] = defaultdict(list)
        for lid, entry in entries:
            rows[kana_row(entry.get("title_kana") or "")].append((lid, entry))
        index_path = f"index/{slug}/README.md"
        lines = [f"# {ja}（{len(entries):,}本）", ""]
        for row in KANA_ROWS:
            if row in rows:
                lines.append(f"- [{row}行]({row}.md)（{len(rows[row]):,}本）")
        lines += ["", "[索引トップへ](../README.md) ・ [トップへ](../../README.md)", ""]
        files[index_path] = "\n".join(lines)
        for row, row_entries in rows.items():
            path = f"index/{slug}/{row}.md"
            body = [f"# {ja}・{row}行（{len(row_entries):,}本）", ""]
            body += [_law_line(path, lid, e) for lid, e in row_entries]
            body += ["", f"[{ja}索引へ](README.md)", ""]
            files[path] = "\n".join(body)

    # ---- 略称 ----
    abbrev_entries = sorted(
        ((e["abbrev"], lid, e) for lid, e in in_force.items() if e.get("abbrev")),
        key=lambda x: x[0])
    # GitHub の 500KiB 描画上限を避けて分割する
    chunks = [abbrev_entries[i:i + 1200]
              for i in range(0, len(abbrev_entries), 1200)] or [[]]
    lines = [f"# 略称から探す（{len(abbrev_entries):,}件）", ""]
    for n, chunk in enumerate(chunks, 1):
        path = f"index/abbrev/abbrev-{n}.md"
        body = [f"# 略称から探す（{n}/{len(chunks)}）", ""]
        for abbrev, lid, entry in chunk:
            top = _top_of(lid, entry)
            body.append(f"- [{escape_md(abbrev)}]({relative_link(path, top)})"
                        f" → {escape_md(entry['title'])}（{escape_md(entry['law_num'])}）")
        body.append("")
        files[path] = "\n".join(body)
        label = f"{chunk[0][0]} 〜 {chunk[-1][0]}" if chunk else "（なし）"
        lines.append(f"- [{escape_md(label)}](abbrev/abbrev-{n}.md)（{len(chunk):,}件）")
    lines.append("")
    files["index/abbrev.md"] = "\n".join(lines)

    # ---- 法令番号（種別 × 元号、公布日順） ----
    lines = ["# 法令番号から探す", ""]
    for law_type in TYPE_ORDER:
        slug = LAW_TYPE_SLUG[law_type]
        ja = LAW_TYPE_JA[law_type]
        by_era: dict[str, list] = defaultdict(list)
        for lid, entry in by_type.get(law_type, []):
            by_era[entry.get("era") or "その他"].append((lid, entry))
        for era in ["Meiji", "Taisho", "Showa", "Heisei", "Reiwa", "その他"]:
            if era not in by_era:
                continue
            era_ja = ERA_JA.get(era, era)
            entries = sorted(by_era[era],
                             key=lambda x: (x[1].get("promulgation_date") or "", x[0]))
            chunks = [entries[i:i + 1200]
                      for i in range(0, len(entries), 1200)] or [[]]
            for n, chunk in enumerate(chunks, 1):
                suffix = f"-{n}" if len(chunks) > 1 else ""
                path = f"index/by-number/{slug}-{era.lower()}{suffix}.md"
                body = [f"# {ja}・{era_ja}（公布日順、{len(entries):,}本中"
                        f"{len(chunk):,}本）", ""]
                body += [_law_line(path, lid, e) for lid, e in chunk]
                body.append("")
                files[path] = "\n".join(body)
                label = f"{ja}・{era_ja}" + (f"（{n}/{len(chunks)}）"
                                              if len(chunks) > 1 else "")
                lines.append(f"- [{label}](by-number/{slug}-{era.lower()}{suffix}.md)"
                             f"（{len(chunk):,}本）")
    lines.append("")
    files["index/by-number.md"] = "\n".join(lines)

    # ---- 最近の改正 ----
    lines = ["# 最近改正された法令", "",
             "| 施行日 | 改正した法令 | 変わった法令 |", "|---|---|---|"]
    for event in recent[:200]:
        changed = "、".join(
            f"[{escape_md(l['title'])}]({relative_link('index/recent.md', l['path'])})"
            for l in event.get("laws", [])[:8])
        if len(event.get("laws", [])) > 8:
            changed += f" ほか{len(event['laws']) - 8}本"
        lines.append(f"| {event['date']} | {escape_cell(event.get('amendment_title') or '')}"
                     f" | {changed} |")
    lines.append("")
    files["index/recent.md"] = "\n".join(lines)

    # ---- 未施行 ----
    upcoming_sorted = _upcoming_sorted(upcoming, today)
    lines = [f"# 公布済み・未施行の改正（{len(upcoming_sorted):,}件）", "",
             "施行後の条文は `upcoming` ブランチで読めます。", "",
             "| 施行日 | 法令 | 改正した法令 |", "|---|---|---|"]
    for rev in upcoming_sorted:
        entry = laws.get(rev["law_id"])
        title = escape_md(rev["title"])
        if entry:
            title = f"[{title}]({relative_link('index/upcoming.md', _top_of(rev['law_id'], entry))})"
        date = rev.get("scheduled_date") or rev.get("enforcement_date") or ""
        if rev.get("comment"):
            date += f"（{rev['comment']}）"
        lines.append(f"| {escape_cell(date)} | {title} | "
                     f"{escape_cell(rev.get('amendment_title') or '')} |")
    lines.append("")
    files["index/upcoming.md"] = "\n".join(lines)

    # ---- 廃止・失効 ----
    if repealed:
        lines = [f"# 廃止・失効した法令（{len(repealed):,}本）", "",
                 "ファイルは廃止コミットで削除されています。履歴は "
                 "`git log --all -- <パス>` で追えます。", ""]
        for lid, entry in sorted(repealed.items(),
                                 key=lambda x: x[1].get("title_kana") or ""):
            lines.append(f"- {escape_md(entry['title'])}（{escape_md(entry['law_num'])}）"
                         f" 廃止: {entry.get('repeal_date') or '不明'}")
        lines.append("")
        files["index/repealed.md"] = "\n".join(lines)

    # ---- 索引トップ ----
    lines = ["# 索引", ""]
    for law_type in TYPE_ORDER:
        slug = LAW_TYPE_SLUG[law_type]
        lines.append(f"- [{LAW_TYPE_JA[law_type]}]({slug}/README.md)"
                     f"（{len(by_type.get(law_type, [])):,}本）")
    lines += ["- [略称から探す](abbrev.md)", "- [法令番号から探す](by-number.md)",
              "- [最近改正された法令](recent.md)",
              "- [公布済み・未施行の改正](upcoming.md)"]
    if repealed:
        lines.append("- [廃止・失効した法令](repealed.md)")
    lines += ["", "[トップへ](../README.md)", ""]
    files["index/README.md"] = "\n".join(lines)

    files["README.md"] = _portal(by_type, in_force, recent, upcoming_sorted, today)
    return files


def _top_of(law_id: str, entry: dict) -> str:
    for f in entry.get("files", []):
        if f.endswith("README.md") or f.endswith(f"{law_id}.md"):
            return f
    return law_top_path(entry["law_type"], law_id, entry.get("split", False))


def _portal(by_type, in_force, recent, upcoming_sorted, today) -> str:
    total = len(in_force)
    counts = "・".join(f"{LAW_TYPE_JA[t]}{len(by_type.get(t, [])):,}本"
                       for t in TYPE_ORDER if by_type.get(t))
    lines = [
        "# laws-jp — 日本の全法令を git の履歴で",
        "",
        f"現行法令 {total:,} 本（{counts}）。1コミット = 1本の改正法令の施行。",
        "`git log -- <法令ファイル>` が改正履歴、`git show <コミット>` が"
        "1回の改正で変わった箇所です。",
        "閲覧はこの README と Markdown 索引だけです（GitHub Pages は使いません）。",
        "",
        "## 法令を探す",
        "",
        "| 種別 | 本数 | 五十音索引 |",
        "|---|---:|---|",
    ]
    for law_type in TYPE_ORDER:
        slug = LAW_TYPE_SLUG[law_type]
        present_rows = {kana_row(e.get("title_kana") or "")
                        for _, e in by_type.get(law_type, [])}
        kana_links = " ".join(f"[{row}](index/{slug}/{row}.md)"
                              for row in KANA_ROWS if row in present_rows)
        lines.append(f"| [{LAW_TYPE_JA[law_type]}](index/{slug}/README.md) "
                     f"| {len(by_type.get(law_type, [])):,} | {kana_links} |")
    lines += [
        "",
        "- [略称から探す](index/abbrev.md)（道交法・労基法・個情法 など）",
        "- [法令番号から探す](index/by-number.md)（公布日順）",
        "- [索引トップ](index/README.md)",
        "- 全文検索は GitHub のコード検索で: リポジトリ上部の検索窓に語句を入れると"
        "条文まで引けます",
        "",
        "## 最近改正された法令",
        "",
        "| 施行日 | 改正した法令 | 変わった法令 |",
        "|---|---|---|",
    ]
    for event in recent[:30]:
        changed = "、".join(
            f"[{escape_md(l['title'])}]({l['path']})" for l in event.get("laws", [])[:5])
        if len(event.get("laws", [])) > 5:
            changed += f" ほか{len(event['laws']) - 5}本"
        lines.append(f"| {event['date']} | {escape_cell(event.get('amendment_title') or '')}"
                     f" | {changed} |")
    lines += ["", "→ [改正履歴の一覧](index/recent.md)", "",
              "## 近く施行される改正（公布済み・未施行）", "",
              "| 施行日 | 法令 | 改正した法令 |", "|---|---|---|"]
    for rev in upcoming_sorted[:30]:
        date = rev.get("scheduled_date") or rev.get("enforcement_date") or ""
        lines.append(f"| {escape_cell(date)} | {escape_md(rev['title'])} | "
                     f"{escape_cell(rev.get('amendment_title') or '')} |")
    lines += [
        "",
        "→ [未施行改正の一覧](index/upcoming.md)"
        "（施行後の条文は `upcoming` ブランチで読めます）",
        "",
        "## 使い方",
        "",
        "- 法令ページ冒頭の「改正履歴」リンク、または `git log -- <ファイル>`",
        "- 条へのリンクは `…/129AC0000000089.md#art-709` の形で安定しています"
        "（見出しが変わっても切れません）",
        "- 過去時点の条文は、その時点のコミットを開いてください",
        "- 履歴は作り直しません（append-only）。コミットへのリンクは切れません",
        "",
        "## 制約",
        "",
        "- 履歴は e-Gov の収録範囲（2015年頃〜）からです。それ以前からある文言は"
        "最初のコミットにまとまっています。`git blame` は「その時点で既にあった」"
        "と読んでください",
        "- 1970年より前に施行された法令は、git の制約でコミット日付を "
        "1970-01-02 に寄せています。実際の施行日はコミットの `Enforced` "
        "トレーラーと frontmatter にあります",
        "- 正本は官報です。これは公式テキストではなく、法的助言でもありません",
        "",
        "## 出典・ライセンス",
        "",
        "出典：e-Gov法令検索（https://laws.e-gov.go.jp/）、PDL1.0。"
        "法令API v2 のデータを Markdown に加工して作成しています。",
        "条文の文字は変更していません（見出し記号・アンカー・リンクを加えただけです）。",
        "",
        "法令の条文は著作権の対象ではありません（著作権法第13条）。"
        "生成プログラム（builder/）は MIT ライセンスです。",
        "",
        f"最終更新: {today}（毎朝 GitHub Actions が自動更新）",
        "",
    ]
    return "\n".join(lines)
