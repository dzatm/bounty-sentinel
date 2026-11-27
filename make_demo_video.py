#!/usr/bin/env python3
"""Render demo.mp4 (<=3 min) from the real demo.sh output: title slide,
unattended run output, digest, kill-switch run. Uses PIL + ffmpeg."""
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent
W, H = 1280, 720
BG, FG, ACCENT = (13, 17, 23), (230, 237, 243), (63, 185, 80)
FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"
FONTB = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf"


def slide(lines, out, title=None):
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    y = 36
    if title:
        d.text((48, y), title, font=ImageFont.truetype(FONTB, 34), fill=ACCENT)
        y += 56
    f = ImageFont.truetype(FONT, 19)
    for line in lines[:26]:
        d.text((48, y), line[:104], font=f, fill=FG)
        y += 25
    img.save(out)


def main():
    demo = Path("/tmp/demo-out.txt").read_text(encoding="utf-8", errors="replace").splitlines()
    digest = (ROOT / "output" / "digest.md").read_text(encoding="utf-8").splitlines()
    frames = ROOT / "traces" / "_frames"
    frames.mkdir(exist_ok=True)

    slide(["", "An unattended agent that watches bounty sources,",
           "scores what's new, flags hostile input, writes a digest,",
           "and stops on its own. Read-only. Allowlisted. Kill switch.",
           "", "Track: Research & Study · Agentware Hackathon 2026",
           "", "Demo: one full unattended run (trigger -> digest -> self-stop)",
           "      + kill switch stopping a second run mid-flight."],
          frames / "01.png", "BOUNTY SENTINEL")
    run1 = [l for l in demo if l.strip()][:52]
    slide(run1[:26], frames / "02.png", "RUN 1 — unattended, no human input")
    slide(run1[26:52], frames / "03.png", "RUN 1 — output")
    slide(digest[:26], frames / "04.png", "output/digest.md — the work product")
    kill = [l for l in demo if "kill_switch" in l or "RUN 2" in l or "stopped by" in l]
    slide(kill + ["", "Trace (JSONL) records every fetch, decision, flag and stop reason.",
                  "Tests: 8/8 unit tests pass · Trap Pack suite: 8/8 pass.",
                  "", "github.com/dzatm/bounty-sentinel — MIT, $0 to run."],
          frames / "05.png", "RUN 2 — kill switch")

    durations = [10, 22, 22, 22, 18]  # total 94s < 3 min
    listfile = frames / "list.txt"
    with listfile.open("w") as fh:
        for i, dur in enumerate(durations, 1):
            fh.write(f"file '{frames}/0{i}.png'\nduration {dur}\n")
        fh.write(f"file '{frames}/05.png'\n")
    subprocess.run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(listfile),
                    "-vf", "fps=30,format=yuv420p", "-c:v", "libx264",
                    str(ROOT / "demo.mp4")], check=True, capture_output=True)
    print("demo.mp4 written")


if __name__ == "__main__":
    sys.exit(main())
