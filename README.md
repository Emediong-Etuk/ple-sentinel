# PLE-Sentinel

An evidence-first engineering harness for Google's
[Physical-Engineering's Last Exam](https://github.com/google-research/ple). A model does the engineering. Separate,
deterministic code decides whether the result may be called verified.

**Status: no benchmark results yet.** The harness passes its own tests and the official kit's `submission.yaml`, `files`
and `build` stages. It has not completed a live model call, so the kit's smoke and MCP stages, the 29 public dev tasks
and the baseline comparison are all still to do. `artifacts/` does not exist, so this is not yet a valid entry.

## Problem

An agent can deliver a convincing calculation package that breaks a hard limit, uses a superseded document or quotes a
value that is not in its source. PLE's scoring makes this expensive: on its constraint-graded tasks, one broken hard
constraint caps an item at 0.4 however good the rest is
([scoring rules](https://github.com/google-research/ple/blob/main/docs/rules.md)).

## How it works

```
survey files ─> model works, with a ledger ─> gate ──ok──> fresh reviewer ─> gate ─> final message + status
                        ^                       │                 │
                        └──── targeted repair <─┴──── defects <───┘
```

| Part | What it does | Code |
|---|---|---|
| Evidence ledger | Opens each cited source and looks for the quoted text and value. A quote that is not there fails | `sentinel/ledger.py`, `sentinel/documents.py` |
| Revision resolver | Flags superseded files and revision families. A conflict is settled only by a rule quoted from the documents, never by the newest file name | `sentinel/inventory.py`, `sentinel/ledger.py` |
| Calculation engine | Whitelisted expressions with units, and 15 textbook formulas across four disciplines. No `eval`, no model | `sentinel/calc.py`, `sentinel/formulas.py` |
| Table checks | Recompute a formula on every row of the *delivered* CSV or workbook, not of the model's claims | `sentinel/ledger.py` |
| Safety gate | Repeats file checks on the final files and returns `VERIFIED`, `NEEDS REVIEW` or `BLOCKED` | `sentinel/ledger.py` |
| Repair loop | Sends the exact failures back to the same conversation; stops at a limit or when nothing changes | `sentinel/agent.py` |
| Independent review | A new conversation sees only the task, the summary and the files | `sentinel/agent.py` |

The model proposes ledger entries and has no tool that sets a status. The model loop, streaming, retries and context
compaction come from the official `custom-openai` starter (`sentinel/engine.py`, changes noted in its header), and
`taskbridge.py` is the official protocol client.

## What the gate does not prove

- It checks what was registered. A requirement the model never found cannot fail; the reviewer pass exists to reduce
  that risk, not remove it.
- `VERIFIED` means the recorded checks passed. It does not mean the design is right, and it is not an approval. A
  licensed engineer must review the work.
- A check can be written too weakly. The checks are all in the report so that a reader can judge them.
- Scanned drawings have no text layer, so their evidence is "unable to verify" even when the model read them correctly.
- The command filter stops accidents. The boundary is the evaluator's container, which has no network.

## Model

`google-cloud/gemini-4-hydrogen`, set in `submission.yaml`. This is a provisional choice, not a measured one. Any
sponsored model works without code changes.

| Setting | Default | Meaning |
|---|---|---|
| `REASONING_EFFORT` | `high` | Reasoning level |
| `SENTINEL_MAX_REPAIRS` | `3` | Gate repairs before the first review |
| `SENTINEL_REVIEW` | `1` | Independent review on or off |
| `SENTINEL_MAX_MODEL_CALLS` | `300` | Model calls per task |

## Test it in a minute (no key, no Docker)

```bash
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -r requirements.txt pytest pytest-asyncio pytest-xdist
.venv/bin/python -m pytest -q -n 4
```

The tests plant realistic failures (superseded value, wrong unit, violated limit, stale pass, missing member, damaged
file) and run `serve.py` over the real protocol against a scripted model endpoint. They show that the mechanism works,
not how well it scores.

## Run the benchmark

Clone [google-research/ple](https://github.com/google-research/ple) next to this repository, accept the terms of its
[gated dataset](https://huggingface.co/datasets/google/physical-engineerings-last-exam), then, from that clone:

```bash
uv tool install harbor==0.20.0 --with websockets
export HF_TOKEN=<read token> MODEL_PROXY_URL=http://localhost:4000 MODEL_PROXY_KEY=<any long random string>
kit/model_proxy/start.sh &          # Vertex AI; needs VERTEXAI_PROJECT
uv run python -m kit check ../ple-sentinel
uv run python eval/run.py ../ple-sentinel
```

With an OpenRouter account instead of Vertex AI, start `scripts/openrouter_proxy.py` in place of `start.sh`, with
`OPENROUTER_API_KEY` set.

## License

Apache 2.0. `sentinel/engine.py` and `taskbridge.py` are Copyright 2026 Google LLC.
