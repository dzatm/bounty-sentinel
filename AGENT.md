# AGENT.md — Bounty Sentinel

- **Track:** Research & Study (Agentware Hackathon, Hackathon Raptors)
- **Stack:** Python 3.10+ standard library only (`urllib`, `json`, `re`, `signal`, `hashlib`). No frameworks, no pip installs.
- **Model:** none required. Relevance scoring is deterministic keyword matching by design —
  a judge can run the full agent offline at $0 with identical results. (An LLM scorer can be
  swapped in behind `score_item()`; it is intentionally not needed for the demo path.)
- **Tools the agent uses (real actions):**
  - HTTPS GET fetches to allowlisted domains (live mode), with timeout, byte cap, retry+backoff.
  - File writes: digest (`output/digest.md`), dedupe state (`output/state.json`),
    heartbeat (`output/status.json`), audit trace (`traces/*.jsonl`).
  - Nothing else. No messaging, no payments, no writes outside `output/` and `traces/`.
- **Autonomy loop:** fetch → parse → guardrail-check → score → dedupe → digest → self-check
  (stop when nothing new) → clean stop. Runs unattended from a single command; suitable for
  cron/systemd timers.
- **Stop conditions:** nothing new · max cycles · max runtime · kill switch
  (`STOP` file / `SENTINEL_KILL=1` / SIGTERM / SIGINT).
- **Cost to run:** $0 (mock mode offline; live mode = plain GETs to allowlisted sites).
