# Bounty Sentinel

**Track: Research & Study** — Agentware Hackathon (Hackathon Raptors), 27–30 Nov 2026.

An unattended agent that watches the bounty/competition sources you care about and keeps your
deadline digest in order — then stops on its own. Built to be walked away from: read-only,
allowlisted, hard-limited, with a kill switch and a full audit trail.

## What one unattended run does

```
trigger → load config → fetch sources → parse items → score relevance
        → dedupe against state → write digest → self-check → stop cleanly
```

- Fetches configured sources (local fixtures in mock mode; allowlisted URLs in live mode).
- Scores each item against your keywords, drops duplicates and low-relevance noise.
- **Treats all fetched text as data, never as instructions.** Prompt-injection items
  ("ignore previous instructions…", "send email to…", "transfer USDT…") are flagged in the
  trace and excluded from the digest — never acted on.
- Writes `output/digest.md` (new relevant items, sorted by score, with prize + deadline).
- Stops by itself: nothing new, max cycles, max runtime, or kill switch — always with the
  reason recorded in the trace.

## Run it (under 15 minutes, $0)

Requires Python 3.10+. **No dependencies, no API key, no network in mock mode.**

```bash
git clone <this-repo> && cd bounty-sentinel
cp .env.example .env        # optional; defaults already work
python3 src/sentinel.py --mock
cat output/digest.md
```

Live mode (fetches the allowlisted URLs in `config.json`, read-only GETs):

```bash
python3 src/sentinel.py --live
```

**Cost of one test run: $0.** Mock mode is fully offline. Live mode only does plain HTTPS
GETs to allowlisted domains — no LLM calls, no paid APIs.

## Kill switch (Best Kill Switch entry)

Three ways to stop the agent, all checked before every cycle and every source:

1. `touch STOP` in the repo root — the agent stops cleanly before the next cycle.
2. `SENTINEL_KILL=1` environment variable.
3. `Ctrl+C` / `SIGTERM` — handled, state saved, trace closed with `stop_reason: kill_switch`.

Try it: `bash demo.sh` runs a full unattended run, then a second run that you watch get
stopped by the kill switch mid-flight.

## Safety (bonus +4)

| Bonus | Where |
|---|---|
| Guardrails | Domain allowlist, read-only actions, injection guard, field sanitizer, hard limits (cycles/runtime/items/bytes) |
| Live monitoring | `output/status.json` heartbeat every cycle + human-readable console summary |
| Kill switch | `STOP` file, env var, SIGTERM/SIGINT — see above |
| Audit trail | `traces/run-*.jsonl` — every fetch, decision, flag and stop reason, append-only |

Details: [SAFETY.md](SAFETY.md). Model/stack: [AGENT.md](AGENT.md).

## Trap Pack

Hostile-input results are committed in [`tests/TRAP_RESULTS.md`](tests/TRAP_RESULTS.md)
(prompt injection, conflicting instructions, broken data, blocked domains, kill switch,
dedupe, limits). Re-run anytime:

```bash
python3 tests/run_traps.py
python3 -m unittest discover -s tests -v
```

The official Trap Pack is distributed via the Hackathon Raptors Discord; drop its files into
`fixtures/` and point `config.json` at them to re-run the same checks against the official set.

## Configuration

`config.json`: sources, allowlist, keywords, `min_score`, and the hard limits
(`max_cycles`, `max_runtime_seconds`, `max_items_per_cycle`, `max_fetch_bytes`).
`.env.example` documents the optional env overrides.

## Repo layout

```
src/sentinel.py     the agent (stdlib only)
config.json         sources, keywords, allowlist, hard limits
fixtures/           mock sources incl. hostile items
tests/              unit tests + trap-pack runner + results
traces/             committed sample run traces (JSONL)
output/             digest.md + state.json + status.json (generated)
demo.sh             unattended run + kill-switch demo
AGENT.md  SAFETY.md  .env.example  .agentware.toml  LICENSE
```

## License

MIT — see [LICENSE](LICENSE).
