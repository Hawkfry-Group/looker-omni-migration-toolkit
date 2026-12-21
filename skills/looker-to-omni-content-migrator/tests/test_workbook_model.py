"""Tests for workbook-model combined YAML injection, inline maps, updates, and 409 safety."""

from __future__ import annotations

from typing import Any

import pytest

from lib.workbook_model import (
    WorkbookFieldSpec,
    apply_workbook_extensions,
    inject_field_into_topic_yaml,
    open_main_draft,
)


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


def test_inject_measure_updates_existing_definition_when_replace_true():
    v1 = """      completed_orders:
        sql: ${order_id}
        aggregate_type: count"""
    updated = inject_field_into_topic_yaml(
        SAMPLE_TOPIC_YAML,
        view_name="orders",
        section="measures",
        field_name="completed_orders",
        field_block=v1,
    )
    assert "aggregate_type: count" in updated
    assert "order_count:" in updated

    v2 = """      completed_orders:
        sql: ${order_id}
        aggregate_type: count_distinct"""
    replaced = inject_field_into_topic_yaml(
        updated,
        view_name="orders",
        section="measures",
        field_name="completed_orders",
        field_block=v2,
    )
    assert replaced.count("completed_orders:") == 1
    assert "aggregate_type: count_distinct" in replaced
    assert "order_count:" in replaced


def test_inject_handles_inline_empty_maps_and_trailing_comments():
    yaml_with_empty = """base_view: orders
views: {} # empty inline map
"""
    updated = inject_field_into_topic_yaml(
        yaml_with_empty,
        view_name="orders",
        section="measures",
        field_name="avg_ship_days",
        field_block="      avg_ship_days:\n        sql: CAST(${ship_days} AS DOUBLE PRECISION)\n        aggregate_type: average",
    )
    assert "views: {}" not in updated
    assert "views:\n\n  orders:\n    measures:\n      avg_ship_days:" in updated


def test_open_main_draft_refuses_to_hijack_409_unless_explicit_draft_id():
    class ConflictClient:
        def request(self, method: str, path: str, *, body: Any | None = None, binary: bool = False):
            return 409, '{"detail": "Draft already exists: other-user-draft"}'

        def json(self, method: str, path: str, *, body: Any | None = None, ok_codes=(200,)):
            if path.endswith("/draft/my-draft-1"):
                return {"workbookModelId": "wb-explicit"}
            raise AssertionError(f"Unexpected call {method} {path}")

    with pytest.raises(RuntimeError, match="HTTP 409"):
        open_main_draft(ConflictClient(), "doc-1")  # type: ignore[arg-type]

    draft_id, wb_id = open_main_draft(ConflictClient(), "doc-1", existing_draft_id="my-draft-1")  # type: ignore[arg-type]
    assert draft_id == "my-draft-1"
    assert wb_id == "wb-explicit"


def test_apply_workbook_extensions_refuses_shared_model_and_non_topic_files():
    class DummyClient:
        def json(self, method: str, path: str, *, body: Any | None = None, ok_codes=(200,)) -> Any:
            raise AssertionError("Should not reach API")

    spec = WorkbookFieldSpec(
        topic_file="Commerce/store__orders.topic",
        view_name="orders",
        section="dimensions",
        field_name="tier_num",
        yaml_block="      tier_num:\n        sql: CAST(${tier} AS INTEGER)",
    )
    with pytest.raises(ValueError, match="shared semantic model"):
        apply_workbook_extensions(DummyClient(), "same-id", "same-id", [spec])  # type: ignore[arg-type]

    bad_file_spec = WorkbookFieldSpec(
        topic_file="public/orders.view",
        view_name="orders",
        section="dimensions",
        field_name="tier_num",
        yaml_block="      tier_num:\n        sql: CAST(${tier} AS INTEGER)",
    )
    with pytest.raises(ValueError, match=r"\.topic"):
        apply_workbook_extensions(DummyClient(), "wb-2", "shared-1", [bad_file_spec])  # type: ignore[arg-type]
