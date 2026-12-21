"""Tests for safe workbook-model combined YAML injection and shared-model guardrails."""

from __future__ import annotations

from typing import Any

import pytest

from lib.workbook_model import WorkbookFieldSpec, apply_workbook_extensions, inject_field_into_topic_yaml


SAMPLE_TOPIC_YAML = """base_view: orders
label: Orders

views:
  orders:
    extends: [ standard_orders ]
    dimensions:
      status:
        label: Status
    measures:
      order_count:
        aggregate_type: count
"""


def test_inject_measure_into_existing_view_is_idempotent():
    block = """      completed_orders:
        sql: ${order_id}
        aggregate_type: count_distinct
        filters:
          status:
            is: complete"""
    updated = inject_field_into_topic_yaml(
        SAMPLE_TOPIC_YAML,
        view_name="orders",
        section="measures",
        field_name="completed_orders",
        field_block=block,
    )
    assert "completed_orders:" in updated
    assert "order_count:" in updated  # existing inherited/defined measure preserved

    # Re-running does not duplicate
    again = inject_field_into_topic_yaml(
        updated,
        view_name="orders",
        section="measures",
        field_name="completed_orders",
        field_block=block,
    )
    assert again == updated


def test_inject_field_into_new_joined_view_and_new_section():
    block = """      avg_days_to_ship:
        sql: CAST(${days_to_ship} AS DOUBLE PRECISION)
        aggregate_type: average"""
    updated = inject_field_into_topic_yaml(
        SAMPLE_TOPIC_YAML,
        view_name="shipments",
        section="measures",
        field_name="avg_days_to_ship",
        field_block=block,
    )
    assert "  shipments:\n    measures:\n      avg_days_to_ship:" in updated
    assert "  orders:" in updated


def test_apply_workbook_extensions_refuses_shared_model_mutation():
    class DummyClient:
        def json(self, method: str, path: str, *, body: Any | None = None, ok_codes=(200,)) -> Any:
            raise AssertionError("Should never reach API when workbook_model_id == shared_model_id")

    spec = WorkbookFieldSpec(
        topic_file="Commerce/store__orders.topic",
        view_name="orders",
        section="dimensions",
        field_name="tier_num",
        yaml_block="      tier_num:\n        sql: CAST(${tier} AS INTEGER)",
    )
    with pytest.raises(ValueError, match="shared semantic model"):
        apply_workbook_extensions(DummyClient(), "same-id", "same-id", [spec])  # type: ignore[arg-type]


def test_apply_workbook_extensions_sends_full_combined_yaml():
    posted: list[dict[str, Any]] = []

    class FakeClient:
        def json(self, method: str, path: str, *, body: Any | None = None, ok_codes=(200,)) -> Any:
            if method == "GET" and "mode=combined" in path:
                return {"files": {"Commerce/store__orders.topic": SAMPLE_TOPIC_YAML}}
            if method == "POST" and path.endswith("/yaml"):
                posted.append(body)
                return {"ok": True}
            raise AssertionError(f"Unexpected call: {method} {path}")

    spec = WorkbookFieldSpec(
        topic_file="Commerce/store__orders.topic",
        view_name="orders",
        section="dimensions",
        field_name="tier_number",
        yaml_block="      tier_number:\n        sql: CAST(${tier} AS INTEGER)",
    )
    written = apply_workbook_extensions(FakeClient(), "wb-model-2", "shared-model-1", [spec])  # type: ignore[arg-type]
    assert len(posted) == 1
    assert posted[0]["mode"] == "combined"
    assert "order_count:" in posted[0]["yaml"]
    assert "tier_number:" in posted[0]["yaml"]
    assert "Commerce/store__orders.topic" in written
