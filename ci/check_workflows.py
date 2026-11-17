"""Static guards on .github/workflows, run on every push.

- Any ``uses:`` must be pinned to a full 40-character commit SHA.
- Every workflow sets a concurrency group with cancel-in-progress.
- The deploy workflow starts only by hand and runs under the "testnet" environment.
- No workflow has a schedule until the owner approves one (listed in APPROVED_SCHEDULES).
- No workflow writes a secret to a file or echoes one.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / ".github" / "workflows"
APPROVED_SCHEDULES: set[str] = set()


def _triggers(text: str) -> list[str]:
    """Names of the events under the top-level ``on:`` key (two-space indented)."""
    out: list[str] = []
    inside = False
    for line in text.splitlines():
        if line.startswith("on:"):
            inside = True
            continue
        if inside:
            if line and not line.startswith(" "):
                break
            match = re.match(r"^  ([A-Za-z_]+):", line)
            if match:
                out.append(match.group(1))
    return out


def main() -> int:
    problems: list[str] = []
    files = sorted(ROOT.glob("*.yml"))
    if not files:
        problems.append("no workflows found")
    for path in files:
        text = path.read_text(encoding="utf-8")
        name = path.name
        for match in re.finditer(r"^\s*-?\s*uses:\s*(\S+)", text, re.MULTILINE):
            ref = match.group(1)
            if not re.fullmatch(r"[\w.-]+/[\w./-]+@[0-9a-f]{40}", ref):
                problems.append(f"{name}: unpinned action {ref}")
        if not re.search(r"^concurrency:\s*\n\s+group:.+\n\s+cancel-in-progress:\s*true", text, re.MULTILINE):
            problems.append(f"{name}: missing concurrency with cancel-in-progress")
        if re.search(r"^\s+schedule:", text, re.MULTILINE) and name not in APPROVED_SCHEDULES:
            problems.append(f"{name}: has a schedule the owner has not approved")
        if re.search(r"secrets\.[A-Z_]+\s*}}\s*(>|\|)", text) or re.search(r"echo\s+.*secrets\.", text):
            problems.append(f"{name}: a secret may be written to a file or the log")
        if name.startswith("deploy"):
            triggers = _triggers(text)
            if triggers != ["workflow_dispatch"]:
                problems.append(f"{name}: deploy must be workflow_dispatch only, found {triggers}")
            if not re.search(r"^\s+environment:\s*testnet\s*$", text, re.MULTILINE):
                problems.append(f"{name}: deploy must run under the testnet environment")
    for problem in problems:
        print(problem)
    print(f"{len(files)} workflows checked, {len(problems)} problems")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
