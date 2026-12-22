"""初回構築: 全法令・全リビジョンから履歴リポジトリを作る。

取得はキャッシュ付き並列（全体レート制限）。Actions の6時間制限で
止まっても、キャッシュが残っていれば再実行で続きから取得できる。
構築した履歴は append-only の起点になるため、push は明示指定時のみ、
既存の構築済み main への上書きは --force-overwrite が必要。
"""
from __future__ import annotations

import copy
import datetime
import json
import os
import shutil
import subprocess
import sys
from collections import Counter
from pathlib import Path

from .crossref import TitleIndex
from .egov import EgovClient, NotFound
from .history import (AUTHOR_EMAIL, AUTHOR_NAME, FastImport, RevisionEvent,
                      commit_message, group_events, run_fast_import)
from .indexgen import generate_indexes, write_generated
from .layout import build_law_files, guess_top_path
from .manifest import law_entry, state_files, upcoming_entry

REPO_SLUG = os.environ.get("LAWS_JP_REPO", "newbie1223/laws-jp")


def _today() -> str:
    return datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=9))).date().isoformat()


def collect_events(client: EgovClient, laws: list[dict], today: str,
                   law_ids: set[str] | None = None):
    """法令一覧 + 全リビジョンから main / upcoming イベントを作る。"""
    selected = [x for x in laws
                if law_ids is None or x["law_info"]["law_id"] in law_ids]
    paths = [f"/law_revisions/{x['law_info']['law_id']}" for x in selected]
    client.ensure_cached(paths, progress_label="law_revisions")
    main_events: list[RevisionEvent] = []
    upcoming_events: list[RevisionEvent] = []
    law_infos: dict[str, dict] = {}
    title_index = TitleIndex()
    for entry in laws:
        info, rev = entry["law_info"], entry["revision_info"]
        title_index.add(rev.get("law_title"), info["law_id"])
        title_index.add(rev.get("abbrev"), info["law_id"])
    for entry in selected:
        info = entry["law_info"]
        law_id = info["law_id"]
        law_infos[law_id] = info
        try:
            data = client.law_revisions(law_id)
        except NotFound:
            data = None
        if not data:
            print(f"warning: revisions not found: {law_id}", file=sys.stderr)
            continue
        # キャッシュが古く現行リビジョンを含まない場合は取り直す
        current_id = entry["revision_info"].get("law_revision_id")
        rev_ids = {r.get("law_revision_id") for r in data.get("revisions", [])}
        if current_id and current_id not in rev_ids:
            try:
                data = client.law_revisions(law_id, fresh=True)
            except NotFound:
                pass
        for rev in data.get("revisions", []):
            title_index.add(rev.get("law_title"), law_id)
            event = RevisionEvent(law_id, info, rev)
            if not event.enforced:
                continue
            if event.enforced <= today and rev.get("current_revision_status") != "UnEnforced":
                main_events.append(event)
            else:
                upcoming_events.append(event)
    return selected, law_infos, title_index, main_events, upcoming_events


def fetch_bodies(client: EgovClient, events: list[RevisionEvent]) -> None:
    """リビジョン本文をキャッシュに揃える（廃止で削除するだけのものは除く）。

    本文はメモリに保持せず、描画時に1件ずつキャッシュから読む。
    """
    revision_ids = []
    seen = set()
    for event in events:
        if event.is_repeal and not event.rev.get("remain_in_force"):
            continue
        if event.revision_id not in seen:
            seen.add(event.revision_id)
            revision_ids.append(event.revision_id)
    paths = [f"/law_data/{rid}" for rid in revision_ids]
    client.ensure_cached(paths, progress_label="law_data")


class LawState:
    """構築中の各法令の現在状態（ファイル一覧・分割・manifest 項目）。"""

    def __init__(self, law_infos: dict[str, dict]):
        self.law_infos = law_infos
        self.files: dict[str, list[str]] = {}
        self.split: dict[str, bool] = {}
        self.manifest: dict[str, dict] = {}
        self.top_paths: dict[str, str] = {}

    def path_of_law(self, law_id: str) -> str | None:
        if law_id in self.top_paths:
            return self.top_paths[law_id]
        info = self.law_infos.get(law_id)
        if info:
            return guess_top_path(info.get("law_type", ""), law_id)
        return None

    def apply_event(self, event: RevisionEvent, body: dict | None,
                    title_index: TitleIndex) -> tuple[dict[str, str | None], bool]:
        """イベントを適用し、ファイル変更 {パス: 内容|None} と廃止かを返す。"""
        law_id = event.law_id
        previous = set(self.files.get(law_id, []))
        if event.is_repeal and not event.rev.get("remain_in_force"):
            changes = {path: None for path in previous}
            self.files[law_id] = []
            entry = law_entry(event.law_info, event.rev, files=[],
                              split=self.split.get(law_id, False))
            self.manifest[law_id] = entry
            return changes, True
        if body is None or not (body.get("law_full_text") or {}).get("children"):
            raise _SkippedRevision(event.revision_id)
        files, rendered, split = build_law_files(
            body, sticky_split=self.split.get(law_id, False),
            repo_slug=REPO_SLUG, title_index=title_index,
            path_of_law=self.path_of_law)
        self.split[law_id] = split
        self.files[law_id] = sorted(files)
        top = next((p for p in files
                    if p.endswith("README.md") or p.endswith(f"{law_id}.md")),
                   sorted(files)[0])
        self.top_paths[law_id] = top
        self.manifest[law_id] = law_entry(
            event.law_info, event.rev, files=sorted(files), split=split)
        changes: dict[str, str | None] = dict(files)
        for path in previous - set(files):
            changes[path] = None
        return changes, False


