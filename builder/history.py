"""改正イベントのグルーピングと git fast-import による履歴構築。

- 1コミット = 1本の改正法令の施行。グルーピングキーは (施行日, 改正法令ID)。
  段階施行（同じ改正法令が日を分けて施行）は日ごとに別コミット。
- コミット順序キーは (施行日, 改正法令の公布日, 改正法令ID)。
  同一施行日に複数リビジョンがある法令で実測した最小差分の鎖に一致する。
- 1970年以前の施行日は git が記録できないため 1970-01-02 に寄せ、
  実際の施行日を Enforced トレーラーに書く。
"""
from __future__ import annotations

import calendar
import hashlib
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

AUTHOR_NAME = "laws-jp"
AUTHOR_EMAIL = "laws-jp@users.noreply.github.com"
ZERO_AMENDMENT = {"", "000000000000000", None}


@dataclass
class RevisionEvent:
    law_id: str
    law_info: dict
    rev: dict

    @property
    def revision_id(self) -> str:
        return self.rev.get("law_revision_id", "")

    @property
    def enforced(self) -> str:
        return self.rev.get("amendment_enforcement_date") or ""

    @property
    def scheduled(self) -> str:
        return self.rev.get("amendment_scheduled_enforcement_date") or self.enforced

    @property
    def promulgated(self) -> str:
        return self.rev.get("amendment_promulgate_date") or ""

    @property
    def amendment_id(self) -> str:
        aid = self.rev.get("amendment_law_id")
        return "" if aid in ZERO_AMENDMENT else aid

    @property
    def is_new_law(self) -> bool:
        return not self.amendment_id

    @property
    def is_repeal(self) -> bool:
        return self.rev.get("repeal_status") not in (None, "", "None") \
            or self.rev.get("current_revision_status") == "Repeal"


@dataclass
class CommitGroup:
    date: str                       # 施行日
    amendment_id: str
    events: list[RevisionEvent] = field(default_factory=list)

    @property
    def sort_key(self):
        promulgated = min((e.promulgated or "9999-12-31") for e in self.events)
        return (self.date, promulgated, self.amendment_id)

    @property
    def amendment_title(self) -> str:
        for e in self.events:
            if e.rev.get("amendment_law_title"):
                return e.rev["amendment_law_title"]
        return self.events[0].rev.get("law_title", "") if self.events else ""

    @property
    def amendment_num(self) -> str:
        for e in self.events:
            if e.rev.get("amendment_law_num"):
                return e.rev["amendment_law_num"]
        return ""


def group_events(events: list[RevisionEvent]) -> list[CommitGroup]:
    groups: dict[tuple[str, str], CommitGroup] = {}
    for event in events:
        key_amendment = event.amendment_id or f"new:{event.law_id}"
        key = (event.enforced, key_amendment)
        group = groups.setdefault(key, CommitGroup(event.enforced, key_amendment))
        # 同じ法令が同じグループに複数ある場合は公布日の新しい方を残す
        existing = [e for e in group.events if e.law_id == event.law_id]
        if existing:
            if (event.promulgated or "") >= (existing[0].promulgated or ""):
                group.events.remove(existing[0])
                group.events.append(event)
        else:
            group.events.append(event)
    result = sorted(groups.values(), key=lambda g: g.sort_key)
    for group in result:
        group.events.sort(key=lambda e: e.law_id)
    return result


def commit_timestamp(date: str) -> int:
    """施行日 00:00 JST の Unix 時刻。1970年以前は 1970-01-02 に寄せる。"""
    if not date or date < "1970-01-02":
        date = "1970-01-02"
    year, month, day = (int(x) for x in date.split("-"))
    return calendar.timegm((year, month, day, 0, 0, 0)) - 9 * 3600


