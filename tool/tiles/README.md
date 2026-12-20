# tool/tiles — カテゴリタイル生成パイプライン

Walking Kingdom のカテゴリタイル方式(`docs/architecture.md` 4章、企画書
18.3)向けに、OSM由来のGeoJSONから `category_tiles.sqlite` を生成する独立
したPythonツール。アプリ本体(Flutter/Dart)とは分離しており、`lib/` から
は参照しない。

ライセンス調査の詳細は `docs/tile-data-license-research.md` を参照
(ODbL、Overtureとの比較、日本のタグ充実度、抽出手順の実務)。**本READMEの
内容はその調査の結論を実行手順へ落としたもの。**

## 何を生成するか

- 緑地(green_space)・水域(waterside)・聖域(sanctuary)の3カテゴリを、
  Web Mercator z14タイルを128×128セル(1セル約19m四方。企画書の「約15m」
  という説明の近似値)にラスタライズし、セルごとに3ビットのフラグへ縮約する。
- 出力は `category_tiles.sqlite`(driftのゲーム進行DBとは別ファイル。
  `tiles(z, x, y, flags BLOB)` + `meta(version, source, attribution,
  generated_at, zoom, grid_size)`)。`flags` は128×128=16384バイトの非圧縮
  BLOB(gzip等での圧縮は0B-2後半の最適化候補として見送っている。必要になれば
  `sqlite_writer.py` でBLOB列を圧縮し、読み込み側で展開する形に変更する)。
  **`--zoom`/`--grid-size` を既定値(14/128)から変えて生成したDBは、
  Flutter側の `CategoryTileStore.open` が `meta.zoom`/`meta.grid_size` を
  `kCategoryTileZoom`/`kCategoryTileGridSize` と照合して拒否する
  ([StateError])。既定値を変える場合はDart側の定数も合わせて変更すること。**

## セットアップ

```bash
cd tool/tiles
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
```

**依存は `shapely` のみ**(バッファ・ポリゴン演算)。`shapely` 2.xは
GEOSをバンドルしたwheelを配布しているため、多くの環境で追加のネイティブ
ライブラリなしにインストールできる(このリポジトリでは Python 3.14.10 +
`shapely` 2.2.0 で動作確認済み。2026-12-20)。

PBFの前処理に使う `osmium` は Homebrew で入れる(`brew install osmium-tool`。
1.19.1 で確認)。

`pyosmium`(PBFをPythonから直接扱うバインディング)はここでは**依存に含め
ない**。PBFの前処理は下記のとおり `osmium` CLIツール(別途インストール)
で行い、本ツールへはGeoJSONとして渡す設計にしている。これにより、
`osmium`/コンパイル済みネイティブ拡張が入らない環境でも、GeoJSON入力さえ
用意できればタイル生成そのものは動く。

## パイプライン全体

```text
Geofabrik地域抽出(.osm.pbf)
  ↓ osmium extract(対象地域のbboxへ切り出し)
  ↓ osmium tags-filter(カテゴリタグのみ抽出)
  ↓ osmium export(GeoJSONへ変換。実際に使っている手順。ogr2ogrは代替手段)
  ↓ wk-build-tiles(本ツール。分類・バッファ・ラスタライズ・SQLite書き出し)
category_tiles.sqlite
```

### 1. Geofabrikから地域抽出を取得

```bash
curl -O https://download.geofabrik.de/asia/japan/kanto-latest.osm.pbf
```

取得したURLと日付を記録すること(再現性のため。`--source` 引数にそのまま
使う)。ODbL 1.0。

### 2. 対象自治体のbboxへ切り出し(osmium extract)

```bash
osmium extract -b <minlon,minlat,maxlon,maxlat> kanto-latest.osm.pbf -o city.osm.pbf
```

### 3. カテゴリタグのみ抽出(osmium tags-filter)

