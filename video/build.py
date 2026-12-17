"""Build the demo video from an explain run's log and report.

    python -I video/build.py --log tests/fixtures/runs/44209554564.log.txt --out <temp folder>
    python -I video/build.py --log run.log.txt --run-json run.json --report report.json --final --out <folder>

Without ``--final`` the result is a rehearsal: the picture says so on every frame. ``--final`` is refused
unless the input is a model-written report from a working model run (see ``inputs.load``). Needs
Microsoft Edge (headless) and ffmpeg on the machine; Python standard library only.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from video import inputs, scenes  # noqa: E402

EDGES = (r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe", r"C:\Program Files\Microsoft\Edge\Application\msedge.exe")
WIDTH, HEIGHT, FPS = 1920, 1080, 30


def find_edge() -> str:
    for candidate in (os.environ.get("EDGE_PATH"), shutil.which("msedge"), *EDGES):
        if candidate and Path(candidate).exists():
            return candidate
    raise SystemExit("Microsoft Edge not found (set EDGE_PATH)")


def shoot(edge: str, html: Path, png: Path, profile: Path) -> None:
    cmd = [edge, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--no-first-run", f"--user-data-dir={profile}",
           f"--window-size={WIDTH},{HEIGHT}", "--force-device-scale-factor=1", f"--screenshot={png}", html.as_uri()]
    subprocess.run(cmd, check=True, capture_output=True, timeout=120)


def overflow(edge: str, html: Path, profile: Path) -> bool:
    cmd = [edge, "--headless=new", "--disable-gpu", "--no-first-run", f"--user-data-dir={profile}",
           f"--window-size={WIDTH},{HEIGHT}", "--dump-dom", html.as_uri()]
    done = subprocess.run(cmd, check=True, capture_output=True, timeout=120)
    return b'data-overflow="1"' in done.stdout


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--log", required=True, type=Path)
    ap.add_argument("--run-json", type=Path)
    ap.add_argument("--report", type=Path)
    ap.add_argument("--finding", default="BB-1")
    ap.add_argument("--final", action="store_true")
    ap.add_argument("--out", type=Path, help="output folder (default: a new folder under the system temp directory)")
    ap.add_argument("--no-video", action="store_true", help="render the stills only")
    args = ap.parse_args()

    data = inputs.load(args.log, REPO, args.report, args.run_json, args.finding)
    if args.final and data["final_problems"]:
        print("FINAL REFUSED. This input cannot be the final video:", file=sys.stderr)
        for problem in data["final_problems"]:
            print(f"  - {problem}", file=sys.stderr)
        return 2
    data["is_final"] = args.final
    if not args.final:
        print("Rehearsal build; reasons the input is not final:")
        for problem in data["final_problems"]:
            print(f"  - {problem}")

    states = scenes.all_states(data, inputs.evidence_records(data))
    total = sum(s["seconds"] for s in states)
    if not 90 <= total <= 120:
        print(f"duration {total} s is outside 90 to 120 s", file=sys.stderr)
        return 3
    out = args.out or Path(tempfile.mkdtemp(prefix="wif-video-"))
    pages, stills = out / "pages", out / "stills"
    pages.mkdir(parents=True, exist_ok=True)
    stills.mkdir(parents=True, exist_ok=True)
    edge = find_edge()
    for st in states:
        (pages / f"{st['file']}.html").write_text(st["html"], encoding="utf-8")

    def work(st: dict) -> tuple[str, bool]:
        profile = Path(tempfile.mkdtemp(prefix="wif-edge-"))
        try:
            html = pages / f"{st['file']}.html"
            bad = overflow(edge, html, profile)
            shoot(edge, html, stills / f"{st['file']}.png", profile)
            return st["file"], bad
        finally:
            shutil.rmtree(profile, ignore_errors=True)

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(work, states))
    flagged = [name for name, bad in results if bad]
    if flagged:
        print(f"TEXT DOES NOT FIT on: {', '.join(flagged)}; see {pages}", file=sys.stderr)
        return 4
    if args.no_video:
        print(f"stills: {stills}")
        return 0

    listing = out / "list.txt"
    lines = []
    for st in states:
        lines += [f"file '{(stills / (st['file'] + '.png')).as_posix()}'", f"duration {st['seconds']}"]
    lines.append(f"file '{(stills / (states[-1]['file'] + '.png')).as_posix()}'")
    listing.write_text("\n".join(lines) + "\n", encoding="utf-8")
    name = "final.mp4" if args.final else "rehearsal.mp4"
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(listing), "-vf",
           f"fps={FPS},scale={WIDTH}:{HEIGHT},format=yuv420p", "-c:v", "libx264", "-preset", "medium", "-crf", "18",
           "-t", str(total), "-movflags", "+faststart", "-an", str(out / name)]
    subprocess.run(cmd, check=True)
    print(f"video: {out / name}  ({total} s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
