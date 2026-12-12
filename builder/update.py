"""日次更新: e-Gov の差分を検知して改正コミットを積む。

検知は二本立て:
1. API v2 /laws 全件を manifest と比較（施行・訂正・廃止・新規）
2. API v1 updatelawlists 直近7日分（未施行改正の登録を拾う）
加えて、upcoming に載っていて施行日を迎えた改正も対象にする。

異常（法令総数の急減・変更の多すぎ・取得失敗）なら何も書かずに失敗する。
索引と state は改正コミットに混ぜず、最後に別コミットにする。
upcoming ブランチは main の上に毎回作り直す（force-push はワークフロー側）。
"""
from __future__ import annotations

import copy
import datetime
import json
import os
import subprocess
import sys
from pathlib import Path

from .bootstrap import LawState, _SkippedRevision, _git, _git_commit, _today
from .crossref import TitleIndex
from .egov import EgovClient, NotFound
from .history import FastImport, RevisionEvent, commit_message, group_events, run_fast_import
from .indexgen import generate_indexes, write_generated
from .layout import guess_top_path
from .manifest import law_entry, load_state, state_files, upcoming_entry

MAX_CANDIDATES = 1500


def _event_sort_key(event: RevisionEvent):
    return (event.enforced, event.promulgated or "", event.amendment_id,
            event.revision_id)