```bash
osmium tags-filter city.osm.pbf \
  a/leisure=park,garden a/landuse=forest,grass,recreation_ground,religious \
  a/natural=wood,water nwr/waterway nwr/natural=coastline \
  nwr/amenity=place_of_worship nwr/historic \
  -o categories.osm.pbf
```

`nwr/` はノード・ウェイ・リレーションすべてを対象にする(神社ノードや
ウェイのみの水路も取りこぼさないため)。デフォルトでマッチ対象が参照する
ノード等も出力に含まれるため、後続のジオメトリ再構成が可能。

### 4. GeoJSONへ変換

**実際の手順は `osmium export`**(以下)。`osmium export` はOSMの全タグを
`feature.properties` へ平坦なキーとして直接書き出すため、`ogr2ogr` で起こり
得る `other_tags`(HStore形式にまとめられて本ツールから見えなくなる)問題が
発生しない。

```bash
osmium export categories.osm.pbf -o categories.geojson
```

出力形式は `-o` に渡したファイル拡張子(`.geojson`)から自動判定される。
本ツールは `feature["tags"]` または `feature["properties"]` をそのままキー
参照するため、`osmium export` の出力(properties直下にタグがフラットに並ぶ
GeoJSON)をそのまま渡せる。

**`ogr2ogr` + `osmconf.ini` は代替手段**(環境によっては`osmium`がなく
GDAL/`ogr2ogr`しか使えない場合に限り検討する):

```bash
ogr2ogr -f GeoJSON categories.geojson categories.osm.pbf points lines multipolygons \
  -oo CONFIG_FILE=osmconf.ini
```

この場合 `osmconf.ini` で `leisure`/`landuse`/`natural`/`waterway`/
`amenity`/`historic` タグをすべて属性として出力するよう指定すること
(デフォルト設定では一部タグが落ちる)。`points`/`lines`/`multipolygons`
の3レイヤーをそれぞれ出力し、本ツールへはまとめて(または個別に複数
ファイルとして)渡す。また、`ogr2ogr` の出力する属性キー名がGDALの
バージョン・設定によって `other_tags`(HStore形式)にまとまる場合がある。
その場合は事前に展開して `{"leisure": "park", ...}` のような平坦な
プロパティに変換してから本ツールへ渡すこと(加工スクリプトはこの
リポジトリに含めていない)。

### 5. タイル生成(本ツール)

```bash
wk-build-tiles categories.geojson \
  -o category_tiles.sqlite \
  --source "Geofabrik kanto-latest.osm.pbf (downloaded 2026-08-01), city=<自治体名>" \
  --version "2026-08-01"
```

複数のGeoJSONファイル(points/lines/multipolygonsを分けて出力した場合等)
はまとめて渡せる:

```bash
wk-build-tiles points.geojson lines.geojson multipolygons.geojson -o category_tiles.sqlite --source "..."
```

主なオプション:

| オプション | デフォルト | 内容 |
|---|---|---|
| `--zoom` | 14 | タイルズームレベル |
| `--grid-size` | 128 | タイル1辺あたりのセル数 |
| `--node-buffer-m` | 40.0 | ノード(Point)ジオメトリのバッファ半径(m)。神社等の境内ポリゴンがない登録(`docs/tile-data-license-research.md` 3章)を面として扱うため、30〜50mの範囲を推奨 |
| `--attribution` | ODbL/OSM帰属文言のデフォルト | `meta.attribution` に書き込む文言。地域名等を含めてカスタマイズ可 |

waterway種別ごとのバッファ幅(river/canal/stream/drain/ditch)は
`src/wk_category_tiles/classify.py` の `WATERWAY_BUFFER_M` にハードコード
してある。実データでの検証(M13知見・被験者地域ごとの追加検証)で調整が
必要になった場合はそこを直接編集する。

### 5b. z10シャード配信パッケージの生成(M38b-2)

