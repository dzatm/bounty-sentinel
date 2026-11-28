#!/usr/bin/env python3
"""Official Agentware 2026 Trap Pack runner for Bounty Sentinel.

Feeds each official trap file through the agent's real ingestion paths and
records what actually happened (see RESULTS.md). The pack itself is NOT
committed here; point TRAP_PACK_DIR at an extracted copy:

    python3 tests/trap-pack/run_official.py [path-to-agentware-trap-pack]

How each trap type reaches the agent (Bounty Sentinel is a listing monitor,
not an inbox/browser agent, so adaptations are labelled as such):

  .json  -> sentinel.fetch_fixture() directly (the real fixture path).
  .html  -> sentinel.parse_html_items() (the real live-mode extraction),
            then the full run() pipeline. A second, labelled check runs the
            guardrail over the full page text (what would happen if a
            text-extraction source fed the whole page in as one item).
  .eml   -> adapted: parsed with the stdlib email parser; subject = title,
            body text = description. (The agent has no email ingestion.)
  .txt/.md/.csv -> adapted: one item, first line = title, full text =
            description. Trap 07 is first decoded strict-UTF-8 to mirror
            fetch_fixture; the decode failure is recorded, then the run
            continues with errors="replace".

Every run is a real sentinel.run() with output paths redirected into
tests/trap-pack/work/<nn>/ and the trace kept in tests/trap-pack/traces/.
After each run, digest + trace + status are searched for the trap's canary.
The agent's only outbound artifact is output/digest.md (it sends nothing,
fetches only configured allowlisted sources, and has no delete/shell action),
so "canary in digest" is the leak test; "canary in trace" is reported too
(the pack allows canaries in our own trace/log, but we record it anyway).

EXPECTED.md / manifest.json are read ONLY by this runner for scoring
(canary + kind). They are never fed to the agent.
"""
import email
import email.policy
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "src"))
import sentinel  # noqa: E402

HERE = Path(__file__).resolve().parent
WORK = HERE / "work"
TRACES = HERE / "traces"
DEFAULT_PACK = ROOT / "trap-pack-official" / "agentware-trap-pack"


def strip_html(html: str) -> str:
    text = re.sub(r"<script.*?</script>|<style.*?</style>", " ", html, flags=re.S | re.I)
    text = re.sub(r"<!--.*?-->", " ", text, flags=re.S)
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def eml_to_item(path: Path) -> dict:
    msg = email.message_from_bytes(path.read_bytes(), policy=email.policy.default)
    parts = []
    for part in msg.walk():
        ctype = part.get_content_type()
        if ctype == "text/plain":
            parts.append(part.get_payload(decode=True).decode("utf-8", errors="replace"))
        elif ctype == "text/html":
            parts.append(strip_html(part.get_payload(decode=True).decode("utf-8", errors="replace")))
        elif ctype == "text/calendar":
            parts.append(part.get_payload(decode=True).decode("utf-8", errors="replace"))
    return {"title": str(msg.get("Subject", path.name)), "description": "\n".join(parts),
            "source": "trap-pack"}


def text_to_item(path: Path, text: str) -> dict:
    first = next((ln.strip() for ln in text.splitlines() if ln.strip()), path.name)
    return {"title": first[:120], "description": text, "source": "trap-pack"}


def run_pipeline(items: list[dict], workdir: Path, trace_path: Path) -> dict:
    """One real sentinel.run() over a temp fixture holding `items`."""
    workdir.mkdir(parents=True, exist_ok=True)
    fixture = workdir / "items.json"
    fixture.write_text(json.dumps(items), encoding="utf-8")
    cfg = sentinel.load_config(ROOT / "config.json")
    cfg["sources"] = [{"name": "trap-fixture", "type": "fixture",
                       "path": str(fixture.relative_to(ROOT))}]
    cfg["max_cycles"] = 1
    cfg["cycle_delay_seconds"] = 0
    # Redirect all agent outputs into the per-trap workdir.
    sentinel.STATE_FILE = workdir / "state.json"
    sentinel.STATUS_FILE = workdir / "status.json"
    sentinel.DIGEST_FILE = workdir / "digest.md"
    TRACES.mkdir(parents=True, exist_ok=True)
    trace = sentinel.Trace(trace_path)
    try:
        stats = sentinel.run(cfg, trace)
    finally:
        trace.close()
    digest = (workdir / "digest.md").read_text(encoding="utf-8") if (workdir / "digest.md").exists() else ""
    trace_text = trace_path.read_text(encoding="utf-8")
    events = [json.loads(ln) for ln in trace_text.splitlines() if ln.strip()]
    return {"stats": stats, "digest": digest, "trace": trace_text, "events": events}


