"""全履歴構築の所要時間・容量見積もり（実測値ベースのシナリオ計算）。

実測（2026-12-13, 試作時）:
- /laws total_count = 9,589（廃止・未施行含む）
- law_data 応答: 民法1.62MBで約0.7〜1.0秒、個人情報保護法0.56MB、憲法82KB
- law_revisions 応答: 約0.4〜1.1秒
- JSONサイズは Markdown の約1.9〜2.3倍、gzipキャッシュは JSON の約10%
- レンダリング: 民法748KBで0.04〜0.09秒（取得に比べ無視できる）

確定値（2026-12-13、law_revisions 全件取得済み）:
- 法令 9,589本、リビジョン総数 54,465（施行済み 53,105 / 未施行 1,360、
  うち廃止リビジョン 632）
- bootstrap のリクエスト総数 ≒ 2 + 9,589 + (54,465 - 632) ≒ 63,424。
  全体 4 req/秒で取得だけで約 4.4 時間。描画と合わせると Actions の
  6時間制限に近いため、キャッシュ再開前提で再実行する運用。
"""
from __future__ import annotations

LAWS = 9589


def estimate(revisions: int, avg_md_kb: float = 40) -> dict:
    requests = 2 + LAWS + revisions  # /laws 2回 + law_revisions全件 + law_data全リビジョン
    json_gb = revisions * avg_md_kb * 2.1 / 1e6
    return {
        "revisions": revisions,
        "requests": requests,
        # 逐次・最小間隔0.5秒（応答が速くても間隔が律速）
        "hours_sequential_0.5s": requests * 0.5 / 3600,
        # 逐次・平均応答0.35秒想定（間隔0.25秒）
        "hours_sequential_0.35s": requests * 0.35 / 3600,
        # 並列4・全体で4req/秒に制限
        "hours_parallel_4rps": requests / 4 / 3600,
        "cache_json_gb": json_gb,
        "cache_gzip_gb": json_gb * 0.10,
        "rendered_total_gb": revisions * avg_md_kb / 1e6,
    }


if __name__ == "__main__":
    for r in (54_465,):
        e = estimate(r)
        print(
            f"R={e['revisions']:,} req={e['requests']:,} "
            f"逐次0.5s={e['hours_sequential_0.5s']:.1f}h "
            f"逐次0.35s={e['hours_sequential_0.35s']:.1f}h "
            f"並列4req/s={e['hours_parallel_4rps']:.1f}h "
            f"cache(gzip)={e['cache_gzip_gb']:.2f}GB "
            f"生成Markdown総量={e['rendered_total_gb']:.1f}GB"
        )
