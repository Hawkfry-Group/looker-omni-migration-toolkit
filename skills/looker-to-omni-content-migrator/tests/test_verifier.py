"""Tests for Phase B deterministic verifier: governance, Omni 2-row pivot JSON, dates, and parity."""

from __future__ import annotations

from lib.verifier import (
    check_governance_readback,
    diff_cell_maps,
    extract_looker_pivoted_map,
    extract_omni_pivoted_map,
    norm_date,
    override_omni_calendar_dates,
    remap_unpivoted_rows,
    to_number,
)


def test_number_and_date_normalization():
    assert to_number("1,234.50") == 1234.5
    assert to_number("75.25%") == 0.7525
    assert to_number("") is None
    assert norm_date("Dec 10, 2026") == "2026-12-10"
    assert norm_date("2026-12-10T00:00:00Z") == "2026-12-10"
    assert norm_date("2026/12/10") == "2026-12-10"


def test_remap_unpivoted_label_rows_by_field_position():
    rows = [{"Created Date": "Dec 10, 2026", "Order Count": 42, "Revenue": 199.5}]
    remapped = remap_unpivoted_rows(rows, ["orders.created[date]", "orders.order_count", "orders.revenue"])
    assert remapped == [{"orders.created[date]": "Dec 10, 2026", "orders.order_count": 42, "orders.revenue": 199.5}]


def test_omni_two_row_pivoted_json_matches_looker_nested_pivot():
    looker_rows = [
        {
            "orders.created_date": "2026-12-10",
            "orders.revenue": {"orders.channel": {"web": 1250.5, "mobile": 840.0, "partner": None}},
        },
        {
            "orders.created_date": "2026-12-11",
            "orders.revenue": {"orders.channel": {"web": 1310.0, "mobile": None, "partner": 95.0}},
        },
    ]
    omni_rows = [
        {"Channel": "Activity Date", "web": "Revenue", "mobile": "Revenue", "partner": "Revenue"},
        {"Channel": "Dec 10, 2026", "web": 1250.5, "mobile": 840.0, "partner": ""},
        {"Channel": "Dec 11, 2026", "web": 1310.0, "mobile": "", "partner": 95.0},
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
    res = diff_cell_maps(lmap, omap)
    assert res["pass"] is True
    assert res["total_cells"] == 6
    assert res["exact"] == 6
    assert res["mismatches"] == 0


def test_diff_cell_maps_supports_known_decision_int_truncation():
    res = diff_cell_maps({"2026-12-10": 100}, {"2026-12-10": 100.73}, allow_int_trunc=True)
    assert res["pass"] is True
    assert res["known_decision"] == 1
    assert res["mismatches"] == 0

    strict = diff_cell_maps({"2026-12-10": 100}, {"2026-12-10": 100.73}, allow_int_trunc=False)
    assert strict["pass"] is False
    assert strict["mismatches"] == 1


def test_override_omni_calendar_dates_preserves_numeric_day_offsets():
    q = {
        "filters": {
            "sessions.activity": {"type": "date", "kind": "TIME_FOR_INTERVAL_DURATION", "left_side": "30 days ago", "right_side": "30 days"},
            "sessions.days_since_acquisition_date": {"type": "number", "kind": "EQUALS", "values": [0]},
        }
    }
    pinned = override_omni_calendar_dates(q, start_iso="2026-12-10", end_iso_exclusive="2026-12-17")
    assert pinned["filters"]["sessions.activity"] == {
        "type": "date",
        "kind": "BETWEEN",
        "left_side": "2026-12-10",
        "right_side": "2026-12-17",
    }
    assert pinned["filters"]["sessions.days_since_acquisition_date"] == {"type": "number", "kind": "EQUALS", "values": [0]}


def test_check_governance_readback_catches_raw_sql_and_wrong_folder():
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
    ok = check_governance_readback(good_doc, folder_path="migration/commerce/revenue")
    assert ok["pass"] is True

    # Production mode: empty expected_root_prefix mirrors Looker hierarchy directly
    ok_prod = check_governance_readback(good_doc, folder_path="commerce/revenue", expected_root_prefix="")
    assert ok_prod["pass"] is True

    bad_doc = {
        "queryPresentations": {
            "data": {
                "1": {
                    "topicName": "store__orders",
                    "isSql": True,
                    "query": {"join_paths_from_topic_name": "other_topic", "userEditedSQL": "SELECT 1"},
                }
            },
            "order": ["1"],
        }
    }
    bad = check_governance_readback(bad_doc, folder_path="shared/commerce", is_app=True, app_html="")
    assert bad["pass"] is False
    assert len(bad["violations"]) >= 4
