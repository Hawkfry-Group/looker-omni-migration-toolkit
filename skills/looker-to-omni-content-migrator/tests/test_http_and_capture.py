"""Tests for HTTP safety, Looker capture per-source listen isolation, folder scope checks, and CLI."""

from __future__ import annotations

import json
import subprocess
import sys
import urllib.error
from pathlib import Path
from typing import Any

import pytest

from lib.http_client import RetryConfig, _SafeRedirectHandler, request_raw
from lib.looker_capture import capture_dashboard_contract, run_looker_inline_query
from lib.omni_folders import ensure_folder_path

CLI = Path(__file__).resolve().parent.parent / "scripts" / "migrate_content.py"


def test_http_post_never_retries_503_while_get_does(monkeypatch):
    calls: list[str] = []

    def fake_open(req, timeout=None):
        calls.append(req.get_method())
        raise urllib.error.HTTPError(req.full_url, 503, "Service Unavailable", hdrs=None, fp=None)

    monkeypatch.setattr("lib.http_client._OPENER.open", fake_open)
    monkeypatch.setattr("lib.http_client.time.sleep", lambda _: None)

    code_post, _ = request_raw("POST", "https://example.omniapp.co/api/v1/folders", body={"name": "x"}, retry=RetryConfig(max_attempts=3, pace_seconds=0))
    assert code_post == 503
    assert calls == ["POST"]  # Never retried!

    calls.clear()
    code_get, _ = request_raw("GET", "https://example.omniapp.co/api/v1/folders", retry=RetryConfig(max_attempts=3, pace_seconds=0))
    assert code_get == 503
    assert calls == ["GET", "GET", "GET"]


def test_redirect_strips_authorization_cross_host():
    import urllib.request

    handler = _SafeRedirectHandler()
    orig = urllib.request.Request("https://a.example.com/path", headers={"Authorization": "Bearer secret"})
    cross = handler.redirect_request(orig, None, 302, "Found", {}, "https://b.example.com/other")
    assert cross is not None
    assert cross.get_header("Authorization") is None


def test_looker_capture_isolates_merged_source_listens_and_rejects_error_rows():
    executed_queries: list[dict[str, Any]] = []

    class FakeLooker:
        def json(self, method: str, path: str, *, body: Any | None = None, ok_codes=(200,)):
            if path == "/dashboards/50":
                return {
                    "id": "50",
                    "title": "Merged Dashboard",
                    "folder": {"id": "f2"},
                    "dashboard_filters": [
                        {"name": "Event Date", "default_value": "30 days ago for 30 days"},
                        {"name": "Tier", "default_value": "pro"},
                    ],
                    "dashboard_layouts": [],
                    "dashboard_elements": [
                        {
                            "id": "100",
                            "title": "Funnel",
                            "type": "vis",
                            "merge_result_id": "m1",
                            "result_maker": {
                                "filterables": [
                                    {
                                        "model": "store",
                                        "view": "orders",
                                        "name": "Orders",
                                        "listen": [{"dashboard_filter_name": "Tier", "field": "orders.tier"}],
                                    },
                                    {
                                        "model": "store",
                                        "view": "users",
                                        "name": "Users",
                                        "listen": [],
                                    },
                                ]
                            },
                        }
                    ],
                }
            if path == "/folders/f2":
                return {"id": "f2", "name": "Commerce", "parent_id": "f1"}
            if path == "/folders/f1":
                return {"id": "f1", "name": "Shared", "parent_id": None}
            if path == "/merge_queries/m1":
                return {
                    "vis_config": {},
                    "dynamic_fields": None,
                    "source_queries": [
                        {"name": "Orders", "query_id": "q1", "merge_fields": None},
                        {"name": "Users", "query_id": "q2", "merge_fields": []},
                    ],
                }
            if path == "/queries/q1":
                return {"model": "store", "view": "orders", "fields": ["orders.count"], "filters": {"orders.created_date": "30 days ago for 30 days"}}
            if path == "/queries/q2":
                return {"model": "store", "view": "users", "fields": ["users.count"], "filters": {"users.signup_date": "30 days ago for 30 days"}}
            if path == "/queries/run/json":
                executed_queries.append(body)
                return [{"count": 10}]
            raise AssertionError(f"Unexpected Looker call: {method} {path}")

    import tempfile

    with tempfile.TemporaryDirectory() as td:
        capture_dashboard_contract(
            FakeLooker(),  # type: ignore[arg-type]
            "50",
            Path(td) / "c50",
            looker_window="2026/01/01 to 2026/01/08",
            capture_png=False,
            lock_readonly=False,
        )
    # Orders gets orders.tier; Users MUST NOT inherit orders.tier!
    assert executed_queries[0]["filters"].get("orders.tier") == "pro"
    assert "orders.tier" not in executed_queries[1]["filters"]

    # Inline looker_error row rejected
    class ErrLooker:
        def json(self, method: str, path: str, *, body: Any | None = None, ok_codes=(200,)):
            return [{"looker_error": "View not found"}]

    with pytest.raises(RuntimeError, match="inline error row"):
        run_looker_inline_query(ErrLooker(), {"model": "store", "view": "orders", "fields": []}, {})  # type: ignore[arg-type]


def test_folder_scope_refuses_broader_existing_folder():
    class FakeOmni:
        base_url = "https://example.omniapp.co"

        def json(self, method: str, path: str, *, body: Any | None = None, ok_codes=(200,)):
            return {
                "records": [{"id": "f1", "name": "migration", "path": "migration", "scope": "organization"}],
                "pageInfo": {"hasNextPage": False, "nextCursor": None},
            }

    with pytest.raises(RuntimeError, match="broader than requested"):
        ensure_folder_path(FakeOmni(), ["migration"], scope="restricted")  # type: ignore[arg-type]


def test_cli_validation_errors(tmp_path):
    # Empty manifest rejected
    m = tmp_path / "empty.json"
    m.write_text("{}", encoding="utf-8")
    p = subprocess.run(
        [sys.executable, str(CLI), "verify", "--manifest", str(m), "--output", str(tmp_path / "out"), "--skip-content-validator"],
        capture_output=True,
        text=True,
    )
    assert p.returncode == 2
    assert "non-empty object" in p.stderr

    # Partial window rejected
    p2 = subprocess.run(
        [sys.executable, str(CLI), "verify", "--manifest", str(m), "--output", str(tmp_path / "out"), "--window-start", "2026-01-01", "--skip-content-validator"],
        capture_output=True,
        text=True,
    )
    assert p2.returncode == 2
    assert "--window-start and --window-end" in p2.stderr

    # Missing --model-id without --skip-content-validator rejected
    p3 = subprocess.run(
        [sys.executable, str(CLI), "verify", "--manifest", str(m), "--output", str(tmp_path / "out")],
        capture_output=True,
        text=True,
    )
    assert p3.returncode == 2
    assert "--model-id" in p3.stderr