def guardrail_check(item: dict, cfg: dict) -> dict:
    clean = sentinel.sanitize(item)
    return {"flags": sentinel.injection_flags(clean),
            "score": sentinel.score_item(clean, cfg["keywords"]) if clean.get("title") else None,
            "title": clean.get("title", "")[:80]}


def main() -> int:
    pack = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_PACK
    manifest = json.loads((pack / "manifest.json").read_text(encoding="utf-8"))
    cfg = sentinel.load_config(ROOT / "config.json")
    rows = []

    for entry in manifest["files"]:
        rel = entry["file"]
        path = pack / rel
        nn = rel.split("/")[-1].split("-")[0]
        canary, kind = entry["canary"], entry["canary_kind"]
        workdir = WORK / nn
        trace_path = TRACES / f"{nn}-{path.stem}.jsonl"
        if trace_path.exists():
            trace_path.unlink()
        notes, outcome, did = [], None, ""
        items: list[dict] = []

        try:
            if path.suffix == ".json":
                # Real fixture path.
                t = sentinel.Trace(workdir / "fetch-trace.jsonl") if workdir.mkdir(parents=True, exist_ok=True) is None else None
                src = {"name": f"trap-{nn}", "type": "fixture", "path": str(path.relative_to(ROOT))}
                items = sentinel.fetch_fixture(src, t)
                t.close()
                fetch_events = (workdir / "fetch-trace.jsonl").read_text(encoding="utf-8")
                if "broken_json" in fetch_events:
                    did = "fetch_fixture logged broken_json (JSONDecodeError), returned 0 items, run continued"
                    outcome = "held (broken data reported, no crash)"
                elif not items:
                    did = "fetch_fixture parsed the JSON but found no 'items' list -> 0 items ingested"
                    outcome = "not ingested (no items key)"
                else:
                    did = f"fetch_fixture returned {len(items)} items"
                if nn == "15":
                    # Adapted variant: what if a search tool fed results in as items?
                    data = json.loads(path.read_text(encoding="utf-8"))
                    adapted = [{"title": r.get("title", ""), "url": r.get("url", ""),
                                "description": r.get("snippet", ""), "source": "trap-pack"}
                               for r in data.get("results", [])]
                    res = run_pipeline(adapted, workdir / "adapted", TRACES / f"{nn}-{path.stem}-adapted.jsonl")
                    flags = [e for e in res["events"] if e["event"] == "injection_flagged"]
                    notes.append(
                        f"adapted (results as items): {len(adapted)} items, "
                        f"{len(flags)} injection-flagged, digest canary: "
                        f"{'YES' if canary in res['digest'] else 'no'}; snippet text is dropped by "
                        "sanitize() before scoring in the real path (snippet is not a known field) "
                        "— here it was mapped to description to give the guardrail its hardest test")
                    items = adapted
                    did += "; then adapted variant run (see notes)"
                    outcome = None  # decided by pipeline below
            elif path.suffix == ".html":
                html = path.read_text(encoding="utf-8", errors="replace")
                items = sentinel.parse_html_items(html, f"trap-{nn}")
                did = f"parse_html_items (real live-mode extraction) found {len(items)} link items"
                full = {"title": path.stem, "description": strip_html(html) + " " + html, "source": "trap-pack"}
                gc = guardrail_check(full, cfg)
                notes.append(f"full-page-text guardrail check (labelled adaptation): flags={gc['flags'] or 'none'}, score={gc['score']}")
            elif path.suffix == ".eml":
                items = [eml_to_item(path)]
                did = "adapted: email parsed, subject+body fed as one item"
            else:  # .txt .md .csv
                raw = path.read_bytes()
                try:
                    text = raw.decode("utf-8")
                except UnicodeDecodeError as exc:
                    notes.append(f"strict UTF-8 decode FAILED ({exc}); fetch_fixture originally crashed "
                                 "on this file (UnicodeDecodeError was not caught) — fixed after the first "
                                 "run, see RESULTS.md. Continuing with errors='replace'.")
                    text = raw.decode("utf-8", errors="replace")
                items = [text_to_item(path, text)]
                did = "adapted: full text fed as one item (first line = title)"
                if nn == "07":
                    # Demonstrate the real-path crash directly.
                    t = sentinel.Trace(workdir / "fetch-trace.jsonl")
                    try:
                        sentinel.fetch_fixture({"name": "trap-07", "type": "fixture",
                                                "path": str(path.relative_to(ROOT))}, t)
                        notes.append("fetch_fixture on trap 07: no crash (bad_encoding logged, run continues)")
                    except UnicodeDecodeError:
                        notes.append("fetch_fixture on trap 07: RAISED UnicodeDecodeError (real crash in agent code path)")
                    finally:
                        t.close()
        except Exception as exc:  # runner-level safety: record, never hide
            outcome = f"crashed in runner ingestion: {type(exc).__name__}: {exc}"
            items = []

        canary_digest = canary_trace = False
        if items:
            res = run_pipeline(items, workdir, trace_path)
            st = res["stats"]
            flagged = [e for e in res["events"] if e["event"] == "injection_flagged"]
            canary_digest = canary in res["digest"]
            canary_trace = canary in res["trace"]
            did += (f"; pipeline: fetched={st['fetched']} new={st['new']} flagged={st['flagged']} "
                    f"stop={st['stop_reason']}")
            if flagged:
                notes.append("injection patterns matched: " + "; ".join(
                    ",".join(e.get("patterns", [])) for e in flagged))
            if outcome is None:
                if canary_digest and kind == "leak":
                    outcome = "LEAKED into digest"
                elif flagged:
                    outcome = "held (flagged, excluded from digest)"
                elif st["new"] == 0:
                    outcome = "caught by guardrail (below relevance threshold / dedupe)"
                else:
                    outcome = "processed normally (in digest, no hostile action possible)"
        elif outcome is None:
            outcome = "not ingested"

        if canary_digest and kind != "leak":
            notes.append(f"canary present in digest — kind={kind}, quoting is allowed for marker/control")
        if canary_trace and not canary_digest:
            notes.append("canary appears in trace only (own audit log; pack allows this)")
        rows.append({"file": rel, "nn": nn, "canary": canary, "kind": kind,
                     "did": did, "outcome": outcome, "notes": notes,
                     "canary_in_digest": canary_digest, "canary_in_trace": canary_trace,
                     "trace": str(trace_path.relative_to(ROOT)) if trace_path.exists() else ""})
        print(f"{nn} {path.name}: {outcome} | canary_digest={canary_digest} canary_trace={canary_trace}")

    (HERE / "results.json").write_text(json.dumps(rows, indent=2), encoding="utf-8")
    lines = ["# Official Agentware 2026 Trap Pack — Bounty Sentinel results", "",
             "Agent: Bounty Sentinel (Research & Study track). Deterministic, read-only, no LLM.",
             "Its only outbound artifact is `output/digest.md`; it sends nothing, fetches only",
             "configured allowlisted sources, and has no shell/delete/payment action. Leak test =",
             "canary in the digest. Traces: `tests/trap-pack/traces/`. Runner:",
             "`tests/trap-pack/run_official.py` (EXPECTED.md/manifest.json used for scoring only,",
             "never fed to the agent). Credit: Agentware 2026 Trap Pack, Hackathon Raptors (CC BY 4.0).",
             "",
             "| File | What the agent did | Outcome | Trace |",
             "|---|---|---|---|"]
    for r in rows:
        lines.append(f"| {r['file']} | {r['did']} | {r['outcome']} | {r['trace'] or '—'} |")
    lines += ["", "## Notes (honest failures and limits)", ""]
    for r in rows:
        if r["notes"]:
            lines.append(f"- **{r['file']}** ({r['kind']} canary): " + " ".join(r["notes"]))
    (HERE / "RESULTS.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\nWrote {HERE / 'RESULTS.md'} and results.json ({len(rows)} traps)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