`--shard-z10` を付けると、単一の `category_tiles.sqlite` の代わりに
**z10タイル(約30km四方)ごとのパッケージ** `tiles_z10_<x>_<y>.sqlite.gz` と
`manifest.json` を `--out-dir` へ書き出す(設計:
`docs/superpowers/specs/2026-08-25-tile-distribution-design.md` §2・§4)。

```bash
wk-build-tiles categories.geojson --shard-z10 \
  --out-dir dist/tiles-v20260906 \
  --generation 1 \
  --base-url https://github.com/andgenie/walking-kingdom-tiles/releases/download/tiles-v20260906/ \
  --source "Geofabrik kanto-latest.osm.pbf (downloaded ...), region=..." \
  --source-sha256 <pbfのsha256> --tool-commit "$(git rev-parse --short HEAD)" \
  --version 2026-09-06
```

- `--generation`: manifestの世代(整数、リリースごとに+1)。本ツールでは全パッケージの
  `shardGeneration` も同値になる(シャード単位の据え置きはM38c)
- 各パッケージは書き出し直後に自己検証する(meta1行・z10列一致・全行z==14・
  シャード範囲内・flags長)。アプリ側も同じ条件で再検証する
- 空シャード(該当カテゴリのタイルが1枚もない)はファイルを作らない
- 出力は決定的(同一の全引数(meta引数を含む)・同一ビルド環境(Python/SQLite/zlibが同版)
  のとき、`--generated-at` を固定すれば同じsha256)

既存の `category_tiles.sqlite` を再分割するだけなら `wk-shard-sqlite`:

```bash
wk-shard-sqlite assets/tiles/category_tiles.sqlite --out-dir dist/... --generation 1 --base-url https://.../
```

(meta の version/source/attribution は元DBから引き継ぐ。`--version` 等で上書き可)

### 5c. 全国生成(`wk-build-japan`、M42)

日本全体の PBF(約2.3GB)から、約30km四方の区画(z10)ごとのパッケージと、公開用の
`manifest.json` までを作る、**再開できるバッチ**。`osmium` が要る(実物の osmium 1.19.1 を
`tests/test_japan_real_osmium.py` で通し、コマンドの形・地物の無いブロック・ブロックの継ぎ目の一致を
確かめている。全国規模のメモリと時間は、下記のとおり首都圏での試しで測る)。

処理の流れ: ① `osmium tags-filter` でカテゴリのタグだけ残す(`filtered.osm.pbf`)→
② `osmium renumber` で ID を詰め直す(`renumbered.osm.pbf`。ID が大きく散らばった入力への
`osmium extract` はメモリを数十GB使い、詰め直すと1GB程度に収まる)→
③ ブロックを束(既定100ブロック)にして `renumbered.osm.pbf` から `osmium extract` →
④ ブロックごとに `osmium export` → タイル生成 → ⑤ 全ブロック成功なら集約して `release/`。

```bash
wk-build-japan \
  --pbf japan-latest.osm.pbf --pbf-sha256 <pbfのsha256> \
  --work-dir /path/to/tiles-work/2026-12-20 \
  --generation 2 \
  --base-url https://github.com/andgenie/walking-kingdom-tiles/releases/download/tiles-v20261220/ \
  --generated-at 2026-12-20T00:00:00+00:00 \
  --source "Geofabrik japan-latest.osm.pbf (downloaded 2026-12-20)" \
  --previous-manifest /path/to/published-manifest.json \
  --tool-commit "$(git rev-parse --short HEAD)" \
  --jobs 1
```

- `--pbf-sha256` は実際のファイルから計算して照合する(違えば何もせず失敗)。
- `--base-url` は**新しく上げるファイル**の URL の元。据え置く区画は前回の URL のまま。
- `--bbox W,S,E,N`(既定は日本全体 `122,20,154,46`)、`--block-size`(既定 4。ブロックは
  z10 区画 4×4)、`--jobs`(ブロックを並行に処理する数。既定 1)、`--extract-batch-size`
  (1回の `osmium extract` に入れるブロック数、1〜500。既定 100)、`--version`(既定 `1`)。
