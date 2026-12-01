# Production as a verifier for AI coding agents

Anthropic's Rust port of its Messages API passed about 98% of its tests, yet only
about a quarter of production inputs matched the Python service it replaced.
Claude wrote the port's core in a week. Proving it behaved like the original
took the rest of the project.

Anthropic closed that gap by turning the existing service into the verifier
([Migrating our Messages API to Rust](https://www.anthropic.com/research/migrating-api-to-rust)).
They shadowed live traffic, compared every step of each request, and recorded
the shape of each difference, so agents could investigate without reading a
customer's request.

This repo recreates that approach at toy scale with Python, Rust, OpenTelemetry
and [autotel](https://crates.io/crates/autotel). Across four builds, parity on
300 synthetic requests rises from 17.7% to 100%. The percentage stays at 17.7%
across the first three builds, despite two rounds of bug fixes. The
fingerprints in the telemetry show why.

```mermaid
xychart-beta
    title "Share of requests where Rust matches Python"
    x-axis "Rust build" ["0.1.0", "0.2.0", "0.3.0", "0.4.0"]
    y-axis "Match %" 0 --> 100
    line [17.7, 17.7, 17.7, 100]
```

## Contents

1. [The setup](#the-setup)
2. [Designing the signal](#designing-the-signal)
3. [The loops](#the-loops)
4. [Run it](#run-it)
5. [Walkthrough: four builds to parity](#walkthrough-four-builds-to-parity)
6. [Hand it to Claude](#hand-it-to-claude)
7. [Lessons](#lessons)
8. [What the demo simplifies](#what-the-demo-simplifies)

## The setup

A Python "Messages API" (`python/messages.py`) plays the production service.
A Rust port (`rust/src/lib.rs`) runs as a shadow on the same requests.
`traffic.py` sends synthetic requests through the Python service. Each request
walks five steps:

```text
validate → resolve settings → build prompt [system, tools, messages] → parse output → usage
```

The port carries six bugs a first port tends to have. Three come from
`serde_json`'s defaults alone: compact separators, sorted keys, and raw UTF-8
where Python writes `\ud83d\ude00`. The other three are a hard-coded token
limit, a `.trim()` on the system prompt, and a missing usage field. You could
hunt for them by reading the code. The demo shows how telemetry finds them
for you.

```mermaid
flowchart LR
    T[traffic.py] --> P[Python API<br/>messages.py]
    P --> M[model<br/>runs once]
    M --> P
    P --> B[billing.charge<br/>once]
    P -- request, model output,<br/>Python checkpoints<br/>+ traceparent --> R[Rust shadow<br/>shadow.rs]
    P -- Python spans --> C[autotel-devtools<br/>OTLP receiver + UI]
    R -- parity.shadow span<br/>+ parity.diff event --> C
    C -- query API --> REP[report.py<br/>by build and fingerprint]
```

Two rules from the post shape this picture:

- **The model runs once.** Claude can answer the same prompt two ways, so a
  second model call would bury real bugs in noise. Python replays its model
  output to Rust, and any difference you see belongs to the port.
- **The customer pays once.** Only Python reaches `billing.charge`. The shadow
  has no path to billing, rate limits or the response.

The `traceparent` header puts Python's spans and the Rust `parity.shadow` span
in one trace, so an OTLP backend shows each request next to its parity verdict.

### Why byte-level parity

Most API clients ignore JSON whitespace and key order. When serialized JSON
becomes part of an LLM prompt, those differences can change tokenization and
the model's reply without raising an error. The demo therefore requires
byte-for-byte equality at every checkpoint, the same bar the post set.

## Designing the signal

A bare "responses differ" leaves an agent guessing. The post recorded the
shape of each difference instead, and this demo records the same three things.

**Checkpoints.** Both versions return the exact bytes each step produces, piece
by piece. The first step that differs tells you where in the code to look.

**Fingerprint.** Rust finds the first differing byte and compares lengths. Here
is a real record from build 0.3.0, for a request whose only tool holds an emoji:

```text
step:        build_prompt      ← where in the code
piece:       1                 ← where in the prompt (tools)
first_diff:  55                ← fingerprint
python_len:  166               ← fingerprint
rust_len:    158               ← fingerprint
fingerprint: build_prompt/1@55 Δ-8
```

A bug tends to leave the same fingerprint on every request it touches, so a
count by fingerprint gives you a ranked list of mismatches to work through.
One bug can leave several fingerprints when its position or size varies, and
the walkthrough shows two cases.

**Privacy.** The shadow receives the request, as the post's Rust service did,
because it has to run it. It runs the diff in memory and exports only
positions, lengths and selected request metadata (model, has tools, thinking
on) as span attributes and a `parity.diff` span event. A unit test checks that
a card number in the input never reaches the record.

## The loops

```mermaid
flowchart TB
    SIG[[Signal: checkpoint, fingerprint, request metadata]] --> G
    subgraph inner [Inner loop, agent, seconds]
        G[guess a request<br/>from the fingerprint] --> CK[check.py runs<br/>both versions]
        CK -- match: wrong guess --> G
        CK -- same diff: reproduced --> TEST[failing regression test<br/>in parity.rs]
        TEST --> E[fix Rust, confirm the<br/>regression test passes]
        E --> REC[record newly<br/>exposed differences]
    end
    REC --> H{{Human review<br/>correctness, design,<br/>side effects}}
    H -- changes requested --> G
    subgraph outer [Outer loop, shadow traffic, minutes]
        V[bump version,<br/>restart shadow] --> TR[replay traffic]
        TR --> RP[report: fingerprint gone?]
    end
    H -- approved --> V
    RP -- still there --> G
    RP -- gone --> MEM[(Memory loop:<br/>regression tests,<br/>CLAUDE.md rules)]
    MEM -- next fingerprint --> SIG
```

| Loop | Tool | Speed | What it catches |
| --- | --- | --- | --- |
| Inner | `check.py` | under a second | Whether a guess reproduces the fingerprint, and whether an edit fixes it. You wrote the request, so it shows both texts. |
| Review | a pull request | your call | What a verifier can't judge: whether the fix is the right one. The post's engineers turned down a fix that matched the bytes and would have been thrown away before launch. |
| Outer | `traffic.py` + `report.py` | about a minute | Whether the fingerprint left the new build on shadowed traffic, and what the fix uncovered. |
| Memory | `rust/tests/parity.rs` + `CLAUDE.md` | persists | The same mistake twice. Each fix leaves a regression test and, when a reviewer corrects an agent, a rule. |

The demo runs on one machine, so the review step is yours to perform. Read the
diff before you start the outer loop.

## Run it

You need Node.js with npm, `uv` and `cargo`. Open three terminals.

```sh
# 1. The backend: autotel-devtools, an OTLP receiver with a web UI on :4318
npx autotel-devtools@31.11.6

# 2. The Rust shadow
cd rust && OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:4318 cargo run --bin shadow

# 3. Synthetic traffic through the Python service, then the report
cd python && uv run traffic.py 300
uv run report.py
```

Each `traffic.py` call is a run with its own ID (`r1`, `r2`, …). Python and the
shadow both tag their spans with `parity.run_id`, and `traffic.py` records how
many requests it sent. The shadow reads its build from `rust/Cargo.toml`
through `autotel::config!()`. To test a fix, bump the version, restart
terminal 2, and run terminal 3 again. The report lists every run, so you see
builds side by side. `uv run report.py --reset` empties devtools and the run
history.

### Missing telemetry fails the run

A report that only counted the verdicts it found would show 100% parity if the
shadow crashed after 250 requests and all 250 matched. `report.py` compares
the verdicts it finds with the count `traffic.py` recorded. It waits up to 30
seconds for the newest run to arrive, then marks a short run incomplete and
exits 1. Here is a real run sent with the shadow stopped:

```text
run r5, build unknown: 0/50 verdicts, no verdicts
  INCOMPLETE: 50 verdicts missing (0.0% coverage)
  billing: 50/50 requests charged exactly once, by Python
```

Python still served and billed every request, which is what a shadow outage
should look like.

### Look at it in devtools

Open http://localhost:4318. Python exports OTLP protobuf and Rust exports OTLP
JSON, and devtools takes both, so each request shows as one trace:
`POST /v1/messages` with its Python steps and `billing.charge`, then the Rust
`POST /shadow` and `parity.shadow` with the `parity.diff` event on it.

![A request trace in autotel-devtools: the Python steps and billing.charge, then the Rust parity.shadow span with its attributes and its parity.diff event](docs/verdict.png)

The Traces tab takes a query over every attribute the shadow sets. These
return the counts below after one run of build 0.1.0:

| Query | Traces |
| --- | --- |
| `parity.match = false` | 247 |
| `parity.fingerprint = "resolve/0@14 Δ-3"` | 209 |
| `parity.match = false AND service.version = "0.1.0"` | 247 |
| `name = billing.charge AND service = messages-api-rust` | 0 |
| `parity.run_id = "r1"` | 300 |

`report.py` runs the same kind of query through devtools' HTTP API
(`POST /api/query/traces`). You read traces in the UI, the report and an agent
read them through the API, and all three work from one store. Nobody built a
separate diagnostic system for the agent.

## Walkthrough: four builds to parity

These are real runs on the same 300 synthetic requests. Each build addresses
the bugs behind the previous report's fingerprints.

**Build 0.1.0.** Two fingerprints cover every mismatch.

```text
run r1, build 0.1.0: 300/300 verdicts, 17.7% match
    209  resolve/0@14 Δ-3              NEW
     38  validate/0@0 Δ+20             NEW
  billing: 300/300 requests charged exactly once, by Python
```

The billing line checks the post's other rule, a system-wide invariant: each
request holds one `billing.charge` span, and Python recorded it. A span shows
that an instrumented operation ran. In production you would reconcile it with
the payment system before calling it proof of a single charge.

`resolve/0@14 Δ-3` hits 209 requests at byte 14 of the settings, three bytes
short. You reproduce it in one call:

```sh
$ uv run check.py '{"model":"claude-small","system":"hi\n","messages":[]}'
diff  resolve/0@14 Δ-3  (python 39 bytes, rust 36 bytes)
python …'{"max_tokens": 4096, "thinking": f'…
rust   …'{"max_tokens":4096,"thinking":fals'…
```

Python's `json.dumps` writes `", "` and `": "`, and Rust writes `,` and `:`.
The `validate/0@0 Δ+20` record says Rust rejected requests Python accepted:
the port reads the 1M-token model's limit as 200K.

Each run prints the same billing line, so the blocks below leave it out.

**Build 0.2.0.** Both fixes land, and the match rate stays at 17.7%.

```text
run r2, build 0.2.0: 300/300 verdicts, 17.7% match
     93  build_prompt/0@15 Δ-2         NEW
     80  build_prompt/0@33 Δ-1         NEW
     27  parse_output/0@4 Δ+0          NEW
     25  build_prompt/1@3 Δ-8          NEW
     14  build_prompt/1@3 Δ+0          NEW
      8  parse_output/0@4 Δ-8          NEW
```

An agent that saw only the percentage could conclude its fixes failed. The
fingerprints show the fixes worked: the first two bugs sat early in the
request path and hid six fingerprints behind them. `build_prompt/0` with a
negative gap at the end of the system prompt points to a `.trim()`. `Δ+0`
means same length, different bytes, and here `serde_json` sorted the keys.

**Build 0.3.0.** The rate holds at 17.7% while one more layer surfaces.

```text
run r3, build 0.3.0: 300/300 verdicts, 17.7% match
     88  usage/0@40 Δ-30               NEW
     51  parse_output/0@32 Δ-8         NEW
     43  build_prompt/1@55 Δ-8         NEW
     36  build_prompt/1@227 Δ-8        NEW
     29  usage/0@40 Δ-33               NEW
```

Three fingerprints share `Δ-8` at different offsets. An emoji takes 4 bytes in
UTF-8 and 12 as `\ud83d\udc4d`, wherever it falls in the prompt, so one bug
leaves three fingerprints. The two `usage` records come from one missing
field, `cache_read_input_tokens`, whose value sets the length gap.

**Build 0.4.0.**

```text
run r4, build 0.4.0: 300/300 verdicts, 100.0% match
```

Side by side, the percentage and the fingerprints tell different stories:

| Build | Match | Distinct fingerprints |
| --- | --- | --- |
| 0.1.0 | 17.7% | 2 |
| 0.2.0 | 17.7% | 6 |
| 0.3.0 | 17.7% | 5 |
| 0.4.0 | 100% | 0 |

The percentage reports the outcome. The fingerprints tell you where to look next.

All 300 synthetic requests match. The six fixes and their regression tests
live in `solution.patch`:

```sh
git apply solution.patch    # or: patch -p1 < solution.patch
```

## Hand it to Claude

The report has a `--json` mode for agents. Give Claude Code this prompt from
the repo root:

```text
Read CLAUDE.md.

Run `uv run report.py --json` in python/ and investigate the most
frequent fingerprint in the newest build.

1. Form a hypothesis from the fingerprint and the source.
2. Write a synthetic request that reproduces the mismatch with check.py.
3. Add a regression test to rust/tests/parity.rs that fails before the fix.
4. Fix the Rust without touching the Python reference.
5. Confirm the regression test passes and check.py no longer reports the
   original mismatch. Note any newly exposed differences without fixing them.
6. Bump the version in rust/Cargo.toml and stop for my review.
7. After I approve, rerun the shadow traffic and report whether the
   fingerprint is gone and which mismatches remain.

Do not modify the verifier, weaken a comparison, remove or weaken an existing
regression test, or change the reference implementation to reach parity.
```

The last line keeps the verifier independent of the code under repair.
Without it, an agent can make the checks pass without correcting the
behaviour underneath. `CLAUDE.md` repeats the rule. In a real codebase you
would also enforce it with sandbox permissions, CI checks and code owners.

### Complexity can only go down

Parity checks what the Rust does. It can't see how the fix is written, and an
agent chasing byte equality can hand-roll a JSON serializer where a `serde` formatter would
do, and every comparison still passes. The repo runs
[AutoRatchet](https://github.com/jagreehal/autoratchet) on `rust/src` and
`python`, so a fix also has to leave each function no more complex than it was:

- `.claude/settings.json` hooks check each file Claude edits, and every changed
  file before Claude hands back. A regression goes back to Claude as the hook's
  error, while the code is still open.
- `.github/workflows/autoratchet.yml` runs the same check on pull requests.
- `.claude/skills/autoratchet-rust` tells Claude what each Rust construct
  costs before it writes any.

The six fixes in `solution.patch` pass. A hand-rolled serializer does not:

```text
Complexity regressions detected:

rust/src/lib.rs
  py_json (new function)
    cyclomatic: 12 (maximum for new code: 10)
    cognitive: 24 (maximum for new code: 15)

Quality gate failed.
```

Both checks compare with the base commit, so code that is already complex
isn't graded, only made worse. The hooks need `npm install` at the repo root
and `jq`. They also block new override comments: an agent may not approve its
own exception.

## Lessons

**Verification is the bottleneck.** The port is the quick part. Knowing it
matches took the shadow, the fingerprints and four builds.

**The signal's quality decides what a loop can do.** The percentage showed how
far the port was from parity, but it couldn't tell you whether a fix had
worked. Step, offset and length gap told you where to look each time.

**Expect layers.** A common bug early in the path hides the rest, and a new
regression early in the path can hide an old fingerprint the same way. Use
fingerprints to guide the investigation, regression tests to confirm each fix,
and the overall match rate to measure progress.

**Count the evidence.** A verdict that never arrived is missing evidence, and
a report that skips it can show 100% on a run where the shadow fell over.
Record what you sent and compare.

**Check how, as well as what.** Parity proves the behaviour matches. It says
nothing about the code that got there, so a second, independent check keeps
the agent's fixes as simple as the code they replace.

**Watch for Δ+0.** Same length, different bytes. Key order and similar bugs
slip past any check that compares sizes or counts.

**Observability is an interface for agents.** You usually design telemetry so
engineers can see what their software does. Here the same span events give a
coding agent enough to reproduce a bug, propose a fix and verify it worked,
without access to a customer's text.

You can apply this to any service you instrument. If an engineer has to read
customer data, correlate logs by hand or ask a colleague to explain a failure,
an agent hits the same wall. The telemetry you design for engineers can also
give agents the evidence they need to investigate and verify changes.

**One store for people and agents.** You investigate in the devtools UI. The
report and Claude query the same traces through its API. You keep one
telemetry pipeline, and you and the agent argue from the same evidence.

## What the demo simplifies

- Traffic comes from a few templates, so fingerprints repeat. Real traffic
  spreads one bug across more offsets.
- `traffic.py` shadows with a blocking call. A production API would shadow off
  the request path.
- Each request records only its first difference, as in the post.
- Devtools holds telemetry in memory by default. Restarting it loses earlier
  runs, and the report then marks them incomplete. Run `report.py --reset`
  after a restart.
- 100% here means 100% of 300 synthetic requests. A real migration keeps the
  shadow running, because new traffic finds new cases.

## Files

| Path | Role |
| --- | --- |
| `python/messages.py` | The reference request path |
| `python/traffic.py` | Sends synthetic traffic through Python and shadows it to Rust |
| `python/check.py` | Inner loop: one request through both versions |
| `python/report.py` | The parity report, read from devtools' query API |
| `rust/src/lib.rs` | The port, with the checkpoint diff and fingerprint |
| `rust/src/bin/shadow.rs` | axum shadow that exports `parity.diff` events |
| `rust/src/bin/check.rs` | Rust half of the inner loop |
| `CLAUDE.md` | Rules for agents working the loops |
| `solution.patch` | The six fixes and their regression tests |
| `.claude/` | AutoRatchet hooks and Rust skill for Claude Code |
| `.github/workflows/autoratchet.yml` | The complexity ratchet on pull requests |
| `docs/verdict.png` | The devtools screenshot above |
