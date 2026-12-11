import argparse
import os

from app.domain.contracts import PROFILE


def parser():
    root = argparse.ArgumentParser(prog="python3 -m app", description=PROFILE["summary"])
    root.add_argument("--db", default=os.environ.get("CATALOG_DB", "data/catalog.sqlite3"),
                      help="SQLite state file")
    root.add_argument("--actor", default="local-operator")
    root.add_argument("--role", choices=("editor", "publisher", "viewer"), default="publisher")
    commands = root.add_subparsers(dest="command", required=True)
    for name, help_text in {
        "seed": "Load the local sample data", "profile": "Print fields and operation names",
        "demo": "Run the sample catalog and query cases",
        "walkthrough": "Verify a release transition and persistence in a temporary database", "status": "Check database and active generation",
        "releases": "Inspect release and policy history",
    }.items():
        commands.add_parser(name, help=help_text)
    search = commands.add_parser("search", help="Run a query from JSON")
    search.add_argument("input")
    search.add_argument("--observe", action="store_true")
    preview = commands.add_parser("preview", help="Preview a staged policy on a draft snapshot")
    preview.add_argument("input")
    for name in ("ingest", "stage", "publish", "rollback", "operate"):
        edit = commands.add_parser(name, help="Apply a versioned JSON change")
        edit.add_argument("input")
        edit.add_argument("--key", required=True, help="Retry key, unique per actor")
    responses = commands.add_parser("feedback", help="Record feedback on a visible result")
    responses.add_argument("input")
    metrics = commands.add_parser("measurements", help="Read indicators for a released version")
    metrics.add_argument("generation", type=int)
    changes = commands.add_parser("deltas", help="Page through staged change metadata")
    changes.add_argument("--after", type=int, default=0)
    changes.add_argument("--ceiling", type=int)
    changes.add_argument("--limit", type=int, default=25)
    events = commands.add_parser("audit", help="Read the mutation trail")
    events.add_argument("--after", type=int, default=0)
    handover_stats = commands.add_parser("handover-stats", help="Read current old/new return-rate change")
    handover_receipts = commands.add_parser("handover-receipts", help="List return receipts, optionally for one version")
    handover_receipts.add_argument("--version", help="old or new (also accepts 旧版/新版)")
    handover_receipts.add_argument("--limit", type=int, default=200)
    handover_receipt = commands.add_parser("handover-receipt", help="Record one return receipt from JSON input")
    handover_receipt.add_argument("input")
    handover_retrievals = commands.add_parser("handover-retrievals", help="Record guidance retrieval events from JSON input")
    handover_retrievals.add_argument("input")
    handover_sheet = commands.add_parser("handover-sheet", help="Sign a handover sheet from JSON input; --key is the retry number")
    handover_sheet.add_argument("input")
    handover_sheet.add_argument("--key", required=True, help="Retry key, unique per actor and request content")
    commands.add_parser("handover-seed", help="Seed the switch-day story counts (old 1601/1, new 1600/1)")
    commands.add_parser("handover-story", help="Run and verify the full night-shift handover story")
    serve = commands.add_parser("serve", help="Start the standard-library HTTP service")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", default=8000, type=int)
    serve.add_argument("--seed", action="store_true")
    return root
