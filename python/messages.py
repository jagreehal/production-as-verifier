"""The production request path: the reference the Rust port must match.

Each step returns its checkpoint: the exact bytes the next step, or the
customer, would see. A step can return several pieces (the prompt has three).
"""

import json

from autotel import span

MODELS = {"claude-big": 1_000_000, "claude-small": 200_000}


def validate(req: dict) -> str:
    limit = MODELS.get(req.get("model"))
    if limit is None:
        return "error:unknown_model"
    if req.get("context_tokens", 0) > limit:
        return "error:context_too_long"
    return "ok"


def resolve(req: dict) -> str:
    return json.dumps({"max_tokens": req.get("max_tokens", 4096), "thinking": bool(req.get("thinking", False))})


def build_prompt(req: dict) -> list[str]:
    messages = "\n\n".join(f"{m['role']}: {m['content']}" for m in req.get("messages", []))
    return [req.get("system", ""), json.dumps(req.get("tools", [])), messages]


def parse_output(model_output: dict) -> str:
    blocks = []
    if "text" in model_output:
        blocks.append({"type": "text", "text": model_output["text"]})
    for call in model_output.get("tool_calls", []):
        blocks.append({"type": "tool_use", "name": call["name"], "input": call["input"]})
    return json.dumps(blocks)


def usage(prompt: list[str], output: str, req: dict) -> str:
    return json.dumps(
        {
            "input_tokens": sum(len(p.encode()) for p in prompt) // 4,
            "output_tokens": len(output.encode()) // 4,
            "cache_read_input_tokens": req.get("cache_read_tokens", 0),
        }
    )


def run(req: dict, model_output: dict) -> list:
    """Checkpoints in order, as [step, [pieces]]. A rejected request stops at validate."""
    with span("messages.validate"):
        verdict = validate(req)
    if verdict != "ok":
        return [["validate", [verdict]]]
    with span("messages.resolve"):
        settings = resolve(req)
    with span("messages.build_prompt"):
        prompt = build_prompt(req)
    with span("messages.parse_output"):
        output = parse_output(model_output)
    return [
        ["validate", [verdict]],
        ["resolve", [settings]],
        ["build_prompt", prompt],
        ["parse_output", [output]],
        ["usage", [usage(prompt, output, req)]],
    ]
