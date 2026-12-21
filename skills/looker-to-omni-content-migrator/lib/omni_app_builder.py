"""Strictly topic-backed Omni App builder for dashboards with cross-explore merges.

Each visualization in the App is powered by governed topic queries stored as
workbook tabs (``queryPresentations``), never raw SQL. Cross-explore merges
execute separate topic queries via ``window.omni.runQueries(omni.queries)`` and
join or divide the results client-side in JavaScript.

Key production invariants enforced here:
  - ``Chart.defaults.animation = false`` so headless PNG exports capture full marks.
  - Inline JSON inside ``<script>`` escapes ``<``, ``>``, ``&``, U+2028, and U+2029.
  - ``PUT /api/v2/documents/{id}/draft/{draftId}/app`` rejects on non-empty ``warnings``
    and cleans up newly created stub apps so no orphan document is left behind.
  - Canonical browser URL for Apps is ``/apps/<identifier>``, NOT ``/dashboards/<identifier>``.
  - ``onData`` callbacks only render and never trigger ``setFilter`` or ``runQueries``.
"""

from __future__ import annotations

import html as html_lib
import json
from dataclasses import dataclass, field
from typing import Any

from lib.http_client import OmniClient
from lib.omni_v2_builder import validate_v2_envelope
from lib.router import canonical_url
from lib.workbook_model import WorkbookFieldSpec, apply_workbook_extensions, open_main_draft


DEFAULT_CHARTJS_CDN = "https://cdn.jsdelivr.net/npm/chart.js@4.4.7/dist/chart.umd.min.js"
SUPPORTED_APP_CHART_TYPES = frozenset({
    "line",
    "bar",
    "multi_line",
    "stacked_pct_bar",
    "merged_ratio_bar",
    "merged_ratio_line",
    "merged_daily_multi_line",
})


@dataclass(frozen=True)
class AppChartCard:
    """Declarative specification for one chart card inside a generated Omni App."""

    card_id: str
    title: str
    chart_type: str  # One of SUPPORTED_APP_CHART_TYPES
    col_span: int  # Out of 24 grid columns (e.g. 8 or 12)
    primary_query: str
    x_field: str
    y_field: str
    subtitle: str = ""
    x_label: str = ""
    y_label: str = ""
    y_is_pct: bool = False
    y_digits: int = 2
    series_field: str | None = None
    denominator_query: str | None = None
    denominator_field: str | None = None
    join_x_field: str | None = None
    join_denom_x_field: str | None = None
    line_color: str = "#1A73E8"
    badges: list[str] = field(default_factory=list)