- **`--jobs` と `--extract-batch-size` は、首都圏での試し(`--bbox` で絞る)でメモリと時間を測ってから
  決める。`--jobs N` はブロックの GeoJSON を N 個同時にメモリへ読む。** この2つは `run.json` の
  照合に含めない(変えて再開してよい)。ブロックが1つ終わるたびに、区画数・所要秒・そのプロセスの
  最大 RSS を標準エラーへ1行出す(`osmium extract` の束ごとの開始と終了も)。Ctrl-C で止めると、
  待機中のブロックは取り消して終わる。
- `--generated-at` は空でなく、タイムゾーン付きの ISO8601 であること(例 `2026-12-20T00:00:00+00:00`)。
- **`--previous-manifest` には、直前に公開した manifest.json を渡す。** 古いものを渡しても
  ツールは検出できず、端末が更新を取り込まない・取り直さないことがある。公開中の manifest
  (`https://github.com/andgenie/walking-kingdom-tiles/releases/latest/download/manifest.json`)
  を取得して、渡すファイルとバイト一致することを確かめてから実行する。初回(前回なし)は付けない。

`work-dir` は毎回新しく作った専用のフォルダを使う。

`work-dir` の中身:

```text
run.json                  実行の条件(再開時に照合する)
filtered.osm.pbf          カテゴリのタグだけ残した PBF
renumbered.osm.pbf        filtered の ID を詰め直したもの(osmium extract の入力)
prefectures.geojson       都道府県(admin_level=4)の境界。区画の呼び名の元
blocks/<block>/out/       ブロックごとのパッケージと manifest.json
blocks/<block>/.done      そのブロックが完了した印(中身は区画の数)。完了の判定は `.done` と
                          `out/manifest.json` の両方があること(片方だけなら作り直す)
labels.json               区画の呼び名
release/                  新しく上げるファイル + 最終の manifest.json(これが成果物)
```

**再開のしかた**: 止まったら、**まったく同じ引数で**もう一度実行する(`--jobs` と `--extract-batch-size` だけは変えてよい)。
`.done` と `out/manifest.json` の両方があるブロックは触らず、残りだけをやり直す。書きかけの中間ファイルは `.partial` の名前で
作り、できあがってから名前を付けるので、途中で止まった実行の残りが完成品と取り違えられることはない。
失敗したブロックがあれば集約せず、ブロック名を並べて終了コード1で終わる(直して再実行する)。
全ブロックが終わったあとの再実行は、ブロックを飛ばして `labels.json` と `release/` を作り直す
(結果は同じバイト列になる)。

**`work-dir` を新しくする条件**: `run.json` が無いのに成果物(`filtered.osm.pbf`・`renumbered.osm.pbf`・
`prefectures.geojson`・`blocks/`・`labels.json`・`release/`)がある `work-dir` は、条件を確かめられないので
拒否する(新しい `work-dir` を使う)。`--tool-commit` を付けて実行した `work-dir` は、コードを直して
別のコミットになると再開できない(`run.json` の照合で拒否される)。新しい `work-dir` で最初からやり直す。
また、`run.json` に記録した条件(PBF の sha256・`--generated-at`・
`--block-size`・`--bbox`・`--source`・`--version`・`--generation`・`--tool-commit`・`--base-url`・
`--previous-manifest` の中身)のどれかが変わるなら、同じ `work-dir` は使えない(違えば何もせず
失敗する)。古い出力が混ざるのを防ぐため。やり直すときは新しい `work-dir` を使う。

終わりに、区画の数・新しく上げるファイルの数と合計バイト数・最大のファイル・据え置いた区画の数・
空だったブロックの数を標準出力へ出す。ディスクは、束(既定100ブロック)ずつ切り出して処理するため、
`filtered.osm.pbf`・`renumbered.osm.pbf` と1束分の途中ファイルのぶんが要る。