def _load_body(client: EgovClient, event: RevisionEvent) -> dict | None:
    if event.is_repeal and not event.rev.get("remain_in_force"):
        return None
    try:
        return client.law_data(event.revision_id)
    except NotFound:
        return None


class _SkippedRevision(Exception):
    pass


def build_history(client: EgovClient, out_dir: Path, scaffold_dir: Path,
                  today: str, law_ids: set[str] | None = None) -> dict:
    laws = client.laws_all(fresh=True)
    selected, law_infos, title_index, main_events, upcoming_events = \
        collect_events(client, laws, today, law_ids)
    print(f"laws={len(selected)} main_revisions={len(main_events)} "
          f"upcoming_revisions={len(upcoming_events)}", flush=True)
    fetch_bodies(client, main_events + upcoming_events)

    main_groups = group_events(main_events)
    upcoming_groups = group_events(upcoming_events)
    print(f"main_commits={len(main_groups)} upcoming_commits={len(upcoming_groups)}",
          flush=True)

    out_dir.mkdir(parents=True, exist_ok=True)
    stream_path = out_dir / ".fast-import.stream"
    state = LawState(law_infos)
    recent: list[dict] = []
    skipped_total: list[str] = []
    unknown_tags: Counter = Counter()
    max_file = (0, "")

    with open(stream_path, "wb") as stream:
        importer = FastImport(stream)
        for i, group in enumerate(main_groups, 1):
            changes: dict[str, str | None] = {}
            changed: list[tuple[str, str, bool]] = []
            skipped: list[str] = []
            for event in group.events:
                try:
                    event_changes, repealed = state.apply_event(
                        event, _load_body(client, event), title_index)
                except _SkippedRevision:
                    skipped.append(event.revision_id)
                    skipped_total.append(event.revision_id)
                    continue
                changes.update(event_changes)
                changed.append((event.rev.get("law_title", ""),
                                event.law_info.get("law_num", ""), repealed))
                for path, content in event_changes.items():
                    if content and len(content.encode()) > max_file[0]:
                        max_file = (len(content.encode()), path)
            if not changes and not skipped:
                continue
            importer.commit("refs/heads/main",
                            commit_message(group, changed, skipped),
                            group.date, changes,
                            from_mark=importer.last_commit_mark)
            recent.append({
                "date": group.date,
                "amendment_title": group.amendment_title,
                "laws": [{"title": e.rev.get("law_title", ""),
                          "path": state.top_paths.get(e.law_id, "")}
                         for e in group.events if e.law_id in state.top_paths],
            })
            if i % 2000 == 0:
                print(f"commits: {i}/{len(main_groups)}", flush=True)
    run_fast_import(out_dir, stream_path)
    stream_path.unlink()

    # 法令一覧にあるが main イベントがない法令（未施行の新規等）も manifest に
    for entry in selected:
        law_id = entry["law_info"]["law_id"]
        if law_id not in state.manifest:
            state.manifest[law_id] = law_entry(
                entry["law_info"], entry["revision_info"], files=[], split=False)

    upcoming_list = [upcoming_entry(e.law_id, e.law_info, e.rev)
                     for e in upcoming_events]
    app_state = {
        "manifest": {"generated_at": today, "total_count": len(laws),
                     "laws": state.manifest},
        "upcoming": {"revisions": upcoming_list},
        "recent": {"events": list(reversed(recent[-300:]))},
    }

    # スキャフォールド（builder・ワークフロー等）と索引を最終コミットに
    _git(out_dir, "checkout", "-q", "-f", "main")
    _overlay_scaffold(scaffold_dir, out_dir)
    write_generated(out_dir, {**generate_indexes(app_state, today),
                              **state_files(app_state)})
    _git(out_dir, "add", "-A")
    _git_commit(out_dir, f"索引と生成プログラムを追加（{today}）", today)

    # upcoming ブランチ: main の上に未施行改正を積む
    if upcoming_groups:
        main_head = _git(out_dir, "rev-parse", "HEAD", capture=True).strip()
        up_state = copy.deepcopy(state)
        with open(stream_path, "wb") as stream:
            importer = FastImport(stream)
            first = True
            for group in upcoming_groups:
                changes = {}
                changed = []
                skipped = []
                for event in group.events:
                    try:
                        event_changes, repealed = up_state.apply_event(
                            event, _load_body(client, event), title_index)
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
        run_fast_import(out_dir, stream_path)
        stream_path.unlink()

    summary = {
        "laws": len(selected), "main_revisions": len(main_events),
        "upcoming_revisions": len(upcoming_events),
        "main_commits": len(main_groups), "upcoming_commits": len(upcoming_groups),
        "skipped_revisions": len(skipped_total),
        "max_file_bytes": max_file[0], "max_file_path": max_file[1],
        "client": client.stats,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return summary


def _overlay_scaffold(scaffold_dir: Path, out_dir: Path) -> None:
    skip_dirs = {"laws", "index", "state", ".cache", ".git", "__pycache__"}
    for path in scaffold_dir.rglob("*"):
        rel = path.relative_to(scaffold_dir)
        if any(part in skip_dirs for part in rel.parts) or path.is_dir():
            continue
        if rel.as_posix() == "README.md":
            continue  # 生成ポータルで置き換える
        target = out_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)


