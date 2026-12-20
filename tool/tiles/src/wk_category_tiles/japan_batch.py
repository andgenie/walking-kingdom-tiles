"""全国バッチ(``wk-build-japan``): 日本全体の PBF から配信用の manifest までを、再開できる形で作る(M42 計画1)。

流れ(``work_dir`` の中):

1. 既存の ``run.json`` があれば条件を照合する(違えば ``ValueError``。この時点では書かない)
2. PBF の sha256 を実際に計算して照合し、通ったら ``run.json`` に条件を記録
3. ``filtered.osm.pbf``(カテゴリのタグだけ)を作り、``osmium renumber`` で ID を詰めた
   ``renumbered.osm.pbf`` を作る(ID が散らばった入力への ``extract`` はメモリを数十GB使うため)。
   元の PBF から ``prefectures.geojson`` も作る
4. z10 区画のブロック(既定 4×4)を束(既定 100 ブロック)にして ``renumbered.osm.pbf`` から
   ``osmium extract``、ブロックごとに ``export`` → タイル生成 → ``.done``
5. 全ブロック成功なら ``labels.json`` と ``release/``(集約)を作る

中間ファイルは「``.partial`` の名前で作ってから rename」し、書きかけを完成品と
取り違えない。ブロックは ``.done`` と ``out/manifest.json`` の両方があれば一切触らない
(片方だけなら作り直す)。``osmium`` は必ず
``runner`` を通す(テストでは差し替える)。
"""

from __future__ import annotations

import hashlib
import json
import re
import resource
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from concurrent.futures import ProcessPoolExecutor, as_completed
from concurrent.futures.process import BrokenProcessPool
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .assemble import PLACEHOLDER_HOST, assemble_release, check_base_url, check_previous_manifest
from .cli import DEFAULT_ATTRIBUTION, _load_features, emit_shards
from .labels import build_labels
from .labels_cli import collect_shards, read_features
from .mercator import DEFAULT_GRID_SIZE, DEFAULT_ZOOM, lat_lon_to_tile, tile_bounds
from .rasterize import build_tiles
from .sharding import SHARD_ZOOM, ShardRange

Runner = Callable[[list[str]], None]

#: ``osmium tags-filter`` に渡すタグの式。README「3. カテゴリタグのみ抽出」と同じ
#: (テスト ``test_tags_filter_expression_matches_readme`` で突き合わせる)。
TAGS_FILTER_EXPRESSIONS: tuple[str, ...] = (
    "a/leisure=park,garden",
    "a/landuse=forest,grass,recreation_ground,religious",
    "a/natural=wood,water",
    "nwr/waterway",
    "nwr/natural=coastline",
    "nwr/amenity=place_of_worship",
    "nwr/historic",
)

#: 1回の ``osmium extract`` に入れるブロック数の既定と許す範囲(ディスクの使用を抑える)。
DEFAULT_EXTRACT_BATCH_SIZE = 100
MAX_EXTRACT_BATCH_SIZE = 500

#: ``run.json`` が無いのに在ると新しい作業フォルダを要求する成果物。
_ARTIFACT_NAMES = (
    "filtered.osm.pbf", "renumbered.osm.pbf", "prefectures.geojson", "blocks", "labels.json", "release",
)

#: ブロックのタイル生成に渡す仮の base URL(最終の URL は集約が決める)。
PLACEHOLDER_BASE_URL = f"https://{PLACEHOLDER_HOST}/"

_MAX_INDEX = (1 << SHARD_ZOOM) - 1
_CHUNK = 1 << 20
_SHA256_RE = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True)
class Block:
    """z10 区画の範囲 ``shard_range``(``bx``・``by`` はブロックの格子上の番号)。"""

    bx: int
    by: int
    shard_range: ShardRange

    @property
    def name(self) -> str:
        return f"block_{self.bx}_{self.by}"


@dataclass(frozen=True)
class BatchConfig:
    pbf: Path
    work_dir: Path
    generation: int
    base_url: str
    generated_at: str
    source: str
    pbf_sha256: str
    previous_manifest: Path | None = None
    block_size: int = 4
    jobs: int = 1
    extract_batch_size: int = DEFAULT_EXTRACT_BATCH_SIZE
    bbox: tuple[float, float, float, float] = (122.0, 20.0, 154.0, 46.0)
    tool_commit: str | None = None
    version: str = "1"