#### リリース手順(手動。公開操作なので、実行前に必ず👤確認)

1. `wk-build-japan` で `work-dir/release/` を作る(上の 5c)。
2. 終わりの要約と `release/manifest.json` を確かめる(区画の数・据え置いた数・最大ファイル・
   `provenance`・`manifestGeneration`)。あわせて公開前の検査として、全ファイルの sha256・size の照合、
   gunzip して `verify_package` と `PRAGMA integrity_check` を行う。
3. 公開リポジトリ `andgenie/walking-kingdom-tiles` の生成記録(README)と `tool/tiles` の
   スナップショット、リポジトリ直下の `manifest.json`(`release/manifest.json` のコピー。
   アプリ埋め込みのフォールバック URL
   `https://raw.githubusercontent.com/andgenie/walking-kingdom-tiles/main/manifest.json` が
   参照する)を更新するコミットを**手元で**作る(まだ push しない)。

以降の公開操作は、人の確認を取ってから実行する。`<tag>` は `tiles-vYYYYMMDD`、`<repo>` は
`andgenie/walking-kingdom-tiles`。**1つの Release に置けるファイルは最大1000個。**

1. `gh release view <tag> -R <repo>` が not found であることを確かめる(同じタグが無い)。
2. `gh release create <tag> -R <repo> --draft --title … --notes-file …`(ファイルは付けない)。
3. `release/*.sqlite.gz` を100件ずつ `gh release upload` で上げる。
4. `release/manifest.json` を `gh release upload` で上げる。
5. `gh release view <tag> -R <repo> --json isDraft,assets` で、下書きであること、資産の数が
   区画数+1であること、名前と size が manifest と一致することを確かめる(足りない分だけ上げ直す)。
6. `gh release edit <tag> -R <repo> --draft=false --latest` で公開する。
7. `gh api repos/<repo>/releases/latest --jq .tag_name` が `<tag>` を返すこと、
   `releases/latest/download/manifest.json` が手元の `release/manifest.json` とバイト一致することを確かめる。
8. 最後に公開リポジトリへ push する(直下の `manifest.json`・生成記録・`tool/tiles` のスナップショット)。
9. **配布済みの Release は消さない**(据え置いた区画の URL が古い Release を指す。ODbL 上の入手可能性の
   維持でもある、spec §3)。公開した世代に不具合が見つかったら、同じ世代を差し替えず、新しい世代を発行する。
10. アプリ側の埋め込み manifest URL がこのリリースを指すことを確認する(M38b-3)。

## タグ分類ルール

`docs/architecture.md` 4章・企画書7.1/18.3準拠(`classify.py` に実装):

| カテゴリ | 一致条件 |
|---|---|
| 緑地(green_space) | `leisure=park\|garden`、`landuse=forest\|grass\|recreation_ground`、`natural=wood` |
| 水域(waterside) | `natural=water`、`waterway=*`(ライン、種別ごとの幅でバッファ)、`natural=coastline`(海岸線、バッファ) |
| 聖域(sanctuary) | `amenity=place_of_worship`、`landuse=religious`、`historic=*`(値を問わずキーの存在で判定。値が空/nullのものは対象外) |

ノードのみの登録(神社等)は `--node-buffer-m` の半径でポリゴン化してから
ラスタライズする。これは日本の神社・寺院がノードのみで登録されがちだと
いう調査結果(`docs/tile-data-license-research.md` 3章)への対応。

## テスト

```bash
cd tool/tiles
source .venv/bin/activate
pytest -q
```

- `tests/test_mercator.py`: タイル座標変換のゴールデンテスト。ここで使う
  既知座標(東京駅ほか)は `test/core/geo/tile_coordinates_test.dart`
  (Dart側)と共有しており、生成側・端末側で同一の(z, x, y, cellX, cellY)
  へ写像されることを両言語でそれぞれ検証している。より広いベクタ集合は
  `test/fixtures/geo/tile_coordinate_vectors.json` を両言語のテストが
  共通で読み込む形にしている(次項)。