def _git(repo: Path, *args: str, capture: bool = False) -> str:
    result = subprocess.run(["git", "-C", str(repo), *args],
                            check=True, capture_output=capture, text=True)
    return result.stdout if capture else ""


def commit_date(date: str) -> str:
    """git が記録できない 1970 年以前の日付は 1970-01-02 に寄せる。

    実際の施行日はコミットメッセージの Enforced トレーラーに残る。
    日次更新で古い施行日の法令が新規登録・訂正された場合にも必要。
    """
    return date if date and date >= "1970-01-02" else "1970-01-02"


def _git_commit(repo: Path, message: str, date: str) -> None:
    date = commit_date(date)
    env = dict(os.environ)
    env.update({
        "GIT_AUTHOR_NAME": AUTHOR_NAME, "GIT_AUTHOR_EMAIL": AUTHOR_EMAIL,
        "GIT_COMMITTER_NAME": AUTHOR_NAME, "GIT_COMMITTER_EMAIL": AUTHOR_EMAIL,
        "GIT_AUTHOR_DATE": f"{date}T00:00:00+09:00",
        "GIT_COMMITTER_DATE": f"{date}T00:00:00+09:00",
    })
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "--allow-empty",
                    "-m", message], check=True, env=env)


def main(argv=None) -> int:
    import argparse
    parser = argparse.ArgumentParser(prog="builder bootstrap")
    parser.add_argument("--cache", default=".cache")
    parser.add_argument("--out", required=True, help="構築先ディレクトリ")
    parser.add_argument("--scaffold-dir", default=".",
                        help="builder/ 等を含むスキャフォールド")
    parser.add_argument("--rate", type=float, default=4.0)
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--today", default=_today())
    parser.add_argument("--law-ids", default="",
                        help="カンマ区切り。指定時はその法令だけ（テスト用）")
    parser.add_argument("--push", action="store_true",
                        help="origin に main/upcoming を force-push する")
    parser.add_argument("--force-overwrite", action="store_true",
                        help="構築済み main の上書きを許可")
    args = parser.parse_args(argv)

    if args.push and not args.force_overwrite:
        # 既に構築済み（state/manifest.json がある）main は上書きしない
        check = subprocess.run(
            ["git", "ls-remote", "origin", "refs/heads/main"],
            capture_output=True, text=True)
        if check.stdout.strip():
            tree = subprocess.run(
                ["git", "cat-file", "-e", "origin/main:state/manifest.json"],
                capture_output=True)
            if tree.returncode == 0:
                print("error: main は構築済みです。上書きするなら "
                      "--force-overwrite を付けてください", file=sys.stderr)
                return 2

    client = EgovClient(Path(args.cache), rate=args.rate, workers=args.workers)
    law_ids = set(args.law_ids.split(",")) if args.law_ids else None
    out_dir = Path(args.out)
    build_history(client, out_dir, Path(args.scaffold_dir), args.today, law_ids)

    if args.push:
        # 認証情報はスキャフォールド側の checkout にあるため、そちらを
        # 経由して push する（build-repo 自体には remote がない）
        scaffold = Path(args.scaffold_dir)
        refspecs = []
        for branch in ("main", "upcoming"):
            exists = subprocess.run(
                ["git", "-C", str(out_dir), "rev-parse", "-q", "--verify",
                 f"refs/heads/{branch}"], capture_output=True)
            if exists.returncode == 0:
                refspecs.append(
                    f"+refs/heads/{branch}:refs/heads/bootstrap-{branch}")
        subprocess.run(["git", "-C", str(scaffold), "fetch", "-q",
                        str(out_dir.resolve()), *refspecs], check=True)
        push_specs = [f"bootstrap-{b}:{b}" for b in ("main", "upcoming")
                      if any(f"bootstrap-{b}" in r for r in refspecs)]
        subprocess.run(["git", "-C", str(scaffold), "push", "--force",
                        "origin", *push_specs], check=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
