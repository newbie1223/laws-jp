# builder — laws-jp 生成プログラム

e-Gov 法令API（v2 / v1）から全法令を取得し、1コミット＝1改正法令の施行として
git 履歴を生成する。Python 標準ライブラリのみ。

## 構成

- `egov.py` — API クライアント。gzip ディスクキャッシュ、全体レート制限
  （既定 4 req/秒）付き並列取得、429/5xx は指数バックオフ
- `render.py` — law_full_text（XML由来JSON木）→ Markdown。
  frontmatter + ヘッダ表 + `<details>` 目次 + 条ごとの安定アンカー
  `<a name="art-709"></a>`。表は Markdown 表（結合セルは HTML 表）、
  図・様式は e-Gov 添付ファイルへのリンク。未知タグは子を描画して統計に記録
- `layout.py` — ファイル配置。400KiB 超の法令は編・章・附則・別表ごとに
  分割し、法令ディレクトリの README.md がトップになる（一度分割したら維持）
- `crossref.py` — 相互参照のリンク化。自法内の条参照（実在する条のみ）と、
  正式名・略称が索引に完全一致する他法参照だけを対象にする
- `history.py` — 改正イベントのグルーピング（施行日 × 改正法令）と
  git fast-import による履歴構築。1970年以前は日付を 1970-01-02 に寄せ、
  実施行日を `Enforced` トレーラーに書く
- `indexgen.py` — 索引生成（種別×五十音、略称、法令番号、最近の改正、
  未施行、廃止）とトップ README ポータル
- `manifest.py` — 状態管理（state/manifest.json 等）
- `bootstrap.py` — 初回構築（全履歴）。キャッシュで再開可能
- `update.py` — 日次更新。二本立て検知（v2 全件比較 + v1 登録リスト7日分）、
  異常判定、upcoming ブランチ再生成、索引は別コミット

## 使い方

```sh
python3 -m builder bootstrap --out ../build-repo --scaffold-dir . --push
python3 -m builder update --repo . --cache .cache
python3 -m builder fetch-revisions --cache .cache   # 規模の確定用
python3 -m builder preview --cache .cache --out preview
python3 -m unittest builder.test_builder
```

GitHub Actions では `.github/workflows/bootstrap.yml`（手動）と
`update.yml`（毎朝06:17 JST）がこれらを実行する。
取得キャッシュは actions/cache に保存され、再実行で続きから取得できる。

## 設計上の約束

- 条文の文字は変えない（見出し記号・アンカー・目次・リンクの付加のみ）
- main の履歴は作り直さない（append-only）。訂正は訂正コミットとして積む
- upcoming ブランチだけは毎日作り直す
- 索引と state の更新は改正コミットに混ぜず別コミットにする