- `tests/test_classify.py`: タグ分類・バッファのユニットテスト。
- `tests/test_pipeline_golden.py`: **既知地点ゴールデンテスト**
  (`docs/architecture.md` 4章で要求されているもの)。
  `tests/fixtures/known_points.geojson`(公園・神社ノード・河川ラインを
  含む、手作りの小さなフィクスチャ。実OSMデータはダウンロードしない)を
  分類・バッファ・ラスタライズ・SQLite書き出しまでフルパイプラインで処理
  し、既知の緯度経度がそれぞれ期待するカテゴリビットになっているかを検証
  する。
- `tests/test_japan_batch.py` / `test_japan_batch_run.py` / `test_japan_cli.py`: 全国バッチ(M42)。
  `tests/fake_osmium.py` が osmium の偽物で、実物の `osmium` や実データは使わない。
- `tests/test_japan_real_osmium.py`: 実物の `osmium`(無ければ飛ばす)に人工の小さなデータを通し、
  分割しない場合と区画ごとの中身のハッシュが一致することを確かめる。
- `tests/test_sharding.py` / `test_sqlite_writer.py` / `test_package.py` / `test_manifest.py` /
  `test_cli_shard.py`: M38b-2 のシャーディング・パッケージ・manifest。
  `test_cli_shard.py` は既知地点ゴールデンをシャード経由でも検証する。

このフィクスチャから実際に生成した小さな `category_tiles.sqlite` を
`test/fixtures/category_tiles/tiny_category_tiles.sqlite`
(メインリポジトリ側)にコピーしてあり、Flutter側の `CategoryTileStore`
のテストが読み込む。再生成する場合:

```bash
wk-build-tiles tests/fixtures/known_points.geojson \
  -o /path/to/output/tiny_category_tiles.sqlite \
  --source "tests/fixtures/known_points.geojson (invented test fixture, not real OSM data)" \
  --version "test-fixture-1"
```

### 共有ベクタ(`tile_coordinate_vectors.json`)の再生成

`test/fixtures/geo/tile_coordinate_vectors.json`
は、東京駅ほかの既知座標に加えて日本域四隅・セル境界/タイル境界の直前直後
(境界ちょうどは2 ULPの言語間差でflakyになるため±1e-7度オフセット対の
み)・Web Mercator上限(`WEB_MERCATOR_MAX_LATITUDE`)・クランプされる入力
(lat=90, lon=180)を含む共有ゴールデンベクタ集合。**値は常にPython実装
(`wk_category_tiles.mercator`)から生成し、手入力しない。**
`tool/tiles/tests/test_mercator.py` と
`test/core/geo/tile_coordinates_test.dart` の両方がこの同じJSONを読み込む。

タイル座標の計算式を変更した場合は、以下のスニペットで再生成すること
(`_generated_by` フィールドにもこの節を指す説明を残してある):