@dataclass(frozen=True)
class BatchResult:
    ok: bool
    failed_blocks: list[str]
    shard_count: int
    new_file_count: int
    new_bytes: int
    largest_file: tuple[str, int] | None
    kept_count: int
    empty_block_count: int
    manifest: dict | None


def subprocess_runner(argv: list[str]) -> None:
    subprocess.run(argv, check=True)


# --- 計画 -------------------------------------------------------------------


def plan_blocks(bbox: tuple[float, float, float, float], block_size: int) -> list[Block]:
    """bbox を覆う z10 区画を ``block_size`` 四方のブロックに分ける(``(by, bx)`` 順)。

    ブロックは z10 格子の ``block_size`` の倍数にそろえ(名前が bbox によらず安定する)、
    bbox を覆う区画の範囲で切る。
    """
    west, south, east, north = bbox
    if block_size < 1:
        raise ValueError(f"block_size must be >= 1, got {block_size}")
    if not west < east or not south < north:
        raise ValueError(f"bbox must satisfy west < east and south < north, got {bbox}")
    x0, y0 = lat_lon_to_tile(north, west, SHARD_ZOOM)
    x1, y1 = lat_lon_to_tile(south, east, SHARD_ZOOM)
    blocks = []
    for by in range(y0 // block_size, y1 // block_size + 1):
        for bx in range(x0 // block_size, x1 // block_size + 1):
            shard_range = (
                max(bx * block_size, x0),
                max(by * block_size, y0),
                min(bx * block_size + block_size - 1, x1),
                min(by * block_size + block_size - 1, y1),
            )
            blocks.append(Block(bx=bx, by=by, shard_range=shard_range))
    return blocks


def extract_bbox(block: Block, margin_shards: int = 1) -> tuple[float, float, float, float]:
    """ブロックを ``margin_shards`` 区画ぶん広げた切り出し範囲 (west, south, east, north)。

    境界をまたぐ地物が欠けないようにする。0..1023 で切る。
    """
    x0, y0, x1, y1 = block.shard_range
    west = tile_bounds(SHARD_ZOOM, max(x0 - margin_shards, 0), 0)[0]
    east = tile_bounds(SHARD_ZOOM, min(x1 + margin_shards, _MAX_INDEX), 0)[2]
    north = tile_bounds(SHARD_ZOOM, 0, max(y0 - margin_shards, 0))[3]
    south = tile_bounds(SHARD_ZOOM, 0, min(y1 + margin_shards, _MAX_INDEX))[1]
    return west, south, east, north


def build_extract_config(blocks: Sequence[Block], blocks_dir: Path) -> dict:
    """``osmium extract --config`` の設定(ブロックごとの出力先と範囲)。"""
    return {
        "directory": str(blocks_dir),
        "extracts": [
            {"output": f"{block.name}/extract.osm.pbf", "bbox": list(extract_bbox(block))}
            for block in blocks
        ],
    }


# --- run.json ---------------------------------------------------------------


def check_run_record(path: Path, record: dict, *, write: bool = True) -> None:
    """``run.json`` が無ければ ``record`` を書き、あれば内容が同じか照合する。

    違えば何も変えずに ``ValueError``(古い出力の混入を防ぐ。やり直すなら新しい
    work-dir を使う)。
    """
    if path.exists():
        existing = json.loads(path.read_text(encoding="utf-8"))
        if existing != record:
            keys = sorted(k for k in set(existing) | set(record) if existing.get(k) != record.get(k))
            raise ValueError(
                f"{path} was made with different settings ({', '.join(keys)}); "
                "start over with a new work-dir instead of mixing outputs"
            )
        return
    if write:
        _write_text_atomic(path, json.dumps(record, ensure_ascii=False, indent=2, sort_keys=True) + "\n")


def _write_text_atomic(path: Path, text: str) -> None:
    partial = path.with_name(path.name + ".partial")
    partial.write_text(text, encoding="utf-8")
    partial.replace(path)


# --- 検査 -------------------------------------------------------------------


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(_CHUNK):
            h.update(chunk)
    return h.hexdigest()


def _validate_arguments(config: BatchConfig) -> dict | None:
    """作業を始める前に引数を検査する。前回の manifest を読んで返す(無ければ None)。"""
    if config.generation < 1:
        raise ValueError(f"generation must be >= 1, got {config.generation}")
    check_base_url(config.base_url)
    if config.jobs < 1:
        raise ValueError(f"jobs must be >= 1, got {config.jobs}")
    if not 1 <= config.extract_batch_size <= MAX_EXTRACT_BATCH_SIZE:
        raise ValueError(
            f"extract_batch_size must be 1..{MAX_EXTRACT_BATCH_SIZE}, got {config.extract_batch_size}"
        )
    _check_generated_at(config.generated_at)
    if not _SHA256_RE.fullmatch(config.pbf_sha256):
        raise ValueError("pbf_sha256 must be 64 lowercase hex digits")
    plan_blocks(config.bbox, config.block_size)  # block_size と bbox の検査
    if config.previous_manifest is None:
        return None
    previous = json.loads(config.previous_manifest.read_text(encoding="utf-8"))
    check_previous_manifest(previous, generation=config.generation)
    return previous


def _check_generated_at(value: str) -> None:
    """空でなく、タイムゾーン付きの ISO8601 として読めること。"""
    try:
        parsed = datetime.fromisoformat(value) if value.strip() else None
    except ValueError:
        parsed = None
    if parsed is None or parsed.tzinfo is None:
        raise ValueError(
            f"generated_at must be an ISO8601 timestamp with a timezone (e.g. 2026-12-20T00:00:00+00:00), "
            f"got {value!r}"
        )


def _check_no_orphan_artifacts(work_dir: Path) -> None:
    """``run.json`` が無いのに前回の成果物がある作業フォルダは、条件を確かめられないので使わない。"""
    if (work_dir / "run.json").exists():
        return
    found = [name for name in _ARTIFACT_NAMES if (work_dir / name).exists()]
    if found:
        raise ValueError(
            f"{work_dir} has {', '.join(found)} but no run.json, so its settings cannot be checked; "
            "use a new work-dir"
        )


def _run_record(config: BatchConfig) -> dict:
    """``run.json`` に書く条件。``jobs`` は含めない(並行数を変えて再開してよい)。"""
    previous_sha = file_sha256(config.previous_manifest) if config.previous_manifest else None
    return {
        "base_url": config.base_url,
        "bbox": list(config.bbox),
        "block_size": config.block_size,
        "generated_at": config.generated_at,
        "generation": config.generation,
        "pbf_sha256": config.pbf_sha256,
        "previous_manifest_sha256": previous_sha,
        "source": config.source,
        "tool_commit": config.tool_commit,
        "version": config.version,
    }


# --- 中間ファイル -----------------------------------------------------------


def _log(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def _make_filtered(config: BatchConfig, runner: Runner) -> None:
    final = config.work_dir / "filtered.osm.pbf"
    if final.exists():
        return
    partial = config.work_dir / "filtered.partial.osm.pbf"
    runner(["osmium", "tags-filter", str(config.pbf), *TAGS_FILTER_EXPRESSIONS,
            "-o", str(partial), "--overwrite"])
    partial.replace(final)


def _make_renumbered(config: BatchConfig, runner: Runner) -> None:
    """ノード ID を詰め直す(散らばった ID のまま ``extract`` するとメモリを使いすぎる)。"""
    final = config.work_dir / "renumbered.osm.pbf"
    if final.exists():
        return
    partial = config.work_dir / "renumbered.partial.osm.pbf"
    runner(["osmium", "renumber", str(config.work_dir / "filtered.osm.pbf"),
            "-o", str(partial), "--overwrite"])
    partial.replace(final)


def _make_prefectures(config: BatchConfig, runner: Runner) -> None:
    final = config.work_dir / "prefectures.geojson"
    if final.exists():
        return
    pbf = config.work_dir / "prefectures.partial.osm.pbf"
    partial = config.work_dir / "prefectures.partial.geojson"
    runner(["osmium", "tags-filter", str(config.pbf), "r/admin_level=4", "-o", str(pbf), "--overwrite"])
    runner(["osmium", "export", str(pbf), "-o", str(partial), "--overwrite"])
    partial.replace(final)
    pbf.unlink(missing_ok=True)


# --- ブロック ---------------------------------------------------------------


@dataclass(frozen=True)
class _BlockTask:
    """ブロック1つの処理に要るもの(別プロセスへ渡せるよう素朴な値だけ)。"""

    name: str
    block_dir: Path
    shard_range: ShardRange
    generation: int
    generated_at: str
    source: str
    pbf_sha256: str
    tool_commit: str | None
    version: str


def _remove_extract_files(block_dir: Path) -> None:
    (block_dir / "extract.osm.pbf").unlink(missing_ok=True)
    (block_dir / "extract.geojson").unlink(missing_ok=True)


def _max_rss_mb() -> int:
    """このプロセスの最大 RSS(MB)。macOS の ``ru_maxrss`` はバイト、Linux は KB。"""
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return int(peak / (1 << 20) if sys.platform == "darwin" else peak / (1 << 10))


@dataclass(frozen=True)
class _BlockOutcome:
    """ブロック1つの結果。例外オブジェクトは持たず、名前とメッセージだけ(別プロセスから返せる)。"""

    name: str
    count: int | None
    error: str | None
    seconds: float | None  # None は不明(結果が返らなかったブロック)
    max_rss_mb: int | None

    def log_line(self) -> str:
        result = f"{self.count} shard(s)" if self.error is None else f"FAILED ({self.error})"
        if self.seconds is None or self.max_rss_mb is None:
            return f"{self.name}: {result}, unknown, max RSS unknown"
        return f"{self.name}: {result}, {self.seconds:.1f}s, max RSS {self.max_rss_mb} MB"


def _build_block(task: _BlockTask, runner: Runner) -> int:
    """export → タイル生成 → 後始末。区画の数を返す。失敗したら ``out/`` を消して再送出する。"""
    extract_pbf = task.block_dir / "extract.osm.pbf"
    extract_geojson = task.block_dir / "extract.geojson"
    try:
        if not extract_pbf.is_file():
            raise FileNotFoundError(f"extract was not produced: {extract_pbf}")
        runner(["osmium", "export", str(extract_pbf), "-o", str(extract_geojson), "--overwrite"])
        tiles = build_tiles(
            _load_features([extract_geojson]),
            zoom=DEFAULT_ZOOM, grid_size=DEFAULT_GRID_SIZE, shard_range=task.shard_range,
        )
        manifest = emit_shards(
            tiles, task.block_dir / "out", generation=task.generation, base_url=PLACEHOLDER_BASE_URL,
            version=task.version, source=task.source, attribution=DEFAULT_ATTRIBUTION,
            zoom=DEFAULT_ZOOM, grid_size=DEFAULT_GRID_SIZE, generated_at=task.generated_at,
            source_sha256=task.pbf_sha256, tool_commit=task.tool_commit,
        )
        _remove_extract_files(task.block_dir)
    except BaseException:
        shutil.rmtree(task.block_dir / "out", ignore_errors=True)
        _remove_extract_files(task.block_dir)
        raise
    return len(manifest["packages"])


def _process_block(task: _BlockTask, runner: Runner) -> _BlockOutcome:
    """ブロックを作り、成功が確定してから ``.done`` を書く。通常の失敗は結果に入れて返す。"""
    started = time.monotonic()
    try:
        count = _build_block(task, runner)
        _write_text_atomic(task.block_dir / ".done", str(count))
        error = None
    except Exception as exc:  # KeyboardInterrupt などはそのまま抜ける
        count, error = None, f"{type(exc).__name__}: {exc}"
    return _BlockOutcome(task.name, count, error, time.monotonic() - started, _max_rss_mb())


def _process_block_in_worker(task: _BlockTask) -> _BlockOutcome:
    """別プロセス用。runner は渡せないので実物の osmium を使う。"""
    return _process_block(task, subprocess_runner)


def _block_task(config: BatchConfig, block: Block) -> _BlockTask:
    return _BlockTask(
        name=block.name, block_dir=config.work_dir / "blocks" / block.name,
        shard_range=block.shard_range, generation=config.generation,
        generated_at=config.generated_at, source=config.source, pbf_sha256=config.pbf_sha256,
        tool_commit=config.tool_commit, version=config.version,
    )


def _is_done(config: BatchConfig, block: Block) -> bool:
    """``.done`` と ``out/manifest.json`` の両方があって初めて完了(片方だけなら作り直す)。"""
    block_dir = config.work_dir / "blocks" / block.name
    return (block_dir / ".done").is_file() and (block_dir / "out" / "manifest.json").is_file()


def _extract_batch(config: BatchConfig, batch: Sequence[Block], runner: Runner) -> None:
    """前回の残り(``.done`` や ``out/`` を含む)を消し、出力先を作ってから ``osmium extract`` を1回実行する。"""
    blocks_dir = config.work_dir / "blocks"
    for block in batch:
        block_dir = blocks_dir / block.name
        shutil.rmtree(block_dir, ignore_errors=True)
        block_dir.mkdir(parents=True)
    config_path = config.work_dir / "extract-config.json"
    _write_text_atomic(config_path, json.dumps(build_extract_config(batch, blocks_dir), indent=2) + "\n")
    _log(f"extract: start ({len(batch)} block(s))")
    started = time.monotonic()
    succeeded = False
    try:
        runner(["osmium", "extract", "--config", str(config_path), "--strategy", "smart",
                str(config.work_dir / "renumbered.osm.pbf"), "--overwrite"])
        succeeded = True
    finally:
        verb = "done in" if succeeded else "failed after"
        _log(f"extract: {verb} {time.monotonic() - started:.1f}s")


def _run_serial(tasks: Sequence[_BlockTask], runner: Runner) -> dict[str, _BlockOutcome]:
    outcomes = {}
    for task in tasks:
        outcome = _process_block(task, runner)
        _log(outcome.log_line())
        outcomes[task.name] = outcome
    return outcomes


def _run_parallel(tasks: Sequence[_BlockTask], jobs: int) -> dict[str, _BlockOutcome]:
    """束ごとのプールで並行に処理する。途中で例外(Ctrl-C を含む)なら、待機中の仕事を取り消して抜ける。"""
    pool = ProcessPoolExecutor(max_workers=jobs)
    outcomes: dict[str, _BlockOutcome] = {}
    try:
        futures = {}
        try:
            for task in tasks:
                futures[pool.submit(_process_block_in_worker, task)] = task
        except BrokenProcessPool:
            pass  # 出せなかったぶんは下で失敗として記録する
        for future in as_completed(futures):
            task = futures[future]
            try:
                outcome = future.result()
            except BrokenProcessPool:
                continue  # 下で、まだ完了していないものとして記録する
            _log(outcome.log_line())
            outcomes[task.name] = outcome
    except BaseException:
        pool.shutdown(wait=True, cancel_futures=True)
        raise
    pool.shutdown(wait=True)
    return outcomes


def _record_broken_pool(tasks: Sequence[_BlockTask], outcomes: dict[str, _BlockOutcome]) -> None:
    """プールが壊れて結果が返らなかったブロックのうち、``.done`` の無いものを失敗として記録する。"""
    for task in tasks:
        if task.name in outcomes:
            continue
        done = task.block_dir / ".done"
        if done.is_file() and (task.block_dir / "out" / "manifest.json").is_file():
            outcome = _BlockOutcome(task.name, _read_done(done), None, None, None)
        else:
            error = "BrokenProcessPool: a worker process died"
            outcome = _BlockOutcome(task.name, None, error, None, None)
        _log(outcome.log_line())
        outcomes[task.name] = outcome


def _process_batch(config: BatchConfig, batch: Sequence[Block], runner: Runner) -> list[str]:
    """1束を切り出して処理する。失敗したブロック名を返す。"""
    try:
        _extract_batch(config, batch, runner)
    except Exception as exc:  # 切り出しが失敗したらこの束は全部やり直し
        _log(f"extract failed: {exc}")
        for block in batch:
            shutil.rmtree(config.work_dir / "blocks" / block.name, ignore_errors=True)
        return [block.name for block in batch]
    tasks = [_block_task(config, block) for block in batch]
    if config.jobs > 1:
        outcomes = _run_parallel(tasks, config.jobs)
        _record_broken_pool(tasks, outcomes)
    else:
        outcomes = _run_serial(tasks, runner)
    return [task.name for task in tasks if outcomes[task.name].error is not None]


def _chunks(items: Sequence[Block], size: int):
    for start in range(0, len(items), size):
        yield items[start:start + size]


# --- 集約 -------------------------------------------------------------------


def _write_labels(config: BatchConfig, block_dirs: list[Path]) -> dict[str, str]:
    prefectures = read_features(config.work_dir / "prefectures.geojson")
    labels = build_labels(prefectures, collect_shards(block_dirs))
    _write_text_atomic(
        config.work_dir / "labels.json",
        json.dumps(labels, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
    )
    return labels


def _summarize(
    config: BatchConfig, manifest: dict, release_dir: Path, empty_block_count: int
) -> BatchResult:
    files = sorted(release_dir.glob("*.sqlite.gz"))
    sizes = [(path.name, path.stat().st_size) for path in files]
    largest = max(sizes, key=lambda item: (item[1], item[0])) if sizes else None
    return BatchResult(
        ok=True, failed_blocks=[], shard_count=len(manifest["packages"]),
        new_file_count=len(sizes), new_bytes=sum(size for _, size in sizes),
        largest_file=largest, kept_count=len(manifest["packages"]) - len(sizes),
        empty_block_count=empty_block_count, manifest=manifest,
    )


def _read_done(path: Path) -> int:
    text = path.read_text(encoding="utf-8").strip()
    if not re.fullmatch(r"[0-9]+", text):
        raise ValueError(f"{path} must contain a shard count, got {text!r}")
    return int(text)


def run(config: BatchConfig, runner: Runner = subprocess_runner) -> BatchResult:
    """全国バッチを実行する(再開可能)。失敗したブロックがあれば ``ok=False`` で集約しない。"""
    previous = _validate_arguments(config)
    record = _run_record(config)
    run_json = config.work_dir / "run.json"
    check_run_record(run_json, record, write=False)  # 重い計算の前に、違う条件の再開を弾く
    _check_no_orphan_artifacts(config.work_dir)
    actual_sha = file_sha256(config.pbf)
    if actual_sha != config.pbf_sha256:
        raise ValueError(f"pbf sha256 mismatch: expected {config.pbf_sha256}, got {actual_sha}")
    config.work_dir.mkdir(parents=True, exist_ok=True)
    check_run_record(run_json, record)

    _make_filtered(config, runner)
    _make_renumbered(config, runner)
    _make_prefectures(config, runner)

    blocks = plan_blocks(config.bbox, config.block_size)
    pending = [block for block in blocks if not _is_done(config, block)]
    _log(f"{len(blocks)} block(s), {len(pending)} to do")
    failed: list[str] = []
    for batch in _chunks(pending, config.extract_batch_size):
        failed.extend(_process_batch(config, batch, runner))
    if failed:
        return BatchResult(
            ok=False, failed_blocks=failed, shard_count=0, new_file_count=0, new_bytes=0,
            largest_file=None, kept_count=0, empty_block_count=0, manifest=None,
        )

    block_dirs = [config.work_dir / "blocks" / block.name / "out" for block in blocks]
    counts = [_read_done(config.work_dir / "blocks" / block.name / ".done") for block in blocks]
    labels = _write_labels(config, block_dirs)
    release_dir = config.work_dir / "release"
    shutil.rmtree(release_dir, ignore_errors=True)  # 前回の集約の残り
    manifest = assemble_release(
        block_dirs, release_dir, generation=config.generation, base_url=config.base_url,
        previous=previous, labels=labels,
    )
    return _summarize(config, manifest, release_dir, sum(1 for count in counts if count == 0))


def format_summary(result: BatchResult) -> str:
    """終わりの要約(標準出力に出す)。"""
    largest = f"{result.largest_file[0]} ({result.largest_file[1]} bytes)" if result.largest_file else "-"
    return "\n".join([
        f"shards: {result.shard_count}",
        f"new files: {result.new_file_count} ({result.new_bytes} bytes)",
        f"largest file: {largest}",
        f"kept shards: {result.kept_count}",
        f"empty blocks: {result.empty_block_count}",
    ])
