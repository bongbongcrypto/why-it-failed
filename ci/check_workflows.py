"""Static guards on .github/workflows, run on every push.

- Any ``uses:`` must be pinned to a full 40-character commit SHA.
- Every workflow sets a concurrency group with cancel-in-progress.
- The deploy workflow starts only by hand and runs under the "testnet" environment.
- No workflow has a schedule until the owner approves one (listed in APPROVED_SCHEDULES).
- No workflow uses a trigger that lets an outsider start it with their own text
  (pull_request_target, issues, issue_comment, workflow_run).
- Values a person or an event can choose (``inputs.*``, ``github.event.*``, ``github.head_ref``) and
  secrets reach a script only through an ``env:`` entry: a line that holds such an expression must be
  a ``KEY: ${{ ... }}`` line (not ``run:``). GitHub pastes ``${{ }}`` into the script text before the
  shell parses it, so a value with a quote in it would run as a command.
- Two literal ways of writing a secret to a file or the log are refused (``secrets.X }} >`` and
  ``echo ... secrets.``). That is all this rule catches; the ``env:`` rule above is the wider one.

``problems_for(name, text)`` checks one workflow's text; ``tests/test_check_workflows.py`` feeds it
broken workflows to show each rule refuses what it should.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / ".github" / "workflows"
APPROVED_SCHEDULES: set[str] = set()
FORBIDDEN_TRIGGERS = ("pull_request_target", "issues", "issue_comment", "workflow_run")

_CHOSEN = re.compile(r"\$\{\{[^}]*\b(inputs\.|github\.event\.|github\.head_ref|secrets\.)")
_ENV_LINE = re.compile(r"^\s*(-\s+)?([A-Za-z_][A-Za-z0-9_]*):\s*\$\{\{.*\}\}\s*$")


def _triggers(text: str) -> list[str]:
    """Names of the events under the top-level ``on:`` key (two-space indented)."""
    out: list[str] = []
    inside = False
    for line in text.splitlines():
        if line.startswith("on:"):
            inside = True
            rest = line[3:].strip()
            if rest:
                out.extend(t for t in re.findall(r"[A-Za-z_]+", rest))
                break
            continue
        if inside:
            if line and not line.startswith(" "):
                break
            match = re.match(r"^  ([A-Za-z_]+):", line)
            if match:
                out.append(match.group(1))
    return out


def problems_for(name: str, text: str) -> list[str]:
    problems: list[str] = []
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
    triggers = _triggers(text)
    for trigger in FORBIDDEN_TRIGGERS:
        if trigger in triggers:
            problems.append(f"{name}: trigger {trigger} is not allowed")
    for number, line in enumerate(text.splitlines(), start=1):
        if not _CHOSEN.search(line):
            continue
        env = _ENV_LINE.match(line)
        if env is None or env.group(2) == "run":
            problems.append(f"{name}:{number}: an input, event value or secret is pasted into a script; pass it through env:")
    if name.startswith("deploy"):
        if triggers != ["workflow_dispatch"]:
            problems.append(f"{name}: deploy must be workflow_dispatch only, found {triggers}")
        if not re.search(r"^\s+environment:\s*testnet\s*$", text, re.MULTILINE):
            problems.append(f"{name}: deploy must run under the testnet environment")
    return problems


def main(root: Path = ROOT) -> int:
    problems: list[str] = []
    files = sorted(root.glob("*.yml"))
    if not files:
        problems.append("no workflows found")
    for path in files:
        problems.extend(problems_for(path.name, path.read_text(encoding="utf-8")))
    for problem in problems:
        print(problem)
    print(f"{len(files)} workflows checked, {len(problems)} problems")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