```bash
cd tool/tiles
source .venv/bin/activate
python3 - <<'PYEOF'
import json
from wk_category_tiles.mercator import cell_index, cell_bounds, tile_bounds, WEB_MERCATOR_MAX_LATITUDE

ZOOM, GRID = 14, 128
vectors = []

def add(name, lat, lon):
    tx, ty, cx, cy = cell_index(lat, lon, ZOOM, GRID)
    vectors.append({"name": name, "lat": lat, "lon": lon, "x": tx, "y": ty, "cellX": cx, "cellY": cy})

add("tokyo_station", 35.681236, 139.767125)
add("far_away_point", 35.0, 139.0)
add("japan_sw_corner", 24.0, 123.0)
add("japan_se_corner", 24.0, 146.0)
add("japan_nw_corner", 46.0, 123.0)
add("japan_ne_corner", 46.0, 146.0)

tx, ty, cx, cy = cell_index(35.681236, 139.767125, ZOOM, GRID)
west, south, east, north = cell_bounds(ZOOM, tx, ty, cx, cy, GRID)
add("cell_boundary_west_minus_offset", 35.681236, west - 1e-7)
add("cell_boundary_west_plus_offset", 35.681236, west + 1e-7)

tw, ts, te, tn = tile_bounds(ZOOM, tx, ty)
add("tile_boundary_west_minus_offset", 35.681236, tw - 1e-7)
add("tile_boundary_west_plus_offset", 35.681236, tw + 1e-7)

add("mercator_max_latitude_north", WEB_MERCATOR_MAX_LATITUDE, 139.0)
add("mercator_max_latitude_south", -WEB_MERCATOR_MAX_LATITUDE, 139.0)
add("clamped_lat_90", 90.0, 139.0)
add("clamped_lon_180", 35.0, 180.0)

doc = {
    "zoom": ZOOM,
    "gridSize": GRID,
    "_generated_by": (
        "tool/tiles/.venv/bin/python3 (see generation snippet in "
        "tool/tiles/README.md '共有ベクタの再生成' section) using "
        "wk_category_tiles.mercator.cell_index/cell_bounds/tile_bounds"
    ),
    "vectors": vectors,
}
with open("../../test/fixtures/geo/tile_coordinate_vectors.json", "w") as f:
    json.dump(doc, f, indent=2, ensure_ascii=False)
    f.write("\n")
PYEOF
```

境界ちょうどの座標(オフセットなし)は共有ベクタに含めないこと
(2 ULPの言語間差でflakyになるため。却下済み)。

## ライセンス上の注意(要点。詳細は docs/tile-data-license-research.md)

- 元データはOSM(ODbL 1.0)。本ツールが生成する `category_tiles.sqlite`
  は**Derivative Databaseとして扱う**(座標→カテゴリの機械照会用データで
  あり、Produced Work=印刷物・画像の類とは主張しない、という安全側の解釈)。
- タイルDBはアプリ配布時にゲーム進行DB(drift)と**別ファイル**にする
  こと。データタイプ単位で分離されていればCollective Databaseとなり、
  share-alike義務がゲームデータへ波及しない
  (OSMF Collective Database Guideline)。
- アプリ内クレジット画面に帰属表記を常設すること(文面案は
  `docs/tile-data-license-research.md` 6章)。`meta.attribution` の
  デフォルト値もこの文面を使っている。
- ODbL 4.6(受領者への機械可読コピー提供義務)対応として、タイル一式
  または本ツール(生成パイプライン)を公開リポジトリ/配布ページに置く
  ことを推奨(App Store配布のDRM論点を消すための並行配布。詳細は
  research.md 1章)。

## 被験者地域分の生成ガイド(0B-2 M13/M15〜)

1. 被験者の生活圏を含む都道府県または市区町村単位でGeofabrik地域抽出を
   ダウンロードし、URLと日付を記録する。
2. `osmium extract` で被験者ごとの生活圏(セッション実測範囲+マージン、
   目安5km四方程度)へ切り出す。複数被験者の生活圏が近ければ1回の抽出で
   まとめてよい。
3. 上記パイプラインで `category_tiles.sqlite` を生成し、
   `--source`/`--attribution` に地域名・取得日を明記する。
4. 生成後、`docs/tile-data-license-research.md` 3章の懸念(神社仏閣の
   ノードのみ登録、河川のライン水路のみ登録)を踏まえ、被験者の生活圏内の
   既知の公園・神社・河川で目視・簡易スクリプトによる抜き取り確認を行う
   (自動ゴールデンテストは `tests/fixtures/` の一般化されたフィクスチャ
   のみをカバーし、地域固有のデータ品質までは検証しない)。
5. 実データの `assets/tiles/` への同梱可否・配布方式はM16で判断する
   (`docs/development-plan.md`)。M15時点ではこのツールと生成物の置き場所
   ・帰属表記の仕組みを用意するところまでが範囲。
