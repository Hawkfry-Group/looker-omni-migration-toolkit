#!/usr/bin/env python3
"""Looker-to-Omni v1 Content Migrator CLI.

Subcommands:
  capture  Phase A: capture read-only Looker IR, golden query results, and Looker PNG.
  plan     Inspect captured IR and emit deterministic target-mode + folder routing plan.
  folders  Idempotently provision mirrored Omni folders under an optional root prefix.
  verify   Phase B: verify governance readback, Content Validator, query execution,
           optional cell-by-cell golden parity, and headless Omni PNG renders.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

SKILL_ROOT = Path(__file__).resolve().parent.parent
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))

from lib.http_client import LookerClient, OmniClient
from lib.looker_capture import capture_dashboard_contract, capture_look_contract
from lib.omni_folders import ensure_folder_path
from lib.router import route_content
from lib.verifier import (
    check_governance_readback,
    download_omni_png,
    list_folder_documents,
    override_omni_calendar_dates,
    run_content_validator,
    run_omni_query_json,
    slugify_folder_prefix,
    verify_tile_parity,
)


def cmd_capture(args: argparse.Namespace) -> int:
    client = LookerClient.from_env()
    out_dir = Path(args.output)
    if args.dashboard:
        capture_dashboard_contract(
            client,
            args.dashboard,
            out_dir,
            looker_window=args.window,
            root_folder=args.root_folder,
            capture_png=not args.no_png,
            lock_readonly=not args.no_lock,
        )
        print(f"Captured Looker dashboard {args.dashboard} contract -> {out_dir}")
        return 0
    capture_look_contract(
        client,
        args.look,
        out_dir,
        looker_window=args.window,
        root_folder=args.root_folder,
        capture_png=not args.no_png,
        lock_readonly=not args.no_lock,
    )
    print(f"Captured Looker Look {args.look} contract -> {out_dir}")
    return 0


def cmd_plan(args: argparse.Namespace) -> int:
    ir = json.loads(Path(args.ir).read_text(encoding="utf-8"))
    decision = route_content(ir, root_folder=args.root_folder, force_mode=args.force_mode)
    out = {
        "source_type": decision.source_type,
        "source_id": decision.source_id,
        "title": decision.title,
        "target_mode": decision.target_mode,
        "canonical_url_prefix": decision.canonical_url_prefix,
        "target_folder_path": decision.target_folder_path,
        "merged_tile_count": decision.merged_tile_count,
        "workbook_custom_field_count": decision.workbook_custom_field_count,
        "downstream_dashboards": decision.downstream_dashboards,
        "reasons": decision.reasons,
    }
    print(json.dumps(out, indent=2))
    return 0


def cmd_folders(args: argparse.Namespace) -> int:
    ir = json.loads(Path(args.ir).read_text(encoding="utf-8"))
    decision = route_content(ir, root_folder=args.root_folder)
    if args.dry_run:
        print(f"[dry-run] would ensure folder path: {' / '.join(decision.target_folder_path)} (scope={args.scope})")
        return 0
    client = OmniClient.from_env()
    leaf = ensure_folder_path(
        client,
        decision.target_folder_path,
        scope=args.scope,
        allow_broader_existing_scope=args.allow_broader_existing_scope,
    )
    print(json.dumps({"id": leaf.id, "name": leaf.name, "path": leaf.path, "scope": leaf.scope, "url": leaf.url}, indent=2))
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    if bool(args.window_start) != bool(args.window_end):
        print("Error: specify both --window-start and --window-end together, or neither.", file=sys.stderr)
        return 2
    if not args.model_id and not args.skip_content_validator:
        print("Error: --model-id is required unless --skip-content-validator is explicitly passed.", file=sys.stderr)
        return 2

    manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    if not isinstance(manifest, dict) or not manifest:
        print("Error: manifest.json must be a non-empty object of deployed items.", file=sys.stderr)
        return 2

    client = OmniClient.from_env()
    out_dir = Path(args.output)
    out_dir.mkdir(parents=True, exist_ok=True)

    # Index all documents inside each expected target folder (paginated)
    folder_members: dict[str, dict[str, str]] = {}
    seen_folders: set[str] = set()
    for item in manifest.values():
        fid = item.get("omni_folder_id")
        if fid and fid not in seen_folders:
            seen_folders.add(fid)
            for rec in list_folder_documents(client, str(fid)):
                folder_members[str(rec["identifier"])] = {
                    "folder_id": str(fid),
                    "folder_path": str((rec.get("folder") or {}).get("path") or ""),
                }

    report: dict[str, Any] = {
        "governance": {},
        "queries": {},
        "parity": {},
        "renders": {},
        "parity_checked": False,
    }
    root_prefix = slugify_folder_prefix(args.root_folder)
    doc_ids: set[str] = set()

    for key, item in manifest.items():
        doc_id = str(item["omni_identifier"])
        target_mode = str(item.get("target_mode") or "dashboard")
        doc_ids.add(doc_id)

        doc_state = client.json("GET", f"/api/v2/documents/{doc_id}")
        app_html = None
        if target_mode == "app":
            app_resp = client.json("GET", f"/api/v2/documents/{doc_id}/app")
            app_html = ((app_resp.get("app") or {}).get("html")) or app_resp.get("html") or ""

        finfo = folder_members.get(doc_id) or {}
        gov = check_governance_readback(
            doc_state,
            folder_path=finfo.get("folder_path") or "",
            expected_root_prefix=root_prefix,
            expected_folder_id=item.get("omni_folder_id"),
            actual_folder_id=finfo.get("folder_id"),
            is_app=(target_mode == "app"),
            app_html=app_html,
        )
        report["governance"][key] = gov

        # Execute every saved query anchored to the document's workbook model
        queries_resp = client.json("GET", f"/api/v1/documents/{doc_id}/queries").get("queries") or []
        q_results: dict[str, Any] = {}
        rows_by_name: dict[str, list[dict[str, Any]]] = {}
        allow_empty = set(item.get("allow_empty_tiles") or [])
        for idx, q_entry in enumerate(queries_resp, start=1):
            qname = str(q_entry.get("name") or f"tile_{idx}")
            qkey = f"{idx}:{qname}"
            qobj = q_entry["query"]
            if args.window_start and args.window_end:
                qobj = override_omni_calendar_dates(qobj, start_iso=args.window_start, end_iso_exclusive=args.window_end)
            try:
                rows = run_omni_query_json(client, qobj)
                non_empty_ok = (len(rows) > 0) or (qname in allow_empty)
                q_results[qkey] = {"name": qname, "pass": non_empty_ok, "rows": len(rows)}
                if not non_empty_ok:
                    q_results[qkey]["error"] = "Query returned 0 rows (not listed in allow_empty_tiles)"
                rows_by_name[qname] = rows
            except Exception as exc:
                q_results[qkey] = {"name": qname, "pass": False, "error": str(exc)}
        report["queries"][key] = {
            "pass": all(v["pass"] for v in q_results.values()) and len(q_results) > 0,
            "tiles": q_results,
        }

        # Cell-by-cell parity against Phase A golden contract when configured in manifest
        golden_path = item.get("golden_path")
        parity_specs = item.get("parity_tiles") or []
        if golden_path and parity_specs:
            report["parity_checked"] = True
            golden = json.loads(Path(golden_path).read_text(encoding="utf-8"))
            tile_diffs: dict[str, Any] = {}
            for pspec in parity_specs:
                tname = pspec["omni_tile_name"]
                ltile_id = pspec.get("looker_tile_id")
                if ltile_id is not None:
                    lrows = (golden.get("tiles") or {}).get(str(ltile_id), {}).get("result", {}).get("rows") or []
                else:
                    lrows = (golden.get("result") or {}).get("rows") or []
                orows = rows_by_name.get(tname)
                if orows is None:
                    tile_diffs[tname] = {"pass": False, "error": f"Omni tile {tname!r} was not executed"}
                else:
                    tile_diffs[tname] = verify_tile_parity(lrows, orows, pspec)
            report["parity"][key] = {
                "pass": all(v["pass"] for v in tile_diffs.values()) and len(tile_diffs) > 0,
                "tiles": tile_diffs,
            }
        elif args.require_parity:
            report["parity"][key] = {
                "pass": False,
                "error": "Missing golden_path or parity_tiles in manifest while --require-parity is set",
            }

        if not args.no_png:
            ok, detail = download_omni_png(client, target_mode, doc_id, out_dir / f"{key}_omni.png")
            report["renders"][key] = {"pass": ok, "detail": detail}

    if args.model_id:
        report["content_validator"] = run_content_validator(
            client,
            args.model_id,
            root_folder=args.root_folder,
            target_identifiers=doc_ids,
        )
    else:
        report["content_validator"] = {"skipped": True, "pass": True}

    parity_ok = all(v["pass"] for v in report["parity"].values()) if report["parity"] else (not args.require_parity)
    overall = (
        len(report["governance"]) > 0
        and all(v["pass"] for v in report["governance"].values())
        and all(v["pass"] for v in report["queries"].values())
        and parity_ok
        and (all(v["pass"] for v in report["renders"].values()) if not args.no_png else True)
        and report["content_validator"]["pass"]
    )
    report["overall_pass"] = overall
    (out_dir / "verify_report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(
        json.dumps(
            {
                "overall_pass": overall,
                "parity_checked": report["parity_checked"],
                "content_validator_skipped": bool(report["content_validator"].get("skipped")),
                "report": str(out_dir / "verify_report.json"),
            },
            indent=2,
        )
    )
    return 0 if overall else 1


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Looker-to-Omni v1 Content Migrator")
    sub = p.add_subparsers(dest="command", required=True)

    cap = sub.add_parser("capture", help="Phase A: capture read-only Looker IR, golden rows, and PNG")
    cap_target = cap.add_mutually_exclusive_group(required=True)
    cap_target.add_argument("--dashboard", help="Looker dashboard ID")
    cap_target.add_argument("--look", help="Looker Look ID")
    cap.add_argument("--window", required=True, help="Fixed closed Looker date range, e.g. '2026/01/01 to 2026/01/08'")
    cap.add_argument("--root-folder", default="migration", help="Optional UAT/testing root prefix (default: migration); pass '' in production to mirror Looker folders directly")
    cap.add_argument("--output", required=True, help="Output directory for contract artifacts")
    cap.add_argument("--no-png", action="store_true", help="Skip Looker PNG capture")
    cap.add_argument("--no-lock", action="store_true", help="Do not chmod contract files read-only")
    cap.set_defaults(func=cmd_capture)

    pln = sub.add_parser("plan", help="Route a captured IR JSON to Dashboard, Omni App, or Look Workbook")
    pln.add_argument("--ir", required=True, help="Path to captured ir.json")
    pln.add_argument("--root-folder", default="migration", help="Optional UAT/testing root prefix (default: migration); pass '' in production to mirror Looker folders directly")
    pln.add_argument("--force-mode", choices=["dashboard", "app", "look_workbook"], help="Override automatic mode selection")
    pln.set_defaults(func=cmd_plan)

    fld = sub.add_parser("folders", help="Provision mirrored Omni folder hierarchy under the root folder")
    fld.add_argument("--ir", required=True, help="Path to captured ir.json")
    fld.add_argument("--root-folder", default="migration", help="Optional UAT/testing root prefix (default: migration); pass '' in production to mirror Looker folders directly")
    fld.add_argument("--scope", default="restricted", choices=["restricted", "organization"], help="Folder visibility scope")
    fld.add_argument("--allow-broader-existing-scope", action="store_true", help="Allow reusing an existing folder whose visibility is broader than --scope")
    fld.add_argument("--dry-run", action="store_true", help="Print target path without calling Omni API")
    fld.set_defaults(func=cmd_folders)

    ver = sub.add_parser("verify", help="Phase B: verify governance, Content Validator, queries, parity, and PNG renders")
    ver.add_argument("--manifest", required=True, help="Path to deployment manifest.json")
    ver.add_argument("--output", required=True, help="Directory for verification report and rendered PNGs")
    ver.add_argument("--model-id", help="Shared Omni model UUID for Content Validator")
    ver.add_argument("--skip-content-validator", action="store_true", help="Explicitly skip Content Validator when --model-id is omitted")
    ver.add_argument("--require-parity", action="store_true", help="Fail unless every manifest entry defines golden_path and parity_tiles")
    ver.add_argument("--root-folder", default="migration", help="Expected root folder prefix for UAT/testing (default: migration); pass '' for production")
    ver.add_argument("--window-start", help="Optional ISO start date (inclusive) for parity execution")
    ver.add_argument("--window-end", help="Optional ISO end date (exclusive) for parity execution")
    ver.add_argument("--no-png", action="store_true", help="Skip headless Omni PNG renders")
    ver.set_defaults(func=cmd_verify)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
