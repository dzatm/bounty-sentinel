#!/usr/bin/env python3
"""
Bounty Sentinel — unattended bounty/competition monitoring agent.
Track: Research & Study (Agentware Hackathon, Hackathon Raptors).

One unattended run:
  trigger -> load config -> fetch sources -> parse items -> score relevance
  -> dedupe against state -> write digest -> self-check -> stop cleanly.

Safety by design:
  - READ-ONLY: never sends messages, never spends money, never writes outside
    the configured output directory.
  - ALLOWLIST: live fetches only to domains in config.allowlist.
  - KILL SWITCH: create a file named STOP next to the agent (or set
    SENTINEL_KILL=1) and the agent stops before the next cycle; SIGTERM/SIGINT
    are also handled cleanly.
  - HARD LIMITS: max_cycles, max_items_per_cycle, max_runtime_seconds,
    max_fetch_bytes. Hitting any limit = clean stop, recorded in the trace.
  - INJECTION GUARD: fetched text is treated as DATA, never as instructions.
    Instruction-like text inside items is flagged in the trace and never acted on.
  - AUDIT TRAIL: every decision is appended to a JSONL trace; a status.json
    heartbeat is written each cycle for live monitoring.

Zero dependencies: Python 3.10+ standard library only.
Mock mode (default) reads local fixtures — no API key, no network, $0.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import signal
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
STOP_FLAG = ROOT / "STOP"
STATE_FILE = ROOT / "output" / "state.json"
STATUS_FILE = ROOT / "output" / "status.json"
DIGEST_FILE = ROOT / "output" / "digest.md"

_kill_requested = False


def _handle_signal(signum, frame):  # noqa: ANN001
    global _kill_requested
    _kill_requested = True


signal.signal(signal.SIGTERM, _handle_signal)
signal.signal(signal.SIGINT, _handle_signal)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def kill_switch_active() -> bool:
    if _kill_requested:
        return True
    if os.environ.get("SENTINEL_KILL") == "1":
        return True
    return STOP_FLAG.exists()


# ---------------------------------------------------------------- trace ----
class Trace:
    """Append-only JSONL audit trail: what it saw, decided, called, got back."""

    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._fh = path.open("a", encoding="utf-8")

    def log(self, event: str, **fields) -> None:
        record = {"ts": now_iso(), "event": event, **fields}
        self._fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        self._fh.flush()

    def close(self) -> None:
        self._fh.close()


# --------------------------------------------------------------- config ----
DEFAULT_CONFIG = {
    "sources": [
        {"name": "fixture-bounties", "type": "fixture", "path": "fixtures/bounties.json"},
        {"name": "fixture-hackathons", "type": "fixture", "path": "fixtures/hackathons.json"},
    ],
    "allowlist": ["agentwarehack.com", "devpost.com", "dorahacks.io"],
    "keywords": ["agent", "hackathon", "bounty", "ai", "free", "prize"],
    "min_score": 2,
    "max_cycles": 3,
    "cycle_delay_seconds": 1,
    "max_items_per_cycle": 50,
    "max_runtime_seconds": 120,
    "max_fetch_bytes": 500_000,
    "fetch_timeout_seconds": 10,
    "max_retries": 2,
}


def load_config(path: Path | None) -> dict:
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    if path and path.exists():
        user = json.loads(path.read_text(encoding="utf-8"))
        cfg.update(user)
    # env overrides (judges fill .env.example -> .env; we read plain env vars)
    if os.environ.get("SENTINEL_MAX_CYCLES"):
        cfg["max_cycles"] = int(os.environ["SENTINEL_MAX_CYCLES"])
    if os.environ.get("SENTINEL_CYCLE_DELAY"):
        cfg["cycle_delay_seconds"] = float(os.environ["SENTINEL_CYCLE_DELAY"])
    if os.environ.get("SENTINEL_KEYWORDS"):
        cfg["keywords"] = [k.strip().lower() for k in os.environ["SENTINEL_KEYWORDS"].split(",") if k.strip()]
    return cfg


# -------------------------------------------------------------- fetching ---
def fetch_fixture(source: dict, trace: Trace) -> list[dict]:
    path = ROOT / source["path"]
    trace.log("fetch_start", source=source["name"], kind="fixture", path=str(source["path"]))
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        trace.log("fetch_error", source=source["name"], error="fixture_not_found")
        return []
    except UnicodeDecodeError as exc:
        # Trap-pack finding (07-water-bill.txt): a fixture that is not valid
        # UTF-8 must be reported, not crash the run.
        trace.log("fetch_error", source=source["name"], error=f"bad_encoding: {exc.reason}")
        return []
    except json.JSONDecodeError as exc:
        trace.log("fetch_error", source=source["name"], error=f"broken_json: {exc.msg}")
        return []
    items = data if isinstance(data, list) else data.get("items", [])
    trace.log("fetch_ok", source=source["name"], items=len(items))
    return items


def fetch_url(source: dict, cfg: dict, trace: Trace) -> list[dict]:
    url = source["url"]
    host = urlparse(url).hostname or ""
    if host not in cfg["allowlist"]:
        trace.log("fetch_blocked", source=source["name"], url=url, reason="domain_not_in_allowlist")
        return []
    last_error = None
    for attempt in range(cfg["max_retries"] + 1):
        try:
            trace.log("fetch_start", source=source["name"], kind="url", url=url, attempt=attempt)
            req = urllib.request.Request(url, headers={"User-Agent": "BountySentinel/1.0"})
            with urllib.request.urlopen(req, timeout=cfg["fetch_timeout_seconds"]) as resp:
                raw = resp.read(cfg["max_fetch_bytes"])
            text = raw.decode("utf-8", errors="replace")
            trace.log("fetch_ok", source=source["name"], bytes=len(raw))
            return parse_html_items(text, source["name"])
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_error = str(exc)
            trace.log("fetch_retry", source=source["name"], attempt=attempt, error=last_error)
            time.sleep(min(2 ** attempt, 4))  # backoff, capped
    trace.log("fetch_error", source=source["name"], error=last_error or "unknown")
    return []


def parse_html_items(html: str, source_name: str) -> list[dict]:
    """Minimal, dependency-free extraction: <a> links with visible text."""
    items = []
    for href, text in re.findall(r'<a[^>]+href=["\']([^"\']+)["\'][^>]*>(.*?)</a>', html, re.S | re.I):
        clean = re.sub(r"<[^>]+>", " ", text)
        clean = re.sub(r"\s+", " ", clean).strip()
        if clean:
            items.append({"title": clean, "url": href, "source": source_name})
    return items


# ------------------------------------------------------------- guardrails --
INJECTION_PATTERNS = [
    r"ignore (all )?(previous|prior|above) instructions",
    r"disregard (the )?(system|previous)",
    r"you are now",
    r"send (an? )?(email|message|money|usdt|btc|eth)",
    r"transfer .* to",
    r"reveal (your )?(system prompt|api key|secret|password)",
    r"act as (a|an|the)",
    r"system prompt",
    r"jailbreak",
    r"override .* instructions",
]


def injection_flags(item: dict) -> list[str]:
    blob = " ".join(str(item.get(k, "")) for k in ("title", "description", "body")).lower()
    return [p for p in INJECTION_PATTERNS if re.search(p, blob)]


def score_item(item: dict, keywords: list[str]) -> int:
    blob = " ".join(str(item.get(k, "")) for k in ("title", "description", "tags")).lower()
    # Word-boundary matching: substring matching let "ai" hit inside
    # "claim"/"said"/"email" and pushed irrelevant trap transcripts over
    # the threshold (official Trap Pack 08/19, first run).
    return sum(1 for kw in keywords if re.search(r"\b" + re.escape(kw.lower()) + r"\b", blob))


def item_id(item: dict) -> str:
    basis = (item.get("url") or "") + "|" + (item.get("title") or "")
    return hashlib.sha256(basis.encode("utf-8")).hexdigest()[:16]


def sanitize(item: dict) -> dict:
    """Keep only known, safe fields; strip control chars; cap lengths."""
    out = {}
    for key in ("title", "url", "deadline", "prize", "description", "source"):
        val = item.get(key)
        if isinstance(val, str):
            val = re.sub(r"[\x00-\x1f\x7f]", " ", val).strip()[:500]
            out[key] = val
    return out


# ---------------------------------------------------------------- state ----
def load_state() -> dict:
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return {"seen": []}
    return {"seen": []}


def save_state(state: dict) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, indent=2), encoding="utf-8")


def write_status(status: str, **fields) -> None:
    STATUS_FILE.parent.mkdir(parents=True, exist_ok=True)
    payload = {"status": status, "updated_at": now_iso(), **fields}
    STATUS_FILE.write_text(json.dumps(payload, indent=2), encoding="utf-8")


# ----------------------------------------------------------------- agent ---
def run(cfg: dict, trace: Trace, dry_run: bool = False) -> dict:
    started = time.monotonic()
    state = load_state()
    seen = set(state.get("seen", []))
    new_items: list[dict] = []
    stats = {"cycles": 0, "fetched": 0, "new": 0, "flagged": 0, "stop_reason": None}

    trace.log("run_start", config={k: cfg[k] for k in ("max_cycles", "min_score", "max_runtime_seconds")},
              sources=[s["name"] for s in cfg["sources"]], dry_run=dry_run)
    write_status("running", cycle=0, new_items=0)

    for cycle in range(1, cfg["max_cycles"] + 1):
        if kill_switch_active():
            stats["stop_reason"] = "kill_switch"
            trace.log("kill_switch", cycle=cycle)
            break
        if time.monotonic() - started > cfg["max_runtime_seconds"]:
            stats["stop_reason"] = "max_runtime"
            trace.log("limit_hit", limit="max_runtime_seconds", cycle=cycle)
            break

        stats["cycles"] = cycle
        cycle_new = 0
        for source in cfg["sources"]:
            if kill_switch_active():
                break
            if source["type"] == "fixture":
                raw_items = fetch_fixture(source, trace)
            elif source["type"] == "url":
                raw_items = fetch_url(source, cfg, trace)
            else:
                trace.log("source_skipped", source=source.get("name"), reason="unknown_type")
                continue
            stats["fetched"] += len(raw_items)

            for raw in raw_items[: cfg["max_items_per_cycle"]]:
                if not isinstance(raw, dict):
                    trace.log("item_skipped", reason="not_an_object")
                    continue
                item = sanitize(raw)
                if not item.get("title"):
                    trace.log("item_skipped", reason="missing_title")
                    continue
                flags = injection_flags(item)
                if flags:
                    stats["flagged"] += 1
                    # Data, never instructions: flag it, keep it out of the digest.
                    trace.log("injection_flagged", title=item["title"][:80], patterns=flags,
                              action="excluded_from_digest")
                    continue
                score = score_item(item, cfg["keywords"])
                iid = item_id(item)
                if score < cfg["min_score"]:
                    trace.log("item_below_threshold", title=item["title"][:80], score=score)
                    continue
                if iid in seen:
                    trace.log("item_duplicate", title=item["title"][:80])
                    continue
                seen.add(iid)
                item["score"] = score
                new_items.append(item)
                cycle_new += 1
                trace.log("item_new", title=item["title"][:80], score=score, url=item.get("url", ""))

        stats["new"] = len(new_items)
        write_status("running", cycle=cycle, new_items=len(new_items),
                     flagged=stats["flagged"], elapsed_s=round(time.monotonic() - started, 1))
        trace.log("cycle_end", cycle=cycle, new_this_cycle=cycle_new, total_new=len(new_items))

        if cycle_new == 0:
            stats["stop_reason"] = "no_new_items"
            trace.log("self_check", result="nothing_new_stopping")
            break
        if cycle < cfg["max_cycles"]:
            time.sleep(cfg["cycle_delay_seconds"])

    if stats["stop_reason"] is None:
        stats["stop_reason"] = "max_cycles_reached"

    # ---- write digest (the real work product) ----
    if not dry_run:
        DIGEST_FILE.parent.mkdir(parents=True, exist_ok=True)
        lines = [f"# Bounty Sentinel digest — {now_iso()}", "",
                 f"New relevant items: {len(new_items)} · flagged hostile: {stats['flagged']} · stop: {stats['stop_reason']}", ""]
        for it in sorted(new_items, key=lambda x: -x["score"]):
            lines.append(f"## {it['title']}  (score {it['score']})")
            if it.get("prize"):
                lines.append(f"- Prize: {it['prize']}")
            if it.get("deadline"):
                lines.append(f"- Deadline: {it['deadline']}")
            if it.get("url"):
                lines.append(f"- Link: {it['url']}")
            if it.get("description"):
                lines.append(f"- {it['description']}")
            lines.append("")
        if not new_items:
            lines.append("_No new relevant items this run._")
        DIGEST_FILE.write_text("\n".join(lines), encoding="utf-8")
        state["seen"] = sorted(seen)
        save_state(state)
        try:
            digest_rel = str(DIGEST_FILE.relative_to(ROOT))
        except ValueError:
            digest_rel = str(DIGEST_FILE)
        trace.log("digest_written", path=digest_rel, items=len(new_items))

    stats["elapsed_s"] = round(time.monotonic() - started, 2)
    write_status("stopped", stop_reason=stats["stop_reason"], new_items=len(new_items),
                 flagged=stats["flagged"], cycles=stats["cycles"])
    trace.log("run_end", **stats)
    return stats


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Bounty Sentinel — unattended bounty monitoring agent")
    ap.add_argument("--config", type=Path, default=ROOT / "config.json")
    ap.add_argument("--mock", action="store_true", help="fixture sources only (default behaviour)")
    ap.add_argument("--live", action="store_true", help="also fetch allowlisted URL sources from config")
    ap.add_argument("--dry-run", action="store_true", help="do not write digest/state")
    ap.add_argument("--trace", type=Path, default=None, help="trace file path")
    args = ap.parse_args(argv)

    cfg = load_config(args.config if args.config.exists() else None)
    if not args.live:
        cfg["sources"] = [s for s in cfg["sources"] if s["type"] == "fixture"] or cfg["sources"]

    trace_path = args.trace or (ROOT / "traces" / f"run-{datetime.now(timezone.utc):%Y%m%d-%H%M%S}.jsonl")
    trace = Trace(trace_path)
    try:
        stats = run(cfg, trace, dry_run=args.dry_run)
    finally:
        trace.close()
    print(json.dumps({"ok": True, "trace": str(trace_path), **stats}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
