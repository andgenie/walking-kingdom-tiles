# walking-kingdom-tiles

Walking Kingdom(AI街歩き王国RPG、開発中)が地形カテゴリ判定に使う
**カテゴリタイルデータベース**と、その**生成パイプライン**の公開リポジトリです。

このリポジトリは、OpenStreetMap データから作成した派生データベース
(Derivative Database)を Open Database License (ODbL) v1.0 の定めに従って
公開するためのものです(ODbL 4.6 の機械可読コピーの提供、4.7 の並行配布)。

## 帰属表示 / Attribution

© OpenStreetMap contributors. Contains information from OpenStreetMap,
which is made available under the Open Database License (ODbL) v1.0.
The derived tile database in this repository is also available under ODbL v1.0.

- https://www.openstreetmap.org/copyright
- https://opendatacommons.org/licenses/odbl/1-0/
- 本リポジトリのライセンス本文: [LICENSE](./LICENSE)

## 何が入っているか

| パス | 内容 |
|---|---|
| `tiles/category_tiles.sqlite` | 派生データベース本体(Derivative Database)。緑地・水域・聖域の3カテゴリを Web Mercator z14 タイル×128×128セルにラスタライズし、セルごとに3ビットのフラグへ縮約したもの。現在は**渋谷エリア(東京)の35タイル、約610KB**(技術検証用) |
| `tiles/checksums.sha256` | 上記ファイルの SHA-256 |
| `manifest.json` | 配信パッケージ(GitHub Releases)の一覧。下の「配信パッケージ」を参照 |
| `tool/tiles/` | 生成パイプライン(Python)。`wk-build-tiles` は OSM由来のGeoJSONから上記SQLiteを生成する。`wk-build-japan` は日本全国分の配信パッケージと `manifest.json` を生成する。**「元データからどう変更を加えたか」の機械可読な記述**(ODbL 4.6 (b))に相当する |
| `test/fixtures/geo/tile_coordinate_vectors.json` | タイル座標変換の共有テストベクタ(`tool/tiles/tests/test_mercator.py` が参照。アプリ本体と同じ値) |
| `test/fixtures/tile_packages/` | 配信パッケージの世代1(Release `tiles-v20260906`)と同じ `manifest.json` と1パッケージ。`tool/tiles/tests/` が参照する |
| `assets/tiles/category_tiles.sqlite` | `tiles/category_tiles.sqlite` へのシンボリックリンク(`tool/tiles/tests/` がアプリ本体と同じ場所を参照するため) |
| `LICENSE` | ODbL v1.0 本文 |

### スキーマ

- `tiles(z INTEGER, x INTEGER, y INTEGER, flags BLOB)` — `z` は常に 14。`flags` は 128×128 = 16384 バイトの非圧縮 BLOB。各バイトは1セルで、bit0=緑地(green_space)、bit1=水域(waterside)、bit2=聖域(sanctuary)。フラグが全てゼロのタイルは行を持たない(スパース格納)
- `meta(version, source, attribution, generated_at, zoom, grid_size)` — 1行。`zoom`=14、`grid_size`=128

## 生成記録(再現性のための情報): `tiles/category_tiles.sqlite`

現在の `tiles/category_tiles.sqlite` は次の手順・入力から生成しました。

- **元データ**: Geofabrik `kanto-latest.osm.pbf`
  - URL: https://download.geofabrik.de/asia/japan/kanto-latest.osm.pbf
  - 取得日時: 2026-08-17T04:54:38Z
  - サイズ: 489,525,906 bytes
  - SHA-256: `422cc79ad23f129690cc78bf670b1d2e964af067d04348976a42cd9cc996c22f`
  - ライセンス: ODbL 1.0
- **抽出範囲(`osmium extract` に与えた bbox)**: `139.65,35.635,139.73,35.70`(渋谷区周辺、東京)
- **成果物の実カバー範囲**: 経度 139.5703〜139.7461 / 緯度 35.6037〜35.7287(`osmium extract` の既定の切断挙動により、bbox をまたぐウェイ全体が含まれるため入力 bbox より広い)
- **パイプライン**:

```text
kanto-latest.osm.pbf
  ↓ osmium extract -b 139.65,35.635,139.73,35.70 → shibuya.osm.pbf
  ↓ osmium tags-filter(下記タグ) → categories.osm.pbf
  ↓ osmium export → categories.geojson
  ↓ wk-build-tiles(tool/tiles/) → category_tiles.sqlite
```

```bash
osmium extract -b 139.65,35.635,139.73,35.70 kanto-latest.osm.pbf -o shibuya.osm.pbf
osmium tags-filter shibuya.osm.pbf \
  a/leisure=park,garden a/landuse=forest,grass,recreation_ground,religious \
  a/natural=wood,water nwr/waterway nwr/natural=coastline \
  nwr/amenity=place_of_worship nwr/historic \
  -o categories.osm.pbf
osmium export categories.osm.pbf -o categories.geojson
wk-build-tiles categories.geojson -o category_tiles.sqlite \
  --source "Geofabrik kanto-latest.osm.pbf (downloaded 2026-08-17T04:54:38Z), bbox=139.65,35.635,139.73,35.70 (Shibuya-ku area, Tokyo), pipeline: osmium extract -> osmium tags-filter -> osmium export"
```

- **中間生成物の SHA-256**(中間ファイル本体は含めていません):