def commit_message(group: CommitGroup, changed: list[tuple[str, str, bool]],
                   skipped: list[str]) -> str:
    """changed: (法令名, 法令番号, 廃止か)"""
    title = group.amendment_title
    lines = [f"{title} 施行", ""]
    if group.amendment_num:
        lines.append(f"改正法令: {group.amendment_num}")
    promulgated = min((e.promulgated for e in group.events if e.promulgated),
                      default="")
    if promulgated:
        lines.append(f"公布日: {promulgated}")
    lines.append(f"施行日: {group.date}")
    lines.append("")
    lines.append("変更された法令:")
    for law_title, law_num, repealed in changed:
        suffix = "（廃止）" if repealed else ""
        lines.append(f"- {law_title}（{law_num}）{suffix}" if law_num
                     else f"- {law_title}{suffix}")
    lines.append("")
    if group.amendment_id and not group.amendment_id.startswith("new:"):
        lines.append(f"Amendment-Law-Id: {group.amendment_id}")
    lines.append(f"Enforced: {group.date}")
    for event in group.events:
        lines.append(f"Revision-Id: {event.revision_id}")
    for revision_id in skipped:
        lines.append(f"Skipped-Revision: {revision_id}")
    return "\n".join(lines) + "\n"


class FastImport:
    """git fast-import ストリーム生成。blob は内容ハッシュで重複排除。"""

    def __init__(self, out):
        self.out = out
        self._mark = 0
        self._blob_marks: dict[str, int] = {}
        self.last_commit_mark: int | None = None

    def _next_mark(self) -> int:
        self._mark += 1
        return self._mark

    def blob(self, content: str) -> int:
        digest = hashlib.sha1(content.encode("utf-8")).hexdigest()
        if digest in self._blob_marks:
            return self._blob_marks[digest]
        data = content.encode("utf-8")
        mark = self._next_mark()
        self.out.write(b"blob\n")
        self.out.write(f"mark :{mark}\n".encode())
        self.out.write(f"data {len(data)}\n".encode())
        self.out.write(data)
        self.out.write(b"\n")
        self._blob_marks[digest] = mark
        return mark

    def commit(self, ref: str, message: str, date: str,
               changes: dict[str, str | None],
               from_mark: int | None = None,
               from_ref: str | None = None) -> int:
        """changes: パス -> 内容（None は削除）。"""
        blob_marks = {path: (self.blob(content) if content is not None else None)
                      for path, content in changes.items()}
        mark = self._next_mark()
        ts = commit_timestamp(date)
        ident = f"{AUTHOR_NAME} <{AUTHOR_EMAIL}> {ts} +0900"
        msg = message.encode("utf-8")
        self.out.write(f"commit {ref}\n".encode())
        self.out.write(f"mark :{mark}\n".encode())
        self.out.write(f"author {ident}\n".encode())
        self.out.write(f"committer {ident}\n".encode())
        self.out.write(f"data {len(msg)}\n".encode())
        self.out.write(msg)
        if from_mark is not None:
            self.out.write(f"from :{from_mark}\n".encode())
        elif from_ref:
            self.out.write(f"from {from_ref}\n".encode())
        for path, blob_mark in sorted(blob_marks.items()):
            if blob_mark is None:
                self.out.write(f"D {path}\n".encode("utf-8"))
            else:
                self.out.write(f"M 100644 :{blob_mark} {path}\n".encode("utf-8"))
        self.out.write(b"\n")
        self.last_commit_mark = mark
        return mark


def run_fast_import(repo_dir: Path, stream_path: Path) -> None:
    repo_dir.mkdir(parents=True, exist_ok=True)
    if not (repo_dir / ".git").exists():
        subprocess.run(["git", "init", "-q", "-b", "main", str(repo_dir)],
                       check=True)
    with open(stream_path, "rb") as stream:
        # --force: upcoming ブランチの再生成（非fast-forward更新）に必要
        subprocess.run(["git", "-C", str(repo_dir), "fast-import",
                        "--quiet", "--force"],
                       stdin=stream, check=True)