def safe_json_for_script(value: Any) -> str:
    """Serialize JSON safely for embedding inside an HTML ``<script>`` tag."""
    raw = json.dumps(value)
    return (
        raw.replace("&", "\\u0026")
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def make_app_query_tab(name: str, topic_name: str, query: dict[str, Any]) -> dict[str, Any]:
    """Create a strictly topic-backed workbook tab backing an Omni App query handle."""
    return {
        "name": name,
        "type": "query",
        "topicName": topic_name,
        "prefersChart": False,
        "automaticVis": False,
        "query": query,
        "visConfig": {
            "chartType": "table",
            "fields": list(query["fields"]),
            "version": 0,
            "visConfig": {"visType": "omni-table", "config": {}},
        },
    }


def render_app_html(
    *,
    title: str,
    subtitle: str,
    cards: list[AppChartCard],
    date_bindings: list[tuple[str, str]] | None = None,
    chartjs_url: str = DEFAULT_CHARTJS_CDN,
) -> str:
    """Generate a clean, XSS-safe, theme-aware, zero-animation Omni App HTML bundle."""
    for c in cards:
        if c.chart_type not in SUPPORTED_APP_CHART_TYPES:
            raise ValueError(f"Unsupported AppChartCard chart_type {c.chart_type!r}; expected one of {sorted(SUPPORTED_APP_CHART_TYPES)}")
        if c.chart_type in ("multi_line", "stacked_pct_bar", "merged_daily_multi_line") and not c.series_field:
            raise ValueError(f"Card {c.card_id!r} ({c.chart_type}) requires series_field")
        if c.chart_type in ("merged_ratio_bar", "merged_ratio_line", "merged_daily_multi_line"):
            if not c.denominator_query or not c.denominator_field:
                raise ValueError(f"Card {c.card_id!r} ({c.chart_type}) requires denominator_query and denominator_field")

    safe_title = html_lib.escape(title)
    safe_sub = html_lib.escape(subtitle)
    cards_spec = [
        {
            "cardId": c.card_id,
            "title": c.title,
            "chartType": c.chart_type,
            "primaryQuery": c.primary_query,
            "xField": c.x_field,
            "yField": c.y_field,
            "xLabel": c.x_label,
            "yLabel": c.y_label,
            "yIsPct": c.y_is_pct,
            "yDigits": c.y_digits,
            "seriesField": c.series_field,
            "denominatorQuery": c.denominator_query,
            "denominatorField": c.denominator_field,
            "joinXField": c.join_x_field,
            "joinDenomXField": c.join_denom_x_field,
            "lineColor": c.line_color,
        }
        for c in cards
    ]

    card_html_parts: list[str] = []
    for c in cards:
        span = max(6, min(24, int(c.col_span)))
        badges_html = "".join(f'<span class="pill">{html_lib.escape(b)}</span>' for b in c.badges)
        sub_html = f'<p class="card-sub">{html_lib.escape(c.subtitle)} {badges_html}</p>' if (c.subtitle or badges_html) else ""
        card_html_parts.append(
            f'<section class="card" style="grid-column: span {span};" data-omni-query="{html_lib.escape(c.primary_query)}">'
            f'<div class="card-hdr"><div><h2 class="card-title">{html_lib.escape(c.title)}</h2>{sub_html}</div>'
            f'<div class="card-actions">'
            f'<button class="act-btn act-explore" data-q="{html_lib.escape(c.primary_query)}">Explore</button>'
            f'<button class="act-btn act-wb" data-q="{html_lib.escape(c.primary_query)}">Workbook</button>'
            f"</div></div>"
            f'<div class="chart-wrap"><canvas id="c-{html_lib.escape(c.card_id)}"></canvas>'
            f'<div class="card-state" id="s-{html_lib.escape(c.card_id)}">Loading...</div></div>'
            f"</section>"
        )

    date_bind_json = safe_json_for_script([[q, f] for (q, f) in (date_bindings or [])])
    cards_json = safe_json_for_script(cards_spec)

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>{safe_title}</title>
<script src="{html_lib.escape(chartjs_url)}"></script>
<style>
  :root {{
    --bg: #f6f8fa; --surface: #ffffff; --border: #e2e8f0;
    --text: #0f172a; --muted: #64748b; --accent: #1a73e8;
    --pill-bg: #eef2ff; --pill-fg: #3730a3;
    --grid-line: rgba(148, 163, 184, 0.22);
    --err-bg: #fef2f2; --err-fg: #991b1b;
  }}
  body.prefers-dark {{
    --bg: #0f172a; --surface: #1e293b; --border: #334155;
    --text: #f1f5f9; --muted: #94a3b8; --accent: #60a5fa;
    --pill-bg: #312e81; --pill-fg: #c7d2fe;
    --grid-line: rgba(148, 163, 184, 0.16);
    --err-bg: #450a0a; --err-fg: #fecaca;
  }}
  * {{ box-sizing: border-box; }}
  html, body {{
    margin: 0; padding: 0; background: var(--bg); color: var(--text);
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Inter, sans-serif;
    font-size: 13px;
  }}
  .shell {{ max-width: 1680px; margin: 0 auto; padding: 16px 20px 28px; }}
  .topbar {{
    display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
    gap: 12px; margin-bottom: 14px; padding: 12px 16px;
    background: var(--surface); border: 1px solid var(--border); border-radius: 10px;
  }}
  .topbar h1 {{ margin: 0; font-size: 18px; font-weight: 700; }}
  .meta {{ display: flex; flex-wrap: wrap; gap: 8px; margin-top: 4px; color: var(--muted); font-size: 12px; }}
  .pill {{
    display: inline-flex; align-items: center; padding: 2px 8px; border-radius: 999px;
    font-size: 11px; font-weight: 600; background: var(--pill-bg); color: var(--pill-fg);
  }}
  .filters {{ display: flex; align-items: center; gap: 8px; }}
  select, button {{
    height: 30px; padding: 0 10px; border: 1px solid var(--border); border-radius: 6px;
    background: var(--surface); color: var(--text); font-size: 12px;
  }}
  .btn-primary {{ background: var(--accent); border-color: var(--accent); color: #fff; font-weight: 600; cursor: pointer; }}
  .grid {{ display: grid; grid-template-columns: repeat(24, minmax(0, 1fr)); gap: 14px; }}
  .card {{
    background: var(--surface); border: 1px solid var(--border); border-radius: 10px;
    padding: 12px 14px 10px; display: flex; flex-direction: column; min-height: 310px;
  }}
  .card-hdr {{ display: flex; justify-content: space-between; gap: 8px; margin-bottom: 6px; }}
  .card-title {{ margin: 0; font-size: 14px; font-weight: 600; }}
  .card-sub {{ margin: 2px 0 0; font-size: 11px; color: var(--muted); }}
  .card-actions {{ display: flex; gap: 5px; flex-shrink: 0; }}
  .act-btn {{ display: none; height: 24px; padding: 0 7px; font-size: 11px; cursor: pointer; }}
  .act-btn.enabled {{ display: inline-block; }}
  .chart-wrap {{ position: relative; flex: 1 1 auto; min-height: 240px; width: 100%; }}
  .card-state {{
    position: absolute; inset: 0; display: flex; align-items: center; justify-content: center;
    font-size: 12px; color: var(--muted); pointer-events: none;
  }}
  .card-state.err {{ background: var(--err-bg); color: var(--err-fg); border-radius: 6px; pointer-events: auto; }}
  .card-state.hidden {{ display: none; }}
</style>
</head>
<body>
<div class="shell">
  <div class="topbar">
    <div>
      <h1>{safe_title}</h1>
      <div class="meta">
        <span>{safe_sub}</span>
        <span class="pill" id="status-pill">Loading queries...</span>
      </div>
    </div>
    <div class="filters">
      <select id="date-preset">
        <option value="default" selected>Default Window</option>
        <option value="7d">Last 7 Days</option>
        <option value="14d">Last 14 Days</option>
        <option value="30d">Last 30 Days</option>
        <option value="60d">Last 60 Days</option>
      </select>
      <button class="btn-primary" id="btn-apply">Apply</button>
    </div>
  </div>
  <div class="grid">
    {"".join(card_html_parts)}
  </div>
</div>
<script>
(function () {{
  if (window.Chart) {{
    Chart.defaults.animation = false;
  }}
  const CARDS = {cards_json};
  const DATE_BINDINGS = {date_bind_json};
  const PALETTE = ['#1A73E8','#12B5CB','#E52592','#E8710A','#F9AB00','#34A853','#9334E6','#7B8794'];
  const results = {{}};
  const charts = {{}};

  const num = (v) => (v === null || v === undefined || v === '' ? null : (Number.isFinite(Number(v)) ? Number(v) : null));
  const normDate = (v) => {{
    if (v == null) return '';
    if (typeof v === 'number' && v > 1e11) return new Date(v).toISOString().slice(0, 10);
    const s = String(v).trim();
    return /^\\d{{4}}-\\d{{2}}-\\d{{2}}/.test(s) ? s.slice(0, 10) : s;
  }};
  const clearChart = (id) => {{
    if (charts[id]) {{
      charts[id].destroy();
      delete charts[id];
    }}
  }};
  const setState = (id, msg, err) => {{
    const el = document.getElementById('s-' + id);
    if (!el) return;
    if (msg) clearChart(id);
    el.className = msg ? ('card-state' + (err ? ' err' : '')) : 'card-state hidden';
    el.textContent = msg || '';
  }};
  const draw = (id, cfg) => {{
    if (!window.Chart) {{
      setState(id, 'Chart library failed to load (check org CSP allowlist)', true);
      return;
    }}
    const ctx = document.getElementById('c-' + id);
    if (!ctx) return;
    clearChart(id);
    charts[id] = new Chart(ctx, cfg);
  }};

  function renderCard(spec) {{
    const r1 = results[spec.primaryQuery];
    if (!r1) return;
    if (r1.status === 'error') return setState(spec.cardId, r1.error || 'Query error', true);
    if (r1.status !== 'complete') return setState(spec.cardId, 'Running...', false);

    let r2 = null;
    if (spec.denominatorQuery) {{
      r2 = results[spec.denominatorQuery];
      if (!r2) return;
      if (r2.status === 'error') return setState(spec.cardId, r2.error || 'Denominator query error', true);
      if (r2.status !== 'complete') return setState(spec.cardId, 'Running merged query...', false);
    }}

    const rows = r1.rows || [];
    if (!rows.length) return setState(spec.cardId, 'No data', false);
    setState(spec.cardId, null, false);

    const fmtTick = (val) => spec.yIsPct ? (Number(val) * 100).toFixed(spec.yDigits) + '%' : Number(val).toFixed(spec.yDigits);

    if (spec.chartType === 'merged_ratio_bar' || spec.chartType === 'merged_ratio_line') {{
      const dRows = (r2 && r2.rows) ? r2.rows : [];
      if (dRows.length !== 1) return setState(spec.cardId, 'Expected single scalar denominator row (got ' + dRows.length + ')', true);
      const denom = num(dRows[0][spec.denominatorField]);
      if (!denom) return setState(spec.cardId, 'Zero denominator', false);
      const labels = rows.map(r => String(r[spec.xField] ?? ''));
      const vals = rows.map(r => {{ const v = num(r[spec.yField]); return v !== null ? v / denom : null; }});
      draw(spec.cardId, {{
        type: spec.chartType === 'merged_ratio_bar' ? 'bar' : 'line',
        data: {{ labels, datasets: [{{ label: spec.yLabel || spec.title, data: vals, borderColor: spec.lineColor, backgroundColor: spec.lineColor }}] }},
        options: {{ responsive: true, maintainAspectRatio: false, plugins: {{ legend: {{ display: false }} }}, scales: {{ y: {{ beginAtZero: true, ticks: {{ callback: fmtTick }} }} }} }}
      }});
      return;
    }}

    if (spec.chartType === 'merged_daily_multi_line' && r2) {{
      const denomByX = {{}};
      for (const row of (r2.rows || [])) denomByX[normDate(row[spec.joinDenomXField])] = num(row[spec.denominatorField]);
      const xs = Array.from(new Set(rows.map(r => normDate(r[spec.joinXField])))).sort();
      const seriesNames = Array.from(new Set(rows.map(r => String(r[spec.seriesField] ?? '∅'))));
      const grid = {{}};
      for (const row of rows) {{
        const xk = normDate(row[spec.joinXField]);
        const sk = String(row[spec.seriesField] ?? '∅');
        const den = denomByX[xk];
        const v = num(row[spec.yField]);
        if (!grid[sk]) grid[sk] = {{}};
        grid[sk][xk] = (v !== null && den) ? v / den : null;
      }}
      draw(spec.cardId, {{
        type: 'line',
        data: {{
          labels: xs,
          datasets: seriesNames.map((sk, idx) => ({{
            label: sk, data: xs.map(x => grid[sk][x] ?? null),
            borderColor: PALETTE[idx % PALETTE.length], backgroundColor: PALETTE[idx % PALETTE.length], spanGaps: false
          }}))
        }},
        options: {{ responsive: true, maintainAspectRatio: false, plugins: {{ legend: {{ position: 'bottom' }} }}, scales: {{ y: {{ beginAtZero: true, ticks: {{ callback: fmtTick }} }} }} }}
      }});
      return;
    }}

    if (spec.chartType === 'multi_line' && spec.seriesField) {{
      const xs = Array.from(new Set(rows.map(r => String(r[spec.xField] ?? ''))));
      const seriesNames = Array.from(new Set(rows.map(r => String(r[spec.seriesField] ?? '∅')))).sort();
      const grid = {{}};
      for (const row of rows) {{
        const xk = String(row[spec.xField] ?? '');
        const sk = String(row[spec.seriesField] ?? '∅');
        if (!grid[sk]) grid[sk] = {{}};
        grid[sk][xk] = num(row[spec.yField]);
      }}
      draw(spec.cardId, {{
        type: 'line',
        data: {{
          labels: xs,
          datasets: seriesNames.map((sk, idx) => ({{
            label: sk, data: xs.map(x => grid[sk][x] ?? null),
            borderColor: PALETTE[idx % PALETTE.length], backgroundColor: PALETTE[idx % PALETTE.length], spanGaps: false
          }}))
        }},
        options: {{ responsive: true, maintainAspectRatio: false, plugins: {{ legend: {{ position: 'bottom' }} }}, scales: {{ y: {{ beginAtZero: true, ticks: {{ callback: fmtTick }} }} }} }}
      }});
      return;
    }}

    if (spec.chartType === 'stacked_pct_bar' && spec.seriesField) {{
      const byX = new Map();
      const groups = new Set();
      for (const row of rows) {{
        const xk = row[spec.xField] == null ? '∅' : String(row[spec.xField]);
        const sk = row[spec.seriesField] == null ? '∅' : String(row[spec.seriesField]);
        groups.add(sk);
        if (!byX.has(xk)) byX.set(xk, {{}});
        byX.get(xk)[sk] = (byX.get(xk)[sk] || 0) + (num(row[spec.yField]) || 0);
      }}
      const xs = Array.from(byX.keys());
      const gs = Array.from(groups).sort();
      const totals = xs.map(x => Object.values(byX.get(x)).reduce((a, b) => a + b, 0));
      draw(spec.cardId, {{
        type: 'bar',
        data: {{
          labels: xs,
          datasets: gs.map((g, idx) => ({{
            label: g,
            data: xs.map((x, i) => totals[i] ? ((byX.get(x)[g] || 0) / totals[i]) * 100 : 0),
            backgroundColor: PALETTE[idx % PALETTE.length]
          }}))
        }},
        options: {{ responsive: true, maintainAspectRatio: false, plugins: {{ legend: {{ position: 'bottom' }} }}, scales: {{ x: {{ stacked: true }}, y: {{ stacked: true, max: 100, ticks: {{ callback: v => v + '%' }} }} }} }}
      }});
      return;
    }}

    const labels = rows.map(r => String(r[spec.xField] ?? ''));
    const vals = rows.map(r => num(r[spec.yField]));
    draw(spec.cardId, {{
      type: spec.chartType === 'bar' ? 'bar' : 'line',
      data: {{ labels, datasets: [{{ label: spec.yLabel || spec.title, data: vals, borderColor: spec.lineColor, backgroundColor: spec.lineColor }}] }},
      options: {{ responsive: true, maintainAspectRatio: false, plugins: {{ legend: {{ display: false }} }}, scales: {{ y: {{ beginAtZero: true, ticks: {{ callback: fmtTick }} }} }} }}
    }});
  }}

  function updateStatus() {{
    const pill = document.getElementById('status-pill');
    if (!pill || !window.omni) return;
    const total = omni.queries.length;
    const done = omni.queries.filter(q => results[q] && results[q].status === 'complete').length;
    pill.textContent = done === total ? (total + '/' + total + ' governed queries ready') : ('Loading ' + done + '/' + total + '...');
  }}

  document.getElementById('btn-apply').addEventListener('click', () => {{
    if (!window.omni) return;
    const v = document.getElementById('date-preset').value;
    const map = {{ '7d': ['7 days ago','7 days'], '14d': ['14 days ago','14 days'], '30d': ['30 days ago','30 days'], '60d': ['60 days ago','60 days'] }};
    for (const [qName, field] of DATE_BINDINGS) {{
      if (v === 'default') omni.query(qName).removeFilter(field);
      else omni.query(qName).setFilter(field, {{ time_for_duration: map[v] }});
    }}
  }});

  document.querySelectorAll('.act-explore').forEach(b => b.addEventListener('click', () => window.omni && omni.query(b.dataset.q).explore().catch(() => {{}})));
  document.querySelectorAll('.act-wb').forEach(b => b.addEventListener('click', () => window.omni && omni.query(b.dataset.q).openInWorkbook().catch(() => {{}})));

  if (window.omni) {{
    omni.ready.then(() => {{
      const sync = (a) => {{
        document.querySelectorAll('.act-explore').forEach(b => b.classList.toggle('enabled', !!(a && a.explore)));
        document.querySelectorAll('.act-wb').forEach(b => b.classList.toggle('enabled', !!(a && a.workbook)));
      }};
      if (omni.onQueryActionsChange) omni.onQueryActionsChange(sync);
      else if (omni.queryActions) sync(omni.queryActions);
      omni.onThemeChange(() => CARDS.forEach(renderCard));
      for (const qName of omni.queries) {{
        omni.query(qName).onData((res) => {{
          results[qName] = res;
          updateStatus();
          CARDS.filter(c => c.primaryQuery === qName || c.denominatorQuery === qName).forEach(renderCard);
        }});
      }}
      omni.runQueries(omni.queries);
    }});
  }}
}})();
</script>
</body>
</html>
"""


def deploy_omni_app(
    client: OmniClient,
    *,
    shared_model_id: str,
    folder_id: str,
    name: str,
    description: str,
    tabs: dict[str, dict[str, Any]],
    tab_order: list[str],
    app_html: str,
    app_settings: dict[str, Any] | None = None,
    workbook_extensions: list[WorkbookFieldSpec] | None = None,
    existing_identifier: str | None = None,
    existing_draft_id: str | None = None,
    strict_warnings: bool = True,
) -> dict[str, Any]:
    """Create or update a strictly topic-backed Omni App via draft -> workbook YAML -> PUT app -> publish."""
    envelope_check = {"queryPresentations": {"data": tabs, "order": tab_order}, "app": {"html": app_html}}
    errors = validate_v2_envelope(envelope_check)
    if errors:
        raise ValueError("Invalid Omni App payload:\n  - " + "\n  - ".join(errors))

    settings = dict(app_settings or {"allowDownloads": True, "allowClipboard": True})
    created_new = existing_identifier is None

    if existing_identifier:
        doc_id = existing_identifier
    else:
        created = client.json(
            "POST",
            "/api/v2/documents",
            body={
                "modelId": shared_model_id,
                "folderId": folder_id,
                "name": name,
                "description": description,
                "summary": f"Create Omni App shell for {name}",
                "app": {"html": "<!doctype html><html><body>Initializing...</body></html>", "settings": settings},
            },
            ok_codes=(200, 201),
        )
        doc_id = str(created["identifier"])

    try:
        draft_id, wb_model_id = open_main_draft(
            client,
            doc_id,
            summary=f"Update Omni App {name}",
            existing_draft_id=existing_draft_id,
        )

        if workbook_extensions:
            apply_workbook_extensions(client, wb_model_id, shared_model_id, workbook_extensions)

        client.json(
            "PATCH",
            f"/api/v2/documents/{doc_id}/draft/{draft_id}",
            body={
                "name": name,
                "description": description,
                "summary": f"Attach {len(tab_order)} governed topic tabs to {name}",
                "queryPresentations": {"data": tabs, "order": tab_order},
            },
        )

        put_resp = client.json(
            "PUT",
            f"/api/v2/documents/{doc_id}/draft/{draft_id}/app",
            body={"html": app_html, "settings": settings},
        )
        warnings = list(put_resp.get("warnings") or [])
        if strict_warnings and warnings:
            raise RuntimeError(f"Refusing to publish Omni App {doc_id} due to CSP/policy warnings: {warnings}")

        client.json("POST", f"/api/v2/documents/{doc_id}/draft/publish")
    except Exception:
        # Clean up newly created stub document so failed deploys do not leave orphans behind
        if created_new:
            try:
                client.request("DELETE", f"/api/v1/documents/{doc_id}")
            except Exception:
                pass
        raise

    readback = client.json("GET", f"/api/v2/documents/{doc_id}")
    return {
        "identifier": doc_id,
        "url": canonical_url(client.base_url, "app", doc_id),
        "warnings": warnings,
        "readback": readback,
    }
