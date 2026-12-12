"""状態管理: state/manifest.json / upcoming.json / recent.json。

manifest は「現在 main に入っている各法令の版」を表す正本。
日次更新の差分検知と索引生成はこれを基準にする。
"""
from __future__ import annotations

import json
from pathlib import Path

from .render import normalize_law_type

STATE_DIR = "state"


def law_entry(law_info: dict, rev: dict, *, files: list[str], split: bool) -> dict:
    return {
        "law_type": normalize_law_type(rev.get("law_type") or law_info.get("law_type", "")),
        "law_num": law_info.get("law_num", ""),
        "era": law_info.get("law_num_era", ""),
        "promulgation_date": law_info.get("promulgation_date", ""),
        "title": rev.get("law_title", ""),
        "title_kana": rev.get("law_title_kana", ""),
        "abbrev": rev.get("abbrev") or "",
        "category": rev.get("category", ""),
        "revision_id": rev.get("law_revision_id", ""),
        "updated": rev.get("updated", ""),
        "enforced": rev.get("amendment_enforcement_date") or "",
        "amendment_title": rev.get("amendment_law_title") or "",
        "amendment_num": rev.get("amendment_law_num") or "",
        "status": rev.get("current_revision_status", ""),
        "repeal_status": rev.get("repeal_status") or "None",
        "repeal_date": rev.get("repeal_date") or "",
        "files": files,
        "split": split,
    }


def is_in_force(entry: dict, today: str) -> bool:
    if entry.get("repeal_status") not in (None, "", "None"):
        return False
    if entry.get("status") == "Repeal":
        return False
    enforced = entry.get("enforced") or ""
    return bool(enforced) and enforced <= today


def upcoming_entry(law_id: str, law_info: dict, rev: dict) -> dict:
    return {
        "law_id": law_id,
        "title": rev.get("law_title", ""),
        "law_num": law_info.get("law_num", ""),
        "revision_id": rev.get("law_revision_id", ""),
        "enforcement_date": rev.get("amendment_enforcement_date") or "",
        "scheduled_date": rev.get("amendment_scheduled_enforcement_date") or "",
        "comment": rev.get("amendment_enforcement_comment") or "",
        "amendment_law_id": rev.get("amendment_law_id") or "",
        "amendment_title": rev.get("amendment_law_title") or "",
        "amendment_num": rev.get("amendment_law_num") or "",
        "promulgated": rev.get("amendment_promulgate_date") or "",
    }


def load_state(repo_dir: Path) -> dict:
    state = {"manifest": {"laws": {}}, "upcoming": {"revisions": []},
             "recent": {"events": []}}
    for name in state:
        path = repo_dir / STATE_DIR / f"{name}.json"
        if path.exists():
            state[name] = json.loads(path.read_text(encoding="utf-8"))
    return state


def state_files(state: dict) -> dict[str, str]:
    """state をリポジトリ内ファイル {パス: 内容} にする。"""
    out = {}
    for name, data in state.items():
        out[f"{STATE_DIR}/{name}.json"] = json.dumps(
            data, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
    return out
