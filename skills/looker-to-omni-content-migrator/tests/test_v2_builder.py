"""Tests for Omni v2 query builders, filter translation, Layer visConfig, and envelope validation."""

from __future__ import annotations

import pytest

from lib.looker_capture import apply_parity_window, is_calendar_date_filter
from lib.omni_v2_builder import (
    REQUIRED_QUERY_KEYS,
    build_safe_divide_calc,
    build_topic_query,
    filter_past_days,
    layer_line_vis,
    layer_stacked_cartesian_vis,
    scale_looker_layout,
    translate_looker_filter,
    validate_v2_envelope,
)


def test_translate_looker_filters_all_types():
    d_past = translate_looker_filter("30 days ago for 30 days", "date")
    assert d_past["kind"] == "TIME_FOR_INTERVAL_DURATION"
    assert d_past["left_side"] == "30 days ago"

    d_rng = translate_looker_filter("2026/01/01 to 2026/01/08", "date")
    assert d_rng == {"type": "date", "kind": "BETWEEN", "left_side": "2026-01-01", "right_side": "2026-01-08"}

    n_rng = translate_looker_filter("[1,30]", "number")
    assert n_rng == {"type": "number", "kind": "BETWEEN", "values": [1, 30]}

    n_lte = translate_looker_filter("<=50", "number")
    assert n_lte == {"type": "number", "kind": "LESS_THAN_OR_EQUAL_TO", "values": [50]}

    s_neg = translate_looker_filter("-test,-internal", "string")
    assert s_neg == {"type": "string", "kind": "EQUALS", "values": ["test", "internal"], "is_negative": True}

    s_pos = translate_looker_filter("standard", "string")
    assert s_pos == {"type": "string", "kind": "EQUALS", "values": ["standard"], "is_negative": False}


def test_calendar_date_filter_detection_never_clobbers_day_offsets():
    assert is_calendar_date_filter("orders.created_date") is True
    assert is_calendar_date_filter("sessions.activity_date") is True
    assert is_calendar_date_filter("sessions.days_since_acquisition_date") is False
    assert is_calendar_date_filter("orders.weeks_since_signup_date") is False

    eff = apply_parity_window(
        {"orders.created_date": "30 days ago for 30 days", "orders.days_since_acquisition_date": "0"},
        dashboard_defaults={"Region": "US", "Order Date": "7 days ago for 7 days"},
        listen=[
            {"dashboard_filter_name": "Region", "field": "users.region"},
            {"dashboard_filter_name": "Order Date", "field": "orders.created_date"},
        ],
        looker_window="2026/01/01 to 2026/01/08",
    )
    assert eff["orders.created_date"] == "2026/01/01 to 2026/01/08"
    assert eff["orders.days_since_acquisition_date"] == "0"
    assert eff["users.region"] == "US"


def test_build_topic_query_and_validate_envelope():
    calc = build_safe_divide_calc("aov", "AOV", "orders.total_revenue", "orders.order_count")
    q = build_topic_query(
        table="orders",
        topic="store__orders",
        fields=["orders.created[date]", "orders.total_revenue", "orders.order_count", "aov"],
        filters={"orders.created": filter_past_days(30)},
        sorts=[{"column_name": "orders.created[date]", "sort_descending": False}],
        calculations=[calc],
    )
    assert all(k in q for k in REQUIRED_QUERY_KEYS)
    assert "modelId" not in q
    assert q["userEditedSQL"] == ""
    assert calc["swallow_errors"] is False

    vis = layer_line_vis("orders.created[date]", ["aov"], x_label="Date", y_label="AOV")
    assert vis["visConfig"]["config"]["behaviors"]["useLayerCompiler"] is True
    assert vis["chartType"] == "line"

    area_vis = layer_stacked_cartesian_vis(
        "users.tier_num",
        "users.user_count",
        "users.region_label",
        mark_type="area",
        stack_mode="stack_percentage",
    )
    assert area_vis["chartType"] == "areaStackedPercentage"
    assert area_vis["visConfig"]["config"]["series"][0]["color"]["_stack"] == "stack_percentage"

    payload = {
        "modelId": "00000000-0000-0000-0000-000000000001",
        "name": "Orders Overview",
        "queryPresentations": {
            "data": {"1": {"name": "AOV", "topicName": "store__orders", "query": q, "visConfig": vis}},
            "order": ["1"],
        },
        "containers": [],
        "controls": {"data": {}, "order": []},
        "settings": {},
    }
    assert validate_v2_envelope(payload) == []

    # Mutual exclusivity check: app + containers rejected
    bad_payload = dict(payload, app={"html": "<p>x</p>"})
    assert any("mutually exclusive" in e for e in validate_v2_envelope(bad_payload))

    # Raw SQL and modelId inside tile query rejected
    bad_q = dict(q, userEditedSQL="SELECT 1", modelId="bad")
    bad_tile_payload = {
        "queryPresentations": {"data": {"1": {"topicName": "store__orders", "query": bad_q}}, "order": ["1"]}
    }
    errs = validate_v2_envelope(bad_tile_payload)
    assert any("userEditedSQL" in e for e in errs)
    assert any("modelId" in e for e in errs)

    with pytest.raises(ValueError):
        build_topic_query(table="orders", topic="store__orders", fields=["orders.id"], filters={"orders.status": "open"})


def test_scale_looker_layout():
    comps = [
        {"dashboard_element_id": "10", "row": 0, "column": 0, "width": 12, "height": 8},
        {"dashboard_element_id": "11", "row": 8, "column": 12, "width": 12, "height": 10},
    ]
    pos = scale_looker_layout(comps, {"10": "1", "11": "2"}, vertical_scale=6)
    assert pos["1"] == {"x": 0, "y": 0, "w": 12, "h": 48}
    assert pos["2"] == {"x": 12, "y": 48, "w": 12, "h": 60}
