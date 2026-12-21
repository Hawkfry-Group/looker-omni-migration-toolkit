"""Tests for Phase B deterministic verifier: strings, pivots, Content Validator, and governance."""

from __future__ import annotations

from typing import Any

from lib.verifier import (
    check_governance_readback,
    compare_cell,
    diff_cell_maps,
    extract_looker_pivoted_map,
    extract_omni_pivoted_map,
    norm_date,
    override_omni_calendar_dates,
    remap_unpivoted_rows,
    run_content_validator,
    slugify_folder_prefix,
    to_number,
    verify_tile_parity,
)


def test_number_date_and_string_comparison():
    assert to_number("1,234.50") == 1234.5
    assert to_number("75.25%") == 0.7525
    assert to_number("") is None
    assert norm_date("Dec 10, 2026") == "2026-12-10"
    assert norm_date("2026-12-10T00:00:00Z") == "2026-12-10"

    # Distinct non-numeric strings must NEVER compare equal
    assert compare_cell("foo", "bar")[0] == "MISMATCH"
    assert compare_cell("$10", "$99")[0] == "MISMATCH"
    assert compare_cell("active", "active")[0] == "EXACT"
    assert compare_cell(None, "")[0] == "EXACT"
    assert compare_cell("active", None)[0] == "MISMATCH"


def test_remap_unpivoted_label_rows_by_field_position():
    rows = [{"Created Date": "Dec 10, 2026", "Order Count": 42, "Revenue": 199.5}]
    remapped = remap_unpivoted_rows(rows, ["orders.created[date]", "orders.order_count", "orders.revenue"])
    assert remapped == [{"orders.created[date]": "Dec 10, 2026", "orders.order_count": 42, "orders.revenue": 199.5}]


def test_omni_two_row_pivoted_json_preserves_literal_unknown_and_matches_looker():
    looker_rows = [
        {
            "orders.created_date": "2026-12-10",
            "orders.revenue": {"orders.channel": {"web": 1250.5, "Unknown": 40.0, "null": 10.0}},
        },
    ]
    omni_rows = [
        {"Channel": "Activity Date", "web": "Revenue", "Unknown": "Revenue", "∅": "Revenue"},
        {"Channel": "Dec 10, 2026", "web": 1250.5, "Unknown": 40.0, "∅": 10.0},
    ]
    lmap = extract_looker_pivoted_map(looker_rows, "orders.created_date", "orders.channel", "orders.revenue", is_date_dim=True)
    omap = extract_omni_pivoted_map(
        omni_rows,
        "orders.created[date]",
        "orders.channel",
        "orders.revenue",
        val_labels=["Revenue"],
        is_date_dim=True,
    )
    assert ("2026-12-10", "Unknown") in omap
    assert ("2026-12-10", None) in omap
    res = diff_cell_maps(lmap, omap)
    assert res["pass"] is True
    assert res["exact"] == 3


def test_verify_tile_parity_flat_and_pivot():
    flat_res = verify_tile_parity(
        [{"orders.created_date": "2026-12-10", "orders.revenue": 500}],
        [{"orders.created[date]": "Dec 10, 2026", "orders.revenue": 500}],
        {
            "kind": "flat",
            "x_looker": "orders.created_date",
            "x_omni": "orders.created[date]",
            "is_date_dim": True,
            "columns": [{"looker": "orders.revenue", "omni": "orders.revenue"}],
        },
    )
    assert flat_res["pass"] is True
    assert flat_res["exact"] == 1


def test_override_omni_calendar_dates_preserves_numeric_day_offsets():
    q = {
        "filters": {
            "sessions.activity": {"type": "date", "kind": "TIME_FOR_INTERVAL_DURATION", "left_side": "30 days ago", "right_side": "30 days"},
            "sessions.days_since_signup": {"type": "number", "kind": "EQUALS", "values": [0]},
        }
    }
    pinned = override_omni_calendar_dates(q, start_iso="2026-12-10", end_iso_exclusive="2026-12-17")
    assert pinned["filters"]["sessions.activity"]["kind"] == "BETWEEN"
    assert pinned["filters"]["sessions.days_since_signup"] == {"type": "number", "kind": "EQUALS", "values": [0]}


def test_check_governance_readback_handles_slugs_missing_folder_and_prod_mode():
    good_doc = {
        "queryPresentations": {
            "data": {
                "1": {
                    "topicName": "store__orders",
                    "isSql": False,
                    "query": {"join_paths_from_topic_name": "store__orders", "userEditedSQL": ""},
                }
            },
            "order": ["1"],
        }
    }
    assert slugify_folder_prefix("UAT Testing") == "uat-testing/"
    assert check_governance_readback(good_doc, folder_path="uat-testing/commerce", expected_root_prefix="UAT Testing")["pass"] is True
    assert check_governance_readback(good_doc, folder_path="commerce/revenue", expected_root_prefix="", expected_folder_id="f1", actual_folder_id="f1")["pass"] is True

    # Missing document from expected folder must fail even in production mode
    missing = check_governance_readback(good_doc, folder_path="", expected_root_prefix="", expected_folder_id="f1", actual_folder_id=None)
    assert missing["pass"] is False
    assert any("not found inside expected folder" in v for v in missing["violations"])


def test_content_validator_fails_when_target_document_missing():
    class FakeClient:
        def json(self, method: str, path: str, *, body: Any | None = None, ok_codes=(200,)):
            return {"content": [{"identifier": "doc-1", "name": "Orders", "query_issues": [], "filter_issues": []}]}

    ok = run_content_validator(FakeClient(), "model-1", root_folder="migration", target_identifiers={"doc-1"})  # type: ignore[arg-type]
    assert ok["pass"] is True
    assert ok["missing_identifiers"] == []

    missing = run_content_validator(FakeClient(), "model-1", root_folder="", target_identifiers={"doc-1", "doc-2"})  # type: ignore[arg-type]
    assert missing["pass"] is False
    assert missing["missing_identifiers"] == ["doc-2"]