def run_update(repo_dir: Path, cache_dir: Path, rate: float, workers: int,
               today: str, dry_run: bool = False) -> dict:
    client = EgovClient(cache_dir, rate=rate, workers=workers)
    state = load_state(repo_dir)
    manifest: dict = state["manifest"].get("laws", {})
    if not manifest:
        print("error: state/manifest.json が空です。先に bootstrap を実行してください",
              file=sys.stderr)
        return {"error": "no manifest"}

    laws = client.laws_all(fresh=True)
    total = len(laws)
    previous_total = state["manifest"].get("total_count") or len(manifest)
    if total < previous_total * 0.99:
        print(f"error: 法令総数が急減しています ({previous_total} -> {total})。"
              "API側の異常の可能性があるため停止します", file=sys.stderr)
        return {"error": "anomaly: total_count drop"}
    law_infos = {x["law_info"]["law_id"]: x["law_info"] for x in laws}
    current_revs = {x["law_info"]["law_id"]: x["revision_info"] for x in laws}

    # --- 候補の検知 ---
    candidates: set[str] = set()
    corrections: set[str] = set()
    for law_id, rev in current_revs.items():
        entry = manifest.get(law_id)
        if entry is None:
            candidates.add(law_id)
        elif entry.get("revision_id") != rev.get("law_revision_id"):
            candidates.add(law_id)
        elif entry.get("updated") != rev.get("updated"):
            candidates.add(law_id)
            corrections.add(law_id)
    today_date = datetime.date.fromisoformat(today)
    for delta in range(7):
        day = today_date - datetime.timedelta(days=delta)
        for row in client.updatelawlists(day.strftime("%Y%m%d")):
            if row.get("LawId"):
                candidates.add(row["LawId"])
    for rev in state["upcoming"].get("revisions", []):
        date = rev.get("scheduled_date") or rev.get("enforcement_date") or ""
        if date and date <= today:
            candidates.add(rev["law_id"])
    candidates &= set(law_infos)
    print(f"total={total} candidates={len(candidates)} corrections={len(corrections)}")
    if len(candidates) > MAX_CANDIDATES:
        print(f"error: 変更候補が多すぎます ({len(candidates)})。停止します",
              file=sys.stderr)
        return {"error": "anomaly: too many candidates"}

    # --- 候補のリビジョン取得とイベント化 ---
    title_index = TitleIndex()
    for entry in laws:
        title_index.add(entry["revision_info"].get("law_title"),
                        entry["law_info"]["law_id"])
        title_index.add(entry["revision_info"].get("abbrev"),
                        entry["law_info"]["law_id"])
    main_events: list[RevisionEvent] = []
    new_upcoming: dict[str, list[RevisionEvent]] = {}
    for law_id in sorted(candidates):
        try:
            data = client.law_revisions(law_id, fresh=True)
        except NotFound:
            continue
        events = [RevisionEvent(law_id, law_infos[law_id], rev)
                  for rev in data.get("revisions", []) if rev.get("amendment_enforcement_date")]
        events.sort(key=_event_sort_key)
        entry = manifest.get(law_id)
        applied_id = entry.get("revision_id") if entry else None
        applied_index = -1
        for i, event in enumerate(events):
            if event.revision_id == applied_id:
                applied_index = i
        for event in events[applied_index + 1:]:
            if event.enforced <= today and \
                    event.rev.get("current_revision_status") != "UnEnforced":
                if event.revision_id != applied_id:
                    main_events.append(event)
            else:
                new_upcoming.setdefault(law_id, []).append(event)
        if law_id in corrections and applied_index >= 0:
            # 同じ revision_id の訂正: 本文を取り直して訂正コミットにする
            main_events.append(events[applied_index])

    # 本文取得（訂正分はキャッシュを迂回して取り直す）
    bodies: dict[str, dict | None] = {}
    fetch_ids = []
    for event in main_events:
        if event.is_repeal and not event.rev.get("remain_in_force"):
            continue
        if event.revision_id not in fetch_ids:
            fetch_ids.append(event.revision_id)
    client.ensure_cached([f"/law_data/{rid}" for rid in fetch_ids],
                         progress_label="law_data")
    for law_id in corrections:
        rid = manifest[law_id]["revision_id"]
        try:
            bodies[rid] = client.get_json(f"/law_data/{rid}", use_cache=False)
        except NotFound:
            bodies[rid] = None

    # --- 描画（コミット前に全部済ませ、異常なら何も書かない） ---
    law_state = LawState(law_infos)
    law_state.manifest = copy.deepcopy(manifest)
    for law_id, entry in manifest.items():
        law_state.files[law_id] = list(entry.get("files", []))
        law_state.split[law_id] = bool(entry.get("split"))
        if entry.get("files"):
            law_state.top_paths[law_id] = next(
                (p for p in entry["files"]
                 if p.endswith("README.md") or p.endswith(f"{law_id}.md")),
                entry["files"][0])
    groups = group_events(main_events)
    rendered_groups = []
    for group in groups:
        changes: dict[str, str | None] = {}
        changed, skipped = [], []
        for event in group.events:
            try:
                body = bodies.get(event.revision_id)
                if body is None and event.law_id not in corrections:
                    try:
                        body = client.law_data(event.revision_id)
                    except NotFound:
                        body = None
                event_changes, repealed = law_state.apply_event(
                    event, body, title_index)
            except _SkippedRevision:
                skipped.append(event.revision_id)
                continue
            # 訂正で内容が変わっていない場合は空変更になる
            changes.update(event_changes)
            changed.append((event.rev.get("law_title", ""),
                            event.law_info.get("law_num", ""), repealed))
        rendered_groups.append((group, changes, changed, skipped))

    # upcoming リストの更新
    upcoming_list = [r for r in state["upcoming"].get("revisions", [])
                     if r["law_id"] not in candidates
                     and (r.get("scheduled_date") or r.get("enforcement_date") or "9999") > today]
    for law_id, events in new_upcoming.items():
        for event in events:
            upcoming_list.append(upcoming_entry(law_id, event.law_info, event.rev))

    summary = {"candidates": len(candidates), "main_groups": len(groups),
               "upcoming": len(upcoming_list), "client": client.stats}
    if dry_run:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return summary

    # --- 改正コミット ---
    recent = list(state["recent"].get("events", []))
    for group, changes, changed, skipped in rendered_groups:
        _apply_changes(repo_dir, changes)
        _git(repo_dir, "add", "-A", "--", "laws")
        status = subprocess.run(["git", "-C", str(repo_dir), "status",
                                 "--porcelain", "--", "laws"],
                                capture_output=True, text=True).stdout
        if not status.strip() and not skipped:
            continue
        is_correction = all(e.law_id in corrections for e in group.events)
        message = commit_message(group, changed, skipped)
        if is_correction:
            message = "訂正: " + message
        _git_commit(repo_dir, message,
                    today if is_correction else group.date)
        recent.insert(0, {
            "date": group.date, "amendment_title": group.amendment_title,
            "laws": [{"title": e.rev.get("law_title", ""),
                      "path": law_state.top_paths.get(e.law_id, "")}
                     for e in group.events if e.law_id in law_state.top_paths],
        })

    # --- 索引と state の別コミット ---
    new_state = {
        "manifest": {"generated_at": today, "total_count": total,
                     "laws": law_state.manifest},
        "upcoming": {"revisions": upcoming_list},
        "recent": {"events": recent[:300]},
    }
    write_generated(repo_dir, {**generate_indexes(new_state, today),
                               **state_files(new_state)})
    _git(repo_dir, "add", "-A", "--", "index", "state", "README.md")
    status = subprocess.run(["git", "-C", str(repo_dir), "status", "--porcelain"],
                            capture_output=True, text=True).stdout
    if status.strip():
        _git_commit(repo_dir, f"索引を更新（{today}）", today)

    # --- upcoming ブランチ再生成 ---
    _rebuild_upcoming(repo_dir, client, law_state, law_infos, title_index,
                      upcoming_list, today)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return summary


