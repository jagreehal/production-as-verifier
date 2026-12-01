"""Inner loop: run one request you wrote through both versions, in under a second.

    uv run check.py '{"model": "claude-small", "system": "hi\\n"}' ['{"text": "ok"}']

You wrote the request, so unlike the production record this shows both texts.
"""

import json
import pathlib
import subprocess
import sys

from messages import run

RUST = pathlib.Path(__file__).parent.parent / "rust" / "Cargo.toml"


def check(req: dict, model_output: dict) -> dict:
    python = run(req, model_output)
    body = json.dumps({"request": req, "model_output": model_output, "checkpoints": python})
    cmd = ["cargo", "run", "-q", "--manifest-path", str(RUST), "--bin", "check"]
    result = json.loads(subprocess.run(cmd, input=body, capture_output=True, text=True, check=True).stdout)
    result["python"] = python
    return result


def window(text: str, at: int) -> str:
    raw = text.encode()
    return raw[max(0, at - 20) : at + 20].decode(errors="replace")


if __name__ == "__main__":
    req = json.loads(sys.argv[1])
    model_output = json.loads(sys.argv[2]) if len(sys.argv) > 2 else {"text": "ok"}
    out = check(req, model_output)
    if out["match"]:
        print("match")
        sys.exit(0)
    d = out["diff"]
    print(f"diff  {d['fingerprint']}  (python {d['python_len']} bytes, rust {d['rust_len']} bytes)")
    steps = {s: p for s, p in out["python"]}, {s: p for s, p in out["rust"]}
    for label, by_step in zip(("python", "rust  "), steps):
        pieces = by_step.get(d["step"], [])
        text = pieces[d["piece"]] if d["piece"] < len(pieces) else ""
        print(f"{label} …{window(text, d['first_diff'])!r}…")
    sys.exit(1)
