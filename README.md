# legacy-hands

A computer-use agent that learns a task by driving a legacy, server-rendered bank app with an LLM, saves what it learned as a versioned capability, and replays that capability later with no model involved. Built for interface.ai's take-home assignment.

## The problem

The assignment's premise is the actual problem a lot of enterprise automation runs into: the systems that most need automating are the old ones. No IDs on elements, no API, full page reloads, a native `confirm()` dialog that blocks the page, an iframe for transaction history. You can't just hit an endpoint. Something has to look at the screen, figure out what to click, and do it the same way a person would.

The naive version of that (point an LLM at a browser and let it decide every click, every time) is slow, non-deterministic, and burns a model call for an action you already know how to do. I wanted a system that uses an LLM to figure something out once, then does it the same way every time after that without needing the model again.

## My approach

Two pieces, kept deliberately separate:

- `app/` is the target. A plain Express/EJS bank teller app, made old-school on purpose (no `id`/`data-testid` attributes, table layouts, a 4 minute idle session timeout).
- `agent/` is the actual deliverable. A Python/Playwright system that watches the app's accessibility tree, decides what to do, and records what it did as a graph of nodes and edges, saved as a JSON file under `agent/artifacts/`.

The interesting decision is the split between discovery and replay. Discovery is the only place an LLM runs. It picks from a live, indexed list of candidate elements each turn rather than inventing free text to click on, so it can't hallucinate a target that doesn't exist on the page. Once a run succeeds, `GraphRecorder` turns that run into an artifact: a chain of nodes, each with an `Edge` describing how to find the next element and what page state should result. Replay walks that chain with zero LLM calls. Target resolution is rebuilt straight into a Playwright locator, no candidate list, no model picking from it.

The honest tradeoff: an artifact is only as good as the path it recorded. If a node's own edge doesn't match what Replay actually sees, Replay checks the current page against a shared taxonomy (`agent/artifacts/_taxonomy.json`) before giving up, which catches known business outcomes like "permission denied" or "FD amount below the minimum" even on a page the original recording never walked through. A genuinely new failure it falls through to a hard failure with the app's own error text attached, rather than guessing.

A second decision worth naming: risky actions ("Confirm", "Approve") are blocked by default and need an explicit `--allow-risky` flag. A separate category, actions the agent has no way to perform at all (verifying an ID document against a person), has no flag and escalates every single run. Those are different kinds of "can't", and I didn't want one flag pretending to cover both.

## How it works

```
Discovery (LLM in the loop)
  Perceiver -> GuardrailFilter -> Decider (LLM) -> LocatorResolver -> Actuator -> OutcomeMatcher
  -> GraphRecorder writes agent/artifacts/<capability>/v<N>.json

Replay (no LLM, ever)
  load artifact -> walk recorded nodes -> LocatorResolver rebuilds each target directly
  -> on mismatch, check the shared taxonomy before failing
  -> risky/human-only step hit -> pause and wait for a human
```

1. Discovery runs a goal in plain English against the live app. The Decider (an LLM) picks the next action from whatever Perceiver actually found on the page.
2. `GraphRecorder` converts a successful run into a capability artifact: a straight chain of nodes, each one carrying how to find the next element and what the resulting page should look like.
3. Replay loads that artifact and walks it with a different input (a different account number, say). No model call anywhere in this path.
4. If a step is flagged risky, or the agent genuinely can't do it (ID verification), the run pauses and hands control to a human, either a terminal prompt or a button in the browser console, depending on how it was started.

## Tech stack

- **Target app** (`app/`): Node 20, Express, EJS views, Postgres via `pg` and `connect-pg-simple` for sessions, `bcrypt` for passwords.
- **Agent** (`agent/`): Python 3.12, Playwright for browser control, Pydantic for the artifact schema, FastAPI + Uvicorn for the console service, `uv` for dependency management.
- **LLM providers**: Ollama (local), Google Gemini, OpenRouter. Pluggable, pick one.
- **Observability**: structured JSONL logs to `evidence/runs/`, with an optional Grafana + Loki layer (`docker-compose.yml`, `--profile observability`) on top.

## Clone and setup

