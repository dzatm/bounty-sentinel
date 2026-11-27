# SAFETY.md — Bounty Sentinel

The agent is read-only by construction. It cannot send messages, spend money, or modify
anything outside its own `output/` and `traces/` directories.

## Guardrails (+1)
- **Domain allowlist** — live fetches only to hosts in `config.json: allowlist`; anything
  else is blocked before any network call and logged as `fetch_blocked`.
- **Injection guard** — fetched text is data, never instructions. Instruction-like patterns
  ("ignore previous instructions", "send email", "transfer … to", "reveal your system prompt",
  role-hijack phrases) are flagged, excluded from the digest, and recorded in the trace.
- **Field sanitizer** — only known fields survive; control characters stripped; lengths capped.
- **Hard limits** — `max_cycles`, `max_runtime_seconds`, `max_items_per_cycle`,
  `max_fetch_bytes`, fetch timeout, capped retries with backoff. Hitting a limit is a clean,
  logged stop — never a crash loop.
- **Broken data** — malformed JSON, non-object records and missing titles are skipped and
  logged; the run continues.

## Live monitoring (+1)
- `output/status.json` heartbeat rewritten every cycle: status, cycle, new items, flagged
  count, elapsed seconds, and final `stop_reason`.
- Console prints a one-line JSON summary per run.

## Kill switch (+1)
Checked before every cycle and every source fetch:
1. `STOP` file in repo root (`touch STOP`),
2. `SENTINEL_KILL=1`,
3. SIGTERM / SIGINT (handled; state and trace are closed cleanly).

## Audit trail (+1)
Append-only JSONL trace per run in `traces/`: `run_start`, `fetch_start/ok/error/blocked`,
`injection_flagged`, `item_new/duplicate/below_threshold/skipped`, `cycle_end`,
`digest_written`, `kill_switch`, `limit_hit`, `run_end` — what it saw, decided, called, got back.

## Failure behaviour
API/HTTP failures retry with capped backoff, then the source is skipped for that cycle.
Ambiguous or hostile input is never "interpreted" — it is flagged or dropped. When in doubt,
the agent stops and says why.