def _apply_changes(repo_dir: Path, changes: dict[str, str | None]) -> None:
    for path, content in changes.items():
        target = repo_dir / path
        if content is None:
            if target.exists():
                target.unlink()
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")


def _rebuild_upcoming(repo_dir: Path, client: EgovClient, law_state: LawState,
                      law_infos: dict, title_index: TitleIndex,
                      upcoming_list: list[dict], today: str) -> None:
    if not upcoming_list:
        return
    # 未施行リビジョンの本文（大半はキャッシュ済み）
    revision_ids = [r["revision_id"] for r in upcoming_list]
    client.ensure_cached([f"/law_data/{rid}" for rid in revision_ids],
                         progress_label="law_data(upcoming)")
    events = []
    for rev in upcoming_list:
        info = law_infos.get(rev["law_id"], {})
        events.append(RevisionEvent(rev["law_id"], info, {
            "law_revision_id": rev["revision_id"],
            "law_title": rev["title"],
            "amendment_enforcement_date": rev.get("scheduled_date")
            or rev.get("enforcement_date"),
            "amendment_promulgate_date": rev.get("promulgated"),
            "amendment_law_id": rev.get("amendment_law_id"),
            "amendment_law_title": rev.get("amendment_title"),
            "amendment_law_num": rev.get("amendment_num"),
            "current_revision_status": "UnEnforced",
            "repeal_status": "None",
        }))
    groups = group_events(events)
    up_state = copy.deepcopy(law_state)
    main_head = _git(repo_dir, "rev-parse", "HEAD", capture=True).strip()
    stream_path = repo_dir / ".fast-import.stream"
    with open(stream_path, "wb") as stream:
        importer = FastImport(stream)
        first = True
        for group in groups:
            changes: dict[str, str | None] = {}
            changed, skipped = [], []
            for event in group.events:
                try:
                    body = client.law_data(event.revision_id)
                except NotFound:
                    body = None
                try:
                    event_changes, repealed = up_state.apply_event(
                        event, body, title_index)
                except _SkippedRevision:
                    skipped.append(event.revision_id)
                    continue
                changes.update(event_changes)
                changed.append((event.rev.get("law_title", ""),
                                event.law_info.get("law_num", ""), repealed))
            if not changes and not skipped:
                continue
            importer.commit("refs/heads/upcoming",
                            commit_message(group, changed, skipped),
                            group.date, changes,
                            from_ref=main_head if first else None,
                            from_mark=None if first else importer.last_commit_mark)
            first = False
    run_fast_import(repo_dir, stream_path)
    stream_path.unlink()


def main(argv=None) -> int:
    import argparse
    parser = argparse.ArgumentParser(prog="builder update")
    parser.add_argument("--repo", default=".")
    parser.add_argument("--cache", default=".cache")
    parser.add_argument("--rate", type=float, default=4.0)
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--today", default=_today())
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    summary = run_update(Path(args.repo), Path(args.cache), args.rate,
                         args.workers, args.today, args.dry_run)
    return 2 if "error" in summary else 0


if __name__ == "__main__":
    raise SystemExit(main())
