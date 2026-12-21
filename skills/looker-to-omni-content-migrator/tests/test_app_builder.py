"""Tests for topic-backed Omni App builder, XSS escaping, multi_line, and CSP cleanup."""

from __future__ import annotations

from typing import Any

import pytest

from lib.omni_app_builder import AppChartCard, deploy_omni_app, make_app_query_tab, render_app_html, safe_json_for_script
from lib.omni_v2_builder import build_topic_query, filter_past_days


def test_render_app_html_escapes_script_tags_and_supports_multi_line():
    cards = [
        AppChartCard(
            card_id="funnel",
            title="Checkout </script><script>alert(1)</script>",
            chart_type="merged_ratio_bar",
            col_span=12,
            primary_query="checkout_steps",
            x_field="checkout.step",
            y_field="checkout.users",
            denominator_query="new_signups",
            denominator_field="users.count",
            y_is_pct=True,
        ),
        AppChartCard(
            card_id="by_channel",
            title="Daily Revenue by Channel",
            chart_type="multi_line",
            col_span=12,
            primary_query="daily_orders",
            x_field="orders.created[date]",
            y_field="orders.revenue",
            series_field="orders.channel",
        ),
    ]
    html = render_app_html(
        title="Commerce Funnel",
        subtitle="Migrated from Looker Dashboard 202",
        cards=cards,
    )
    assert "</script><script>alert(1)" not in html
    assert "\\u003c/script\\u003e\\u003cscript\\u003e" in html
    assert "Chart.defaults.animation = false;" in html
    assert "spec.chartType === 'multi_line'" in html
    assert "Expected single scalar denominator row" in html
    assert safe_json_for_script({"x": "<>&\u2028\u2029"}) == '{"x": "\\u003c\\u003e\\u0026\\u2028\\u2029"}'

    with pytest.raises(ValueError, match="Unsupported AppChartCard chart_type"):
        render_app_html(
            title="Bad",
            subtitle="",
            cards=[AppChartCard("x", "X", "unknown_type", 12, "q", "a", "b")],
        )


def test_deploy_omni_app_cleans_up_new_stub_on_csp_warning():
    deleted: list[str] = []

    def run_deploy(warnings: list[str]) -> dict[str, Any]:
        class FakeClient:
            base_url = "https://example.omniapp.co"

            def request(self, method: str, path: str, *, body: Any | None = None, binary: bool = False):
                if method == "PATCH" and path.endswith("/draft"):
                    return 200, '{"draftIdentifier": "draft-1"}'
                if method == "DELETE" and path.startswith("/api/v1/documents/"):
                    deleted.append(path)
                    return 200, "{}"
                raise AssertionError(f"Unexpected request {method} {path}")

            def json(self, method: str, path: str, *, body: Any | None = None, ok_codes=(200,)):
                if method == "POST" and path == "/api/v2/documents":
                    return {"identifier": "app12345"}
                if method == "GET" and path.endswith("/draft/draft-1"):
                    return {"workbookModelId": "wb-999"}
                if method == "PATCH" and path.endswith("/draft/draft-1"):
                    return {"identifier": "app12345", "draftIdentifier": "draft-1"}
                if method == "PUT" and path.endswith("/draft/draft-1/app"):
                    return {"identifier": "app12345", "warnings": warnings}
                if method == "POST" and path.endswith("/draft/publish"):
                    return {"published": True}
                if method == "GET" and path == "/api/v2/documents/app12345":
                    return {"identifier": "app12345", "queryPresentations": {"data": {}, "order": []}}
                raise AssertionError(f"Unexpected json {method} {path}")

        q = build_topic_query(
            table="orders",
            topic="store__orders",
            fields=["orders.created[date]", "orders.order_count"],
            filters={"orders.created": filter_past_days(30)},
        )
        tabs = {"1": make_app_query_tab("daily_orders", "store__orders", q)}
        return deploy_omni_app(
            FakeClient(),  # type: ignore[arg-type]
            shared_model_id="shared-1",
            folder_id="folder-1",
            name="Commerce App",
            description="Test app",
            tabs=tabs,
            tab_order=["1"],
            app_html="<!doctype html><html><body>ok</body></html>",
        )

    res = run_deploy([])
    assert res["url"] == "https://example.omniapp.co/apps/app12345"
    assert deleted == []

    with pytest.raises(RuntimeError, match="CSP/policy warnings"):
        run_deploy(["Script host https://blocked.example.com is not allowed by org CSP"])
    assert deleted == ["/api/v1/documents/app12345"]
