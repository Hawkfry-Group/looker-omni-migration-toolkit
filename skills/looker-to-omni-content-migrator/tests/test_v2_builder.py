"""Tests for Omni v2 query builders, filter translation, Layer visConfig, and dashboard deployment."""

from __future__ import annotations

from typing import Any

import pytest

from lib.looker_capture import apply_parity_window, is_calendar_date_filter
from lib.omni_v2_builder import (
    REQUIRED_QUERY_KEYS,
    build_safe_divide_calc,
    build_topic_query,
    deploy_v2_dashboard,
    filter_past_days,
    layer_line_vis,
    layer_stacked_cartesian_vis,
    scale_looker_layout,
    translate_looker_filter,
    validate_v2_envelope,
)
from lib.workbook_model import WorkbookFieldSpec


def test_translate_looker_filters_all_types_and_rejects_ambiguous():
    d_past = translate_looker_filter("30 days ago for 7 days", "date")
    assert d_past["kind"] == "TIME_FOR_INTERVAL_DURATION"
    assert d_past["left_side"] == "30 days ago"
    assert d_past["right_side"] == "7 days"

    d_rng = translate_looker_filter("2026/01/01 to 2026/01/08", "date")
    assert d_rng == {"type": "date", "kind": "BETWEEN", "left_side": "2026-01-01", "right_side": "2026-01-08"}

    n_rng = translate_looker_filter("[1,30]", "number")
    assert n_rng == {"type": "number", "kind": "BETWEEN", "values": [1, 30]}

    n_lte = translate_looker_filter("<=50", "number")
    assert n_lte == {"type": "number", "kind": "LESS_THAN_OR_EQUAL_TO", "values": [50]}

    s_neg = translate_looker_filter('-"test",-internal', "string")
    assert s_neg == {"type": "string", "kind": "EQUALS", "values": ["test", "internal"], "is_negative": True}

    s_pos = translate_looker_filter("standard", "string")
    assert s_pos == {"type": "string", "kind": "EQUALS", "values": ["standard"], "is_negative": False}

    # Ambiguous or unsupported Looker string filters must raise instead of silently mistranslating
    for bad in ("", "a,-b", "%foo%", "NULL", "-EMPTY", '"a,b",c'):
        with pytest.raises(ValueError):
            translate_looker_filter(bad, "string")


def test_calendar_date_filter_detection_broad_and_safe():
    assert is_calendar_date_filter("orders.created_date") is True
    assert is_calendar_date_filter("shipments.shipped_date") is True
    assert is_calendar_date_filter("users.signup_date") is True
    assert is_calendar_date_filter("orders.created_at_date") is True
    assert is_calendar_date_filter("events.date") is True
    assert is_calendar_date_filter("sessions.days_since_signup_date") is False
    assert is_calendar_date_filter("orders.weeks_since_signup_date") is False

    eff = apply_parity_window(
        {"orders.created_date": "30 days ago for 30 days", "orders.days_since_signup_date": "0"},
        dashboard_defaults={"Region": "US", "Order Date": "7 days ago for 7 days"},
        listen=[
            {"dashboard_filter_name": "Region", "field": "users.region"},
            {"dashboard_filter_name": "Order Date", "field": "orders.created_date"},
        ],
        looker_window="2026/01/01 to 2026/01/08",
        require_pinned_date=True,
    )
    assert eff["orders.created_date"] == "2026/01/01 to 2026/01/08"
    assert eff["orders.days_since_signup_date"] == "0"
    assert eff["users.region"] == "US"

    with pytest.raises(RuntimeError, match="No calendar date filter"):
        apply_parity_window({"users.region": "US"}, looker_window="2026/01/01 to 2026/01/08", require_pinned_date=True)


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

    bad_payload = dict(payload, app={"html": "<p>x</p>"})
    assert any("mutually exclusive" in e for e in validate_v2_envelope(bad_payload))

    bad_q = dict(q, userEditedSQL="SELECT 1", modelId="bad")
    errs = validate_v2_envelope(
        {"queryPresentations": {"data": {"1": {"topicName": "store__orders", "query": bad_q}}, "order": ["1"]}}
    )
    assert any("userEditedSQL" in e for e in errs)
    assert any("modelId" in e for e in errs)


def test_scale_looker_layout_avoids_short_tile_overlap():
    comps = [
        {"dashboard_element_id": "10", "row": 0, "column": 0, "width": 12, "height": 2},
        {"dashboard_element_id": "11", "row": 2, "column": 0, "width": 12, "height": 8},
    ]
    pos = scale_looker_layout(comps, {"10": "1", "11": "2"}, vertical_scale=6)
    assert pos["1"] == {"x": 0, "y": 0, "w": 12, "h": 12}
    assert pos["2"] == {"x": 0, "y": 12, "w": 12, "h": 48}
    assert pos["1"]["y"] + pos["1"]["h"] <= pos["2"]["y"]


def test_deploy_v2_dashboard_supports_workbook_extensions():
    calls: list[tuple[str, str]] = []

    class FakeClient:
        base_url = "https://example.omniapp.co"

        def request(self, method: str, path: str, *, body: Any | None = None, binary: bool = False):
            calls.append((method, path))
            if method == "PATCH" and path.endswith("/draft"):
                return 200, '{"draftIdentifier": "d-1"}'
            raise AssertionError(f"Unexpected request: {method} {path}")

        def json(self, method: str, path: str, *, body: Any | None = None, ok_codes=(200,)):
            calls.append((method, path))
            if method == "POST" and path == "/api/v2/documents":
                return {"identifier": "dash99"}
            if method == "GET" and path.endswith("/draft/d-1"):
                return {"workbookModelId": "wb-dash-99"}
            if method == "GET" and "/yaml?" in path:
                return {"files": {"Commerce/store__orders.topic": "base_view: orders\nviews:\n  orders:\n    dimensions:\n      tier: {}\n"}}
            if method == "POST" and path.endswith("/yaml"):
                assert body["mode"] == "combined"
                assert "tier_num:" in body["yaml"]
                return {"ok": True}
            if method == "PATCH" and path.endswith("/draft/d-1"):
                return {"identifier": "dash99", "draftIdentifier": "d-1"}
            if method == "POST" and path.endswith("/draft/publish"):
                return {"published": True}
            if method == "GET" and path == "/api/v2/documents/dash99":
                return {"identifier": "dash99", "queryPresentations": {"data": {}, "order": []}}
            raise AssertionError(f"Unexpected json: {method} {path}")

    q = build_topic_query(
        table="orders",
        topic="store__orders",
        fields=["orders.tier_num", "orders.order_count"],
        filters={"orders.created": filter_past_days(30)},
    )
    payload = {
        "modelId": "shared-1",
        "folderId": "folder-1",
        "name": "Orders by Tier",
        "queryPresentations": {"data": {"1": {"name": "Tier", "topicName": "store__orders", "query": q}}, "order": ["1"]},
        "containers": [],
        "controls": {"data": {}, "order": []},
        "settings": {},
    }
    ext = [
        WorkbookFieldSpec(
            topic_file="Commerce/store__orders.topic",
            view_name="orders",
            section="dimensions",
            field_name="tier_num",
            yaml_block="      tier_num:\n        sql: CAST(${tier} AS INTEGER)",
        )
    ]
    res = deploy_v2_dashboard(FakeClient(), payload, workbook_extensions=ext)  # type: ignore[arg-type]
    assert res["url"] == "https://example.omniapp.co/dashboards/dash99"
    assert ("POST", "/api/v1/models/wb-dash-99/yaml") in calls
    assert ("POST", "/api/v2/documents/dash99/draft/publish") in calls