```
422cc79ad23f129690cc78bf670b1d2e964af067d04348976a42cd9cc996c22f  kanto-latest.osm.pbf
cf634750b82abd85e024dc9939c51423da1c559760c15603777951f9dabad8e0  shibuya.osm.pbf
8bfeed030ab4ed66040234f117a767679fb7703cc47c48caed6037ccba8906f5  categories.osm.pbf
6c670ee98a81960fbbadce336c23ce27290cdee5e70f18a2ffb4dd90addc9dac  categories.geojson
791b7cd0ca69097c1095e6498e4b4d64fda94285c26cc9536f79b43c7303d295  category_tiles.sqlite
```

- **生成ツールの版**: 生成時の `tool/tiles/` は Walking Kingdom 本体リポジトリのコミット `44868ad` 時点のもの(`wk-category-tiles` 0.1.0)。現在このリポジトリにある `tool/tiles/` はそれより新しい版です(下の「全国分の生成記録」を参照)
- **生成日時(`meta.generated_at`)**: 2026-08-17T04:57:28.779702+00:00

### 自分で再生成するには

```bash
cd tool/tiles
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
pytest              # 生成ツール自体のテスト
wk-build-tiles --help
```

`osmium` は別途インストールが必要です(macOS: `brew install osmium-tool`)。
詳細は [tool/tiles/README.md](./tool/tiles/README.md) を参照してください。

## 配信パッケージ(GitHub Releases)

z10 タイル(約30km四方)単位に分割したパッケージを GitHub Releases で配信しています。

- `manifest.json`(リポジトリ直下、および最新の Release に添付): 配信中のパッケージの一覧。
  各パッケージの URL・SHA-256・大きさ・世代を持ちます
- 各パッケージ `tiles_z10_<x>_<y>.sqlite.gz`: 上記スキーマの SQLite を gzip したもの
  (`meta` に `z10_x`・`z10_y` の列が加わります)
- 配布済みの Release は削除しません(manifest が古い Release のファイルを指し続けることがあるため)

### 配信の記録

| Release | manifestGeneration | 内容 | 元データ |
|---|---|---|---|
| `tiles-v20260906` | 1 | 1パッケージ(`tiles_z10_909_403`、渋谷エリアの35タイル。`tiles/category_tiles.sqlite` と同じ内容) | 上の「生成記録」と同じ |
| `tiles-v20261220` | 2 | 日本全国の708パッケージ(z14 タイル 107,873 枚、合計 67,338,255 bytes、最大 337,518 bytes)。世代1の `tiles_z10_909_403` も全域分に置き換え | 下の「全国分の生成記録」 |

### 全国分の生成記録(`tiles-v20261220`、manifestGeneration 2)

- **元データ**: Geofabrik `japan-latest.osm.pbf`
  - URL: https://download.geofabrik.de/asia/japan-latest.osm.pbf
  - 取得日時: 2026-12-20T12:42:40Z(データの時点: 2026-12-19T21:20:56Z)
  - サイズ: 2,595,801,838 bytes
  - SHA-256: `68cff6d8224d3b98692e4e075ae8d61f89208f490170dc6a624aac797f210de5`
  - ライセンス: ODbL 1.0
- **生成ツールの版**: Walking Kingdom 本体リポジトリのコミット `f031aa3` で生成しました
  (`manifest.json` の `provenance.toolCommit`)。このリポジトリの `tool/tiles/` は
  その後のコミット `6f2edf0` 時点のスナップショットです。両者の差は入力の検査・ログ・文書・
  テストだけで、同じ入力から同じ出力(バイト単位で同一)が得られることを確かめています
- **パイプライン**(`wk-build-japan` が順に実行します。詳細は [tool/tiles/README.md](./tool/tiles/README.md)):

```text
japan-latest.osm.pbf
  ↓ osmium tags-filter(上の「生成記録」と同じタグ) → filtered.osm.pbf
  ↓ osmium renumber → renumbered.osm.pbf
  ↓ osmium extract --strategy smart(z10 区画 4×4 のブロックごと、余白1区画つき)
  ↓ osmium export → GeoJSON(ブロックごと)
  ↓ ラスタライズ → tiles_z10_<x>_<y>.sqlite.gz(z10 区画ごと)
  ↓ manifest.json(各パッケージの label は admin_level=4 の境界から求めた都道府県名)
```

```bash
wk-build-japan --pbf japan-latest.osm.pbf --work-dir work --generation 2 \
  --base-url https://github.com/andgenie/walking-kingdom-tiles/releases/download/tiles-v20261220/ \
  --generated-at 2026-12-20T12:42:40+00:00 \
  --source "https://download.geofabrik.de/asia/japan-latest.osm.pbf (downloaded 2026-12-20T12:42:40Z, data 2026-12-19T21:20:56Z)" \
  --pbf-sha256 68cff6d8224d3b98692e4e075ae8d61f89208f490170dc6a624aac797f210de5 \
  --previous-manifest test/fixtures/tile_packages/manifest.json \
  --tool-commit f031aa3 --jobs 1 --extract-batch-size 25
```

- **範囲**: 既定の bbox `122,20,154,46`。データのある z10 区画だけがパッケージになります(708 区画)
- **補足**: `manifest.json` の `provenance.pipeline` の文字列には `osmium renumber` が
  書かれていませんが、実際の手順は上のとおりです。元データの切り出し範囲の都合で、
  日本の周辺のごく小さな島を含む区画があり、うち6区画には `label`(都道府県名)がありません

## ライセンス

- `tiles/` 配下の派生データベース: **ODbL v1.0**(元データの OpenStreetMap と同じ)
- `tool/tiles/` の生成ツール(ソースコード): **ODbL v1.0**(本リポジトリ全体を単一ライセンスで扱います)
