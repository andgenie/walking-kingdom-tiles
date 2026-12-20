"""z14タイル集合をz10シャードへグループ化する純関数のテスト(M38b-2、spec §2)。"""

import pytest

from wk_category_tiles.sharding import (
    SHARD_ZOOM,
    shard_file_stem,
    shard_key_for_tile,
    shard_tiles,
)

FLAGS = bytes(128 * 128)


def test_shard_zoom_is_10():
    assert SHARD_ZOOM == 10


def test_shard_key_for_z14_tile_is_x_shr_4_y_shr_4():
    # 東京駅 z14 (14552, 6451) -> z10 (909, 403)(Dart側 tile_package_id_test と同じ値)
    assert shard_key_for_tile(14, 14552, 6451) == (909, 403)


def test_shard_key_uses_zoom_dependent_shift():
    # z12なら shift=2
    assert shard_key_for_tile(12, 3636, 1612) == (909, 403)
    # z10ならそのまま
    assert shard_key_for_tile(10, 909, 403) == (909, 403)


def test_shard_key_rejects_zoom_below_10():
    with pytest.raises(ValueError):
        shard_key_for_tile(9, 1, 1)


def test_shard_tiles_groups_by_shard_and_keeps_tile_keys():
    tiles = {
        (14, 909 * 16 + 5, 403 * 16 + 3): FLAGS,   # shard (909, 403)
        (14, 909 * 16 + 15, 403 * 16 + 15): FLAGS, # shard (909, 403)
        (14, 910 * 16, 403 * 16 + 15): FLAGS,      # shard (910, 403) 境界の隣
        (14, 909 * 16, 404 * 16): FLAGS,           # shard (909, 404)
    }
    sharded = shard_tiles(tiles)
    assert set(sharded) == {(909, 403), (910, 403), (909, 404)}
    assert set(sharded[(909, 403)]) == {
        (14, 909 * 16 + 5, 403 * 16 + 3),
        (14, 909 * 16 + 15, 403 * 16 + 15),
    }
    assert sharded[(910, 403)] == {(14, 910 * 16, 403 * 16 + 15): FLAGS}


def test_shard_tiles_is_order_independent():
    a = {(14, 100, 200): b"a", (14, 101, 200): b"b"}
    b = dict(reversed(list(a.items())))
    assert shard_tiles(a) == shard_tiles(b)


def test_shard_tiles_empty_input():
    assert shard_tiles({}) == {}


def test_shard_file_stem():
    assert shard_file_stem((909, 403)) == "tiles_z10_909_403"
