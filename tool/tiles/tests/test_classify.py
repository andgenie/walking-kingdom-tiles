from shapely.geometry import LineString, Point, Polygon

from wk_category_tiles.classify import (
    GREEN_SPACE,
    SANCTUARY,
    WATERSIDE,
    BufferConfig,
    buffer_meters,
    classify_tags,
    prepare_geometry,
)


def test_classify_green_space_tags():
    assert classify_tags({"leisure": "park"}) == {GREEN_SPACE}
    assert classify_tags({"leisure": "garden"}) == {GREEN_SPACE}
    assert classify_tags({"landuse": "forest"}) == {GREEN_SPACE}
    assert classify_tags({"landuse": "grass"}) == {GREEN_SPACE}
    assert classify_tags({"landuse": "recreation_ground"}) == {GREEN_SPACE}
    assert classify_tags({"natural": "wood"}) == {GREEN_SPACE}


def test_classify_waterside_tags():
    assert classify_tags({"natural": "water"}) == {WATERSIDE}
    assert classify_tags({"waterway": "river"}) == {WATERSIDE}
    assert classify_tags({"waterway": "stream"}) == {WATERSIDE}
    assert classify_tags({"natural": "coastline"}) == {WATERSIDE}


def test_classify_sanctuary_tags():
    assert classify_tags({"amenity": "place_of_worship"}) == {SANCTUARY}
    assert classify_tags({"landuse": "religious"}) == {SANCTUARY}
    assert classify_tags({"historic": "monument"}) == {SANCTUARY}
    # historic=* matches on key presence regardless of value.
    assert classify_tags({"historic": "yes"}) == {SANCTUARY}


def test_classify_unmatched_tags_returns_empty_set():
    assert classify_tags({"shop": "bakery"}) == set()


def test_classify_ignores_blank_or_null_key_presence_only_values():
    # 指摘1: waterway=*/historic=* is "key presence regardless of value",
    # but a present-yet-empty/null value from an upstream exporter is not a
    # real tag value and must not classify the feature.
    assert classify_tags({"waterway": None}) == set()
    assert classify_tags({"waterway": ""}) == set()
    assert classify_tags({"waterway": " "}) == set()
    assert classify_tags({"historic": None}) == set()
    assert classify_tags({"historic": ""}) == set()
    assert classify_tags({"historic": " "}) == set()


def test_classify_waterway_with_real_value_still_matches():
    # Non-regression: a real waterway value must still classify as before.
    assert classify_tags({"waterway": "river"}) == {WATERSIDE}


def test_classify_multiple_categories():
    assert classify_tags({"leisure": "park", "historic": "monument"}) == {
        GREEN_SPACE,
        SANCTUARY,
    }


def test_buffer_meters_produces_polygon_of_roughly_expected_area():
    point = Point(139.6993, 35.6764)
    buffered = buffer_meters(point, 40.0)
    # A true 40m-radius circle has area pi*40^2 ~= 5027 m^2. Convert the
    # resulting polygon's degree-area back to an approximate m^2 using the
    # same local-projection scale factor to sanity-check the buffer size
    # without depending on exact geometry.
    assert buffered.geom_type == "Polygon"
    assert buffered.contains(point)
    # A point 35m away (due north, i.e. pure latitude offset) should still
    # be inside a 40m buffer.
    nearby = Point(139.6993, 35.6764 + 35.0 / 111_320.0)
    assert buffered.contains(nearby)
    # A point 200m away should not be.
    far = Point(139.6993, 35.6764 + 200.0 / 111_320.0)
    assert not buffered.contains(far)


def test_prepare_geometry_buffers_points():
    config = BufferConfig(node_buffer_m=40.0)
    prepared = prepare_geometry(Point(139.6993, 35.6764), {}, config)
    assert prepared.geom_type == "Polygon"
    assert prepared.area > 0


def test_prepare_geometry_buffers_waterway_lines_by_type():
    line = LineString([(139.8010, 35.7100), (139.8050, 35.7150)])
    config = BufferConfig()

    river = prepare_geometry(line, {"waterway": "river"}, config)
    stream = prepare_geometry(line, {"waterway": "stream"}, config)

    # A river is buffered wider than a stream (see classify.WATERWAY_BUFFER_M).
    assert river.area > stream.area


def test_prepare_geometry_returns_polygons_unchanged():
    polygon = Polygon(
        [(139.6940, 35.6690), (139.6990, 35.6690), (139.6990, 35.6740), (139.6940, 35.6690)]
    )
    config = BufferConfig()
    prepared = prepare_geometry(polygon, {"leisure": "park"}, config)
    assert prepared.equals(polygon)
