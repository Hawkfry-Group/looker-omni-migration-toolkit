"""Tests for target-mode routing, folder mirroring, and idempotent folder provisioning."""

from __future__ import annotations

import json
from typing import Any

import pytest

from lib.omni_folders import ensure_folder_path
from lib.router import canonical_url, mirror_folder_path, route_content


class FakeOmniClient:
    def __init__(self, initial_folders: list[dict[str, Any]]) -> None:
        self.base_url = "https://example.omniapp.co"
        self.folders = list(initial_folders)
        self.created: list[dict[str, Any]] = []
        self._seq = 100

    def json(self, method: str, path: str, *, body: Any | None = None, ok_codes=(200,)) -> Any:
        if method == "GET" and path.startswith("/api/v1/folders"):
            return {"records": list(self.folders), "pageInfo": {"hasNextPage": False, "nextCursor": None}}
        if method == "POST" and path == "/api/v1/folders":
            self._seq += 1
            parent_id = body.get("parentFolderId")
            parent = next((f for f in self.folders if f["id"] == parent_id), None)
            slug = body["name"].lower().replace(" ", "-")
            fpath = f"{parent['path']}/{slug}" if parent else slug
            rec = {
                "id": f"folder-{self._seq}",
                "name": body["name"],
                "path": fpath,
                "scope": body.get("scope", "restricted"),
            }
            self.folders.append(rec)
            self.created.append(rec)
            return rec
        raise AssertionError(f"Unexpected API call: {method} {path}")


def test_mirror_folder_path_strips_shared_and_prepends_root():
    assert mirror_folder_path(["Shared", "Commerce", "Revenue"]) == ["migration", "Commerce", "Revenue"]
    assert mirror_folder_path(["Shared", "Commerce", "Checkout", "Dashboards"], root_folder="uat") == [
        "uat",
        "Commerce",
        "Checkout",
        "Dashboards",
    ]
    assert mirror_folder_path(["migration", "Commerce"]) == ["migration", "Commerce"]
    assert mirror_folder_path(["All Folders", "Shared", "Ops"]) == ["migration", "Ops"]
    # Production mode: empty root_folder mirrors Looker hierarchy directly at Omni root
    assert mirror_folder_path(["Shared", "Commerce", "Revenue"], root_folder="") == ["Commerce", "Revenue"]


def test_route_standard_dashboard_to_native_v2():
    ir = {
        "source_type": "looker_api_dashboard",
        "source_id": "101",
        "title": "Storefront Revenue",
        "source_folder_path": ["Shared", "Commerce", "Executive"],
        "tiles": [
            {"id": "1", "title": "Daily Revenue", "query": {"model": "store", "view": "orders"}},
        ],
    }
    decision = route_content(ir)
    assert decision.target_mode == "dashboard"
    assert decision.canonical_url_prefix == "/dashboards"
    assert decision.target_folder_path == ["migration", "Commerce", "Executive"]
    assert decision.merged_tile_count == 0
    assert canonical_url("https://example.omniapp.co", decision.target_mode, "abc123") == "https://example.omniapp.co/dashboards/abc123"


def test_route_merged_dashboard_to_omni_app_and_counts_custom_measures():
    df = json.dumps([
        {"category": "measure", "measure": "vip_orders", "is_disabled": False},
        {"category": "measure", "measure": "disabled_metric", "is_disabled": True},
        {"category": "table_calculation", "table_calculation": "conv_rate"},
    ])
    ir = {
        "source_type": "looker_api_dashboard",
        "source_id": "202",
        "title": "Checkout Funnel",
        "source_folder_path": ["Shared", "Commerce", "Product"],
        "tiles": [
            {"id": "10", "title": "Orders", "query": {"dynamic_fields": df}},
            {"id": "11", "title": "Merged Funnel", "merge_result_id": "m_1", "merge": {"sources": []}},
        ],
    }
    decision = route_content(ir)
    assert decision.target_mode == "app"
    assert decision.canonical_url_prefix == "/apps"
    assert decision.merged_tile_count == 1
    assert decision.workbook_custom_field_count == 1
    assert canonical_url("https://example.omniapp.co", decision.target_mode, "app99") == "https://example.omniapp.co/apps/app99"


def test_route_standalone_look_with_downstream_dependency():
    ir = {
        "source_type": "looker_look",
        "source_id": "55",
        "title": "Orders by Region",
        "source_folder_path": ["Shared", "Commerce", "Looks"],
        "downstream_dashboards": [{"dashboard.id": 12, "dashboard.title": "Regional Overview"}],
        "query": {"model": "store", "view": "orders"},
    }
    decision = route_content(ir)
    assert decision.target_mode == "look_workbook"
    assert decision.canonical_url_prefix == "/dashboards"
    assert len(decision.downstream_dashboards) == 1
    assert any("downstream dashboard" in r for r in decision.reasons)


def test_ensure_folder_path_is_idempotent_and_restricted():
    client = FakeOmniClient(
        [{"id": "f-root", "name": "migration", "path": "migration", "scope": "restricted"}]
    )
    leaf1 = ensure_folder_path(client, ["migration", "Commerce", "Revenue"], scope="restricted")
    assert leaf1.path == "migration/commerce/revenue"
    assert leaf1.scope == "restricted"
    assert len(client.created) == 2

    # Second call creates nothing new
    leaf2 = ensure_folder_path(client, ["migration", "Commerce", "Revenue"], scope="restricted")
    assert leaf2.id == leaf1.id
    assert len(client.created) == 2

    with pytest.raises(ValueError):
        ensure_folder_path(client, [])
