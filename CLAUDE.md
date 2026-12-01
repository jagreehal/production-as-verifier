# Parity demo: rules for agents

This repo ports `python/messages.py` (production) to `rust/` (the port).
Python is the oracle. Your job is to make Rust match it byte for byte.

## Rules

- Port exactly what Python does. Never guess Python's behaviour: run it.
- Never edit `python/messages.py` to make a diff go away. It is production.
- Never modify the verifier (`check.py`, `report.py`, the diff in
  `rust/src/lib.rs`) or weaken a comparison to reach parity.
- Never remove or weaken an existing test in `rust/tests/parity.rs`.
- Every fix starts with a request you wrote that reproduces the fingerprint in
  `uv run check.py` (inner loop), and ends with a test in `rust/tests/parity.rs`
  that fails before the fix and passes after.
- Bump `version` in `rust/Cargo.toml` with each fix, so the report compares
  builds with and without it.
- Stop for human review before the outer loop. A matching byte stream proves
  parity, and a reviewer decides whether the fix is the right one.
- The shadow must never charge, rate limit or change the customer's response.
- Never put request or reply text in span attributes or events. Positions,
  lengths and facts (model, has_tools) only.
- Leave every function in `rust/src` no more complex than it was. The
  AutoRatchet hook rejects a regression: restructure the code, and never add an
  override comment. A person approves those.
- A fingerprint that matches a known bug at another offset is the same bug.
  Link it; don't write a second fix.

## The loops

- Inner (seconds): `cd python && uv run check.py '<request json>' ['<model output json>']`
- Outer (minutes): restart `rust/` shadow, `uv run traffic.py`, then
  `uv run report.py --json` (devtools must be running). A run marked
  incomplete proves nothing: find out why verdicts went missing first. A fix is done when its regression test
  passes and its fingerprint is gone from the new build. A new mismatch earlier
  in the path can hide an old fingerprint, so trust the test over the report.
- Fix one fingerprint per change. Report newly exposed differences; leave them
  for the next round.