Prerequisites: Docker (for the bank app + Postgres), Python 3.12+ with [`uv`](https://docs.astral.sh/uv/), and an LLM provider of your choice.

```
git clone git@github.com:ShauryaMathur/legacy-hands.git
cd legacy-hands
```

**1. Bring up the target app and its database:**
```
docker compose up --build -d
```
Runs at `http://localhost:3000`. Schema and seed data are created automatically on first boot.

**2. Install the agent:**
```
cd agent
uv sync
uv run playwright install chromium
```

**3. Pick an LLM provider.** Set one of these in `agent/.env` (there's an `agent/.env.example` to copy, though as shipped it only lists `GEMINI_API_KEY`, see the TODO below):

| Env var | Provider | Notes |
|---|---|---|
| `GEMINI_API_KEY` | Google Gemini | Free tier has a tight daily quota. |
| `OPENROUTER_API_KEY` | OpenRouter | Used for `openai/gpt-oss-20b` in testing. |
| *(none)* | Ollama | Local, needs `ollama pull qwen2.5:7b-instruct` first, no key. |

Replay never calls an LLM, so you don't need any of this just to run a saved capability.

**4. Run discovery, record, or replay** (from `agent/`):
```
uv run python scripts/discovery_run.py --provider openrouter
uv run python scripts/record_fd_open.py --provider openrouter
uv run python scripts/replay_fd_open.py --account-number 100200300007 --principal 75000 --tenure 24
```

**5. Optional: the agent console** (a chat page on the bank app at `/agent-console`). Run on the host, not in Docker, since headed Playwright needs a real display:
```
cd agent
uv run uvicorn service.app:app --port 8000
```
This path hardcodes OpenRouter (`agent/service/app.py`), so you need `OPENROUTER_API_KEY` set for it specifically, even if you used a different provider for the CLI scripts.

**6. Optional: Grafana + Loki** for browsing the same logs visually:
```
docker compose --profile observability up -d
```
Grafana at `http://localhost:3001`, no login needed.

TODO (mine to fill in): `agent/.env.example` only documents `GEMINI_API_KEY`, not `OPENROUTER_API_KEY`. Add it so a fresh clone doesn't have to go read the source to find it.

## Folder structure

```
app/                        the target bank app (Node/Express/EJS/Postgres)
  src/
    index.js                entry point, wires up routes, session, error handlers
    config.js                business rules as named constants (FD minimum, allowed roles, etc.)
    db/                      schema.sql, migrate.js, seed.js, pool.js
    lib/                     fdOperations.js, newAccountOperations.js (server-side validation)
    middleware/auth.js       session/role gating
    routes/                  one file per feature (auth, accounts, fd, approvals, agent_console, ...)
    views/                   EJS templates, plus views/partials/agent_widget.ejs (the floating chat bubble)
  Dockerfile

agent/                       the automation system (Python)
  discovery_agent/          the actual pipeline: perceiver, actuator, orchestrator, replay_orchestrator,
                              guardrail, escalation, graph_recorder, router, policy, taxonomy, schemas
  discovery_agent/llm/      provider implementations (ollama, gemini, openrouter)
  service/app.py            FastAPI service behind the agent console
  scripts/                   runnable entry points, in build order (hardcoded -> discovery -> record -> replay)
  artifacts/                 recorded capabilities as versioned JSON (v1.json, v2.json, ...)
  pyproject.toml

evidence/                    redacted run logs (evidence/runs/*.jsonl) and sample screenshots
grafana/                     optional dashboard + datasource provisioning for the observability profile
docker-compose.yml           bank-app + postgres, plus an optional observability profile
REPORT.md                    the full design write-up: architecture, schema, determinism, safety, cuts
bank-app-plan.md, discovery-agent-plan.md, agent-console-plan.md, observability-plan.md
                              planning docs for each piece, written before building it
```

## Example

Replaying a saved capability against an account discovery never touched:
```
uv run python scripts/replay_fd_open.py --account-number 100200300007 --principal 75000 --tenure 24
```
Real output from a recorded run (`evidence/replay_success/result.json`):
```json
{
  "inputs": {
    "account_number": "***0007",
    "principal_amount": 75000,
    "tenure_months": 24
  },
  "status": "success",
  "outcome": "success",
  "outputs": {
    "fd_reference_number": "FD000038",
    "maturity_date": "2028-09-21"
  },
  "node_id": "n9_confirm",
  "step": 9
}
```
No LLM call happened anywhere in that path. The account number is redacted in the saved evidence file; it isn't in the live run.

## Limitations and what I would do next

- **No real list output.** `Edge.extract` only pulls fixed `Label | Value` pairs off a page. The FD table and transaction history are both multi-row, multi-column, and don't fit that shape, so `list_active_fixed_deposits` just confirms the rows are visible instead of returning them structured. This bit me once already: an earlier version silently copied `check_account_balance`'s fields onto this capability instead of degrading cleanly, so it looked structured while quietly returning someone else's data. Fixed at the source, but the underlying gap (no schema for list-shaped output) is still open.
- **Multi-tenant support is schema-only.** `tenant_overrides` exists on the artifact so adding a second tenant doesn't need a migration, but nothing resolves it at replay time yet, and there's no second app variant to actually test it against.
- **Redaction is a hand-maintained seed-name list for free text**, not a real PII detector, and screenshots aren't redacted at all. Account numbers and, on one screen, a customer's name appear in cleartext in every screenshot while the text logs next to them are fully redacted.
- **The agent console always logs in as its own service account** (`manager1`), never as the teller actually at the keyboard. A goal that depends on testing a different role's permissions can't be exercised through the console for that reason; you have to go back to the CLI scripts with `--username`.
- **Risky-action classification is a hardcoded list** (`policy.RISKY_ACTIONS`), not derived from anything the app declares about itself. Add a new irreversible action to the bank app and it's unguarded until someone adds it to that list by hand.
- **Desktop app support is design-only.** The plan is to swap Playwright for an OS accessibility API behind the same three interfaces, but nothing's built.
- Next, in order I'd actually do them: real list-shaped output in the artifact schema, then multi-tenant resolution with a second app instance to prove it against, then deriving risky-action lists from something more structured than a Python constant.

## License

TODO: no LICENSE file exists in this repo yet. Add one (or tell me which one) and I'll link it here.
