"""The parity report, read from autotel-devtools' query API.

    uv run report.py [--json]
    uv run report.py --reset     # empty devtools and forget earlier runs

For each run `traffic.py` recorded, it asks devtools for the run's traces and
checks three things: how many requests got a parity verdict from the shadow,
how many of those matched (grouped by fingerprint), and whether each request
was billed exactly once, by Python. A verdict that never arrives counts against
the run, so missing telemetry can't pass for parity.

It waits up to 30 seconds for the newest run's telemetry, and exits 1 if that
run is still incomplete.
"""

import collections
import json
import os
import pathlib
import sys
import time
import urllib.request

DEVTOOLS = os.environ.get("DEVTOOLS_URL", "http://127.0.0.1:4318")
RUNS = pathlib.Path(__file__).parent / "runs.jsonl"
WAIT_SECONDS = 30


def call(method: str, path: str, body: dict | None = None) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f"{DEVTOOLS}{path}", data, {"content-type": "application/json"}, method=method)
    with urllib.request.urlopen(req) as res:
        return json.load(res)


def traces(query: str):
    cursor = None
    while True:
        page = call("POST", "/api/query/traces", {"query": query, "limit": 500, **({"cursor": cursor} if cursor else {})})
        yield from page["traces"]
        cursor = page.get("nextCursor")
        if not cursor:
            return


def evidence(run_id: str) -> list[dict]:
    """One row per request trace in the run: its verdict, if any, and its charges."""
    rows = []
    for trace in traces(f'parity.run_id = "{run_id}"'):
        spans = trace["spans"]
        shadow = next((s for s in spans if s["name"] == "parity.shadow"), None)
        a = shadow["attributes"] if shadow else {}
        diff = next((e["attributes"] for e in shadow["events"] if e["name"] == "parity.diff"), {}) if shadow else {}
        charges = collections.Counter(s["attributes"].get("service.name") for s in spans if s["name"] == "billing.charge")
        rows.append(
            {
                "trace_id": trace["traceId"],
                "verdict": shadow is not None,
                "version": a.get("service.version"),
                "match": a.get("parity.match"),
                "charges": dict(charges),
                **diff,
            }
        )
    return rows


def summarize(run: dict, rows: list[dict], seen: set) -> dict:
    verdicts = [r for r in rows if r["verdict"]]
    groups = collections.Counter(r["fingerprint"] for r in verdicts if not r["match"])
    matched = sum(1 for r in verdicts if r["match"])
    sent = run["sent"]
    return {
        "run_id": run["run_id"],
        "build": ", ".join(sorted({r["version"] for r in verdicts})) or "unknown",
        "sent": sent,
        "verdicts": len(verdicts),
        "missing": sent - len(verdicts),
        "coverage": round(len(verdicts) / sent, 3),
        "complete": len(verdicts) == sent,
        "match_rate": round(matched / len(verdicts), 3) if verdicts else None,
        "fingerprints": [
            {"fingerprint": fp, "count": n, "new": fp not in seen, "example_trace": next(r["trace_id"] for r in verdicts if r.get("fingerprint") == fp)}
            for fp, n in groups.most_common()
        ],
        "billed_once_by_python": sum(1 for r in rows if r["charges"] == {"messages-api-python": 1}),
    }


def report() -> list[dict]:
    runs = [json.loads(line) for line in RUNS.read_text().splitlines()] if RUNS.exists() else []
    if not runs:
        sys.exit("no runs recorded yet: run traffic.py first")
    deadline = time.monotonic() + WAIT_SECONDS
    latest = runs[-1]
    rows = evidence(latest["run_id"])
    # Telemetry arrives in batches; give the newest run time to land before judging it.
    while sum(r["verdict"] for r in rows) < latest["sent"] and time.monotonic() < deadline:
        time.sleep(1)
        rows = evidence(latest["run_id"])
    out, seen = [], set()
    for run in runs:
        s = summarize(run, rows if run is latest else evidence(run["run_id"]), seen)
        seen |= {g["fingerprint"] for g in s["fingerprints"]}
        out.append(s)
    return out


def show(s: dict) -> None:
    rate = f"{s['match_rate']:.1%} match" if s["match_rate"] is not None else "no verdicts"
    print(f"\nrun {s['run_id']}, build {s['build']}: {s['verdicts']}/{s['sent']} verdicts, {rate}")
    if not s["complete"]:
        print(f"  INCOMPLETE: {s['missing']} verdicts missing ({s['coverage']:.1%} coverage)")
    for g in s["fingerprints"]:
        print(f"  {g['count']:>5}  {g['fingerprint']:<28}{'  NEW' if g['new'] else ''}")
    print(f"  billing: {s['billed_once_by_python']}/{s['sent']} requests charged exactly once, by Python")


if __name__ == "__main__":
    if "--reset" in sys.argv:
        call("DELETE", "/v1/traces")
        RUNS.unlink(missing_ok=True)
        print("devtools emptied, run history cleared")
        sys.exit(0)
    result = report()
    if "--json" in sys.argv:
        print(json.dumps(result, indent=2))
    else:
        for s in result:
            show(s)
    sys.exit(0 if result[-1]["complete"] else 1)
