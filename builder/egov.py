"""e-Gov 法令 API クライアント（標準ライブラリのみ）。

- v2: /laws, /law_revisions/{id}, /law_data/{id or revision_id}
- v1: /updatelawlists/{yyyymmdd}（その日に登録された改正の一覧、XML）
- ディスクキャッシュ（gzip）必須。再実行時はネットワークを叩かない。
- 全体のレート制限（req/秒）をスレッド間で共有し、並列取得でも
  API に丁寧に。429/5xx は指数バックオフで再試行。
"""
from __future__ import annotations

import gzip
import hashlib
import http.client
import json
import threading
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

BASE_V2 = "https://laws.e-gov.go.jp/api/2"
BASE_V1 = "https://laws.e-gov.go.jp/api/1"
USER_AGENT = "laws-jp-builder/1.0 (+https://github.com/newbie1223/laws-jp)"


class NotFound(Exception):
    pass


class RateLimiter:
    """全体で rate req/秒 を超えないよう開始時刻を割り当てる。"""

    def __init__(self, rate: float):
        self.interval = 1.0 / rate if rate > 0 else 0.0
        self._lock = threading.Lock()
        self._next = 0.0

    def wait(self) -> None:
        if not self.interval:
            return
        with self._lock:
            now = time.monotonic()
            start = max(now, self._next)
            self._next = start + self.interval
        delay = start - now
        if delay > 0:
            time.sleep(delay)


class EgovClient:
    def __init__(self, cache_dir: Path, rate: float = 4.0, workers: int = 8):
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.limiter = RateLimiter(rate)
        self.workers = workers
        self._stats_lock = threading.Lock()
        self.stats = {"requests": 0, "cache_hits": 0, "bytes": 0, "errors": 0}

    def _cache_path(self, key: str) -> Path:
        safe = key.strip("/").replace("/", "_").replace("?", "_").replace("&", "_").replace("=", "-")
        digest = hashlib.sha1(key.encode()).hexdigest()[:8]
        return self.cache_dir / f"{safe}.{digest}.json.gz"

    def _read_cache(self, key: str):
        cache = self._cache_path(key)
        if cache.exists():
            with self._stats_lock:
                self.stats["cache_hits"] += 1
            return json.loads(gzip.decompress(cache.read_bytes()).decode("utf-8"))
        legacy = cache.with_suffix("")
        if legacy.exists():
            with self._stats_lock:
                self.stats["cache_hits"] += 1
            return json.loads(legacy.read_text(encoding="utf-8"))
        return None

    def _write_cache(self, key: str, raw: bytes) -> None:
        cache = self._cache_path(key)
        tmp = cache.with_suffix(f".tmp{threading.get_ident()}")
        tmp.write_bytes(gzip.compress(raw, compresslevel=6))
        tmp.replace(cache)

    def _fetch(self, url: str) -> bytes:
        last_error: Exception | None = None
        for attempt in range(6):
            self.limiter.wait()
            req = urllib.request.Request(
                url, headers={"User-Agent": USER_AGENT, "Accept-Encoding": "gzip"})
            try:
                with urllib.request.urlopen(req, timeout=90) as resp:
                    raw = resp.read()
                    if resp.headers.get("Content-Encoding") == "gzip":
                        raw = gzip.decompress(raw)
                with self._stats_lock:
                    self.stats["requests"] += 1
                    self.stats["bytes"] += len(raw)
                return raw
            except urllib.error.HTTPError as e:
                last_error = e
                if e.code == 404:
                    raise NotFound(url) from e
                if e.code != 429 and e.code < 500:
                    raise
                time.sleep(min(60, 2 ** attempt * 2))
            except (urllib.error.URLError, TimeoutError, OSError,
                    http.client.HTTPException) as e:
                last_error = e
                time.sleep(min(60, 2 ** attempt * 2))
        with self._stats_lock:
            self.stats["errors"] += 1
        raise RuntimeError(f"e-Gov API request failed: {url}") from last_error

    def get_json(self, path: str, *, use_cache: bool = True) -> dict:
        if use_cache:
            cached = self._read_cache(path)
            if cached is not None:
                return cached
        raw = self._fetch(BASE_V2 + path)
        self._write_cache(path, raw)
        return json.loads(raw.decode("utf-8"))

    def get_many(self, paths: list[str], *, use_cache: bool = True,
                 progress_label: str = "") -> dict[str, dict | None]:
        """並列取得。404 は None。進捗を標準出力に流す（Actions ログ用）。"""
        results: dict[str, dict | None] = {}
        done = 0
        started = time.monotonic()
        with ThreadPoolExecutor(max_workers=self.workers) as ex:
            futures = {ex.submit(self.get_json, p, use_cache=use_cache): p for p in paths}
            for fut in as_completed(list(futures)):
                path = futures.pop(fut)
                done += 1
                try:
                    results[path] = fut.result()
                except NotFound:
                    results[path] = None
                if progress_label and (done % 500 == 0 or done == len(paths)):
                    print(f"{progress_label}: {done}/{len(paths)} "
                          f"req={self.stats['requests']} hit={self.stats['cache_hits']} "
                          f"elapsed={time.monotonic() - started:.0f}s", flush=True)
        return results

    def ensure_cached(self, paths: list[str], *, progress_label: str = "") -> None:
        """キャッシュに揃えるだけ（結果は保持しない。メモリ節約）。"""
        done = 0
        started = time.monotonic()
        def fetch_and_discard(path):
            cache = self._cache_path(path)
            if cache.exists() or cache.with_suffix("").exists():
                with self._stats_lock:
                    self.stats["cache_hits"] += 1
                return None
            self.get_json(path)
            return None
        with ThreadPoolExecutor(max_workers=self.workers) as ex:
            futures = [ex.submit(fetch_and_discard, p) for p in paths]
            for fut in as_completed(futures):
                done += 1
                try:
                    fut.result()
                except NotFound:
                    pass
                if progress_label and (done % 500 == 0 or done == len(paths)):
                    print(f"{progress_label}: {done}/{len(paths)} "
                          f"req={self.stats['requests']} hit={self.stats['cache_hits']} "
                          f"elapsed={time.monotonic() - started:.0f}s", flush=True)

    def laws_all(self, *, fresh: bool = False) -> list[dict]:
        laws: list[dict] = []
        offset = 0
        while True:
            page = self.get_json(f"/laws?limit=5000&offset={offset}",
                                 use_cache=not fresh)
            laws.extend(page["laws"])
            if len(laws) >= page["total_count"] or not page["laws"]:
                return laws
            offset += len(page["laws"])

    def law_revisions(self, law_id: str, *, fresh: bool = False) -> dict:
        return self.get_json(f"/law_revisions/{law_id}", use_cache=not fresh)

    def law_data(self, law_id_or_revision_id: str) -> dict:
        return self.get_json(f"/law_data/{law_id_or_revision_id}")

    def updatelawlists(self, yyyymmdd: str) -> list[dict]:
        """その日に登録された改正の一覧。更新のない日は空リスト。"""
        key = f"v1_updatelawlists_{yyyymmdd}"
        cached = self._read_cache(key)
        if cached is not None:
            return cached
        try:
            raw = self._fetch(f"{BASE_V1}/updatelawlists/{yyyymmdd}")
        except NotFound:
            self._write_cache(key, b"[]")
            return []
        root = ET.fromstring(raw)
        rows = []
        for info in root.findall(".//LawNameListInfo"):
            rows.append({child.tag: (child.text or "") for child in info})
        self._write_cache(key, json.dumps(rows, ensure_ascii=False).encode("utf-8"))
        return rows
