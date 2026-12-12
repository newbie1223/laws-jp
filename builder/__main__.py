"""CLI。

  python3 -m builder bootstrap --out <dir> [--push]   初回構築（全履歴）
  python3 -m builder update [--dry-run]               日次更新
  python3 -m builder fetch-revisions                  改正履歴だけ全件取得（規模確定）
  python3 -m builder preview                          試作プレビュー生成
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from . import bootstrap as bootstrap_mod
from . import update as update_mod
from .egov import EgovClient
from .layout import build_law_files
from .verify import verify

PREVIEW_TARGETS = [
    ("321CONSTITUTION", "321CONSTITUTION.md"),
    ("129AC0000000089", "129AC0000000089.md"),
    ("129AC0000000089_20200401_501AC0000000034", "129AC0000000089_20200401.md"),
    ("415AC0000000057", "415AC0000000057.md"),
]


def cmd_preview(args) -> int:
    client = EgovClient(Path(args.cache), rate=args.rate)
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    report = []
    for fetch_id, filename in PREVIEW_TARGETS:
        data = client.law_data(fetch_id)
        files, rendered, split = build_law_files(data)
        combined = "\n".join(files[p] for p in sorted(files))
        result = verify(data, combined)
        for path, content in files.items():
            target = out_dir / Path(path).name if not split else \
                out_dir / fetch_id.split("_")[0] / Path(path).name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        row = {
            "file": filename, "title": rendered.title, "split": split,
            "files": {p: len(c.encode()) for p, c in files.items()},
            "articles": rendered.stats.articles,
            "anchors": result["anchors"],
            "duplicate_anchors": result["duplicate_anchors"],
            "missing_count": len(result["missing"]),
            "unknown_tags": dict(rendered.stats.unknown_tags),
        }
        report.append(row)
        print(json.dumps(row, ensure_ascii=False))
    (out_dir / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


def cmd_fetch_revisions(args) -> int:
    client = EgovClient(Path(args.cache), rate=args.rate, workers=args.workers)
    laws = client.laws_all(fresh=True)
    paths = [f"/law_revisions/{x['law_info']['law_id']}" for x in laws]
    started = time.monotonic()
    client.ensure_cached(paths, progress_label="law_revisions")
    total_revisions = 0
    main_count = upcoming_count = repeal_count = 0
    import datetime
    today = datetime.date.today().isoformat()
    for law in laws:
        try:
            data = client.law_revisions(law["law_info"]["law_id"])
        except Exception:
            continue
        for rev in data.get("revisions", []):
            total_revisions += 1
            enforced = rev.get("amendment_enforcement_date") or ""
            if enforced and enforced <= today and \
                    rev.get("current_revision_status") != "UnEnforced":
                main_count += 1
            else:
                upcoming_count += 1
            if rev.get("repeal_status") not in (None, "", "None"):
                repeal_count += 1
    print(json.dumps({
        "laws": len(laws), "revisions": total_revisions,
        "main_revisions": main_count, "upcoming_revisions": upcoming_count,
        "repeal_revisions": repeal_count,
        "elapsed_s": round(time.monotonic() - started),
        "client": client.stats,
    }, ensure_ascii=False, indent=2))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="builder")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("bootstrap")
    p.add_argument("--cache", default=".cache")
    p.add_argument("--out", required=True)
    p.add_argument("--scaffold-dir", default=".")
    p.add_argument("--rate", type=float, default=4.0)
    p.add_argument("--workers", type=int, default=8)
    p.add_argument("--today", default=bootstrap_mod._today())
    p.add_argument("--law-ids", default="")
    p.add_argument("--push", action="store_true")
    p.add_argument("--force-overwrite", action="store_true")
    p.set_defaults(func=lambda a: bootstrap_mod.main([
        "--cache", a.cache, "--out", a.out, "--scaffold-dir", a.scaffold_dir,
        "--rate", str(a.rate), "--workers", str(a.workers),
        "--today", a.today, "--law-ids", a.law_ids,
        *(["--push"] if a.push else []),
        *(["--force-overwrite"] if a.force_overwrite else []),
    ]))

    p = sub.add_parser("update")
    p.add_argument("--repo", default=".")
    p.add_argument("--cache", default=".cache")
    p.add_argument("--rate", type=float, default=4.0)
    p.add_argument("--workers", type=int, default=8)
    p.add_argument("--today", default=update_mod._today())
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(func=lambda a: update_mod.main([
        "--repo", a.repo, "--cache", a.cache, "--rate", str(a.rate),
        "--workers", str(a.workers), "--today", a.today,
        *(["--dry-run"] if a.dry_run else []),
    ]))

    p = sub.add_parser("fetch-revisions")
    p.add_argument("--cache", default=".cache")
    p.add_argument("--rate", type=float, default=4.0)
    p.add_argument("--workers", type=int, default=8)
    p.set_defaults(func=cmd_fetch_revisions)

    p = sub.add_parser("preview")
    p.add_argument("--cache", default=".cache")
    p.add_argument("--out", default="preview")
    p.add_argument("--rate", type=float, default=2.0)
    p.set_defaults(func=cmd_preview)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
