"""Production traffic: the Python API serves each request, then shadows it to Rust.

    uv run traffic.py [count]

The model runs once, here. Its output is replayed to Rust, so a difference is a
bug in the port, never the model saying something else the second time.
"""

import json
import pathlib
import random
import sys
import urllib.request

from autotel import init, inject_trace_context, span, trace

from messages import run

SHADOW = "http://127.0.0.1:3000/shadow"
RUNS = pathlib.Path(__file__).parent / "runs.jsonl"

SYSTEMS = ["You are a helpful assistant.", "You are a support agent for Acme.\n", "Answer briefly.\n\n"]
WEATHER = {
    "name": "get_weather",
    "description": "Get the weather for a city",
    "input_schema": {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]},
}
REACT = {
    "name": "react",
    "description": "Add a reaction like 👍 to the message",
    "input_schema": {"type": "object", "properties": {"emoji": {"type": "string"}}},
}
TOOLSETS = [[], [], [WEATHER], [REACT], [WEATHER, REACT]]
OUTPUTS = [
    {"text": "The answer is 42."},
    {"text": "Sure 😀 here you go."},
    {"text": "Checking.", "tool_calls": [{"name": "get_weather", "input": {"units": "c", "city": "Paris"}}]},
]


def fake_request(rng: random.Random) -> dict:
    return {
        "model": rng.choice(["claude-small", "claude-small", "claude-big"]),
        "context_tokens": rng.choice([1_000, 150_000, 450_000]),
        "max_tokens": rng.choice([1024, 4096]),
        "thinking": rng.random() < 0.3,
        "cache_read_tokens": rng.choice([0, 0, 2048]),
        "system": rng.choice(SYSTEMS),
        "tools": rng.choice(TOOLSETS),
        "messages": [{"role": "user", "content": "What's the weather in Paris?"}],
    }


@trace(name="POST /v1/messages")
def handle(ctx, run_id: str, req: dict, model_output: dict) -> None:
    ctx.set_attribute("request.model", req["model"])
    ctx.set_attribute("parity.run_id", run_id)
    checkpoints = run(req, model_output)
    with span("billing.charge"):
        pass  # the one and only charge; the shadow must never reach billing
    shadow(run_id, req, model_output, checkpoints)


def shadow(run_id: str, req: dict, model_output: dict, checkpoints: list) -> None:
    body = {"run_id": run_id, "request": req, "model_output": model_output, "checkpoints": checkpoints}
    body = json.dumps(body).encode()
    headers = {"content-type": "application/json", **inject_trace_context()}
    try:
        # shortcut: a blocking call; a real API would shadow off the request path.
        urllib.request.urlopen(urllib.request.Request(SHADOW, body, headers), timeout=2).close()
    except OSError as err:
        print(f"shadow unavailable: {err}", file=sys.stderr)  # the customer never notices


if __name__ == "__main__":
    init(service="messages-api-python")
    rng = random.Random(7)
    count = int(sys.argv[1]) if len(sys.argv) > 1 else 300
    run_id = f"r{len(RUNS.read_text().splitlines()) + 1 if RUNS.exists() else 1}"
    for _ in range(count):
        handle(run_id, fake_request(rng), rng.choice(OUTPUTS))
    # The report compares this count with the verdicts it finds, so lost telemetry shows up.
    with RUNS.open("a") as f:
        f.write(json.dumps({"run_id": run_id, "sent": count}) + "\n")
    print(f"run {run_id}: sent {count} requests. Next: uv run report.py")
