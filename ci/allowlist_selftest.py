"""Self-test of OpenMinion's per-turn tool allowlist at the pinned version (0.1.22), no model, no key.

``Agent(tools=[...])`` becomes a turn allowlist that ``ToolAdapter.restrict_tools`` puts in a
ContextVar; ``ToolAdapter.execute`` refuses any tool outside it before resolving the tool. This
script checks that mechanism directly:

1. inside the scope, the two blockchain tools are allowed (the sibling success case);
2. inside the scope, ``exec.run`` and ``file.read`` are refused by ``execute`` with POLICY_DENIED and
   the exact message;
3. the refusal still holds in work started with ``asyncio.to_thread`` (it copies the context);
4. a plain ``threading.Thread`` does not inherit a ContextVar (ordinary Python behaviour); printed as
   information, not as a pass. OpenMinion's own parallel tool paths copy the context.

It does not run a model turn, so it does not show that a model turn always runs inside the scope;
that is read from the source at the pin.
"""

from __future__ import annotations

import asyncio
import sys
import threading

from openminion.modules.brain.adapters.tool.runtime import ToolAdapter

ALLOWED = ("blockchain.inspect", "blockchain.debug")


def refused(adapter: ToolAdapter, tool: str) -> dict:
    return ToolAdapter.execute(adapter, command={"tool_name": tool, "args": {}}, session_id="selftest", trace_id="selftest")


def main() -> int:
    failures: list[str] = []
    adapter = object.__new__(ToolAdapter)  # execute() checks the allowlist before touching the adapter
    with ToolAdapter.restrict_tools(adapter, ALLOWED):
        for tool in ALLOWED:
            if not ToolAdapter.is_tool_allowed(tool):
                failures.append(f"{tool} should be allowed inside the scope")
        for tool in ("exec.run", "file.read"):
            result = refused(adapter, tool)
            error = result.get("error") or {}
            want = ("POLICY_DENIED", f"Tool '{tool}' is outside the turn tool allowlist.")
            got = (error.get("code"), error.get("message"))
            print(f"{tool}: {got}")
            if got != want:
                failures.append(f"{tool}: expected {want}, got {got}")
        in_thread = asyncio.run(asyncio.to_thread(ToolAdapter.is_tool_allowed, "exec.run"))
        print(f"exec.run allowed inside asyncio.to_thread: {in_thread}")
        if in_thread:
            failures.append("asyncio.to_thread lost the scope")
        seen: list[bool] = []
        worker = threading.Thread(target=lambda: seen.append(ToolAdapter.is_tool_allowed("exec.run")))
        worker.start()
        worker.join()
        print(f"info: a plain threading.Thread does not inherit the ContextVar scope: {seen[0]}")
    if not ToolAdapter.is_tool_allowed("exec.run"):
        failures.append("the scope leaked past its end")
    for failure in failures:
        print("FAIL", failure)
    print("allowlist self-test:", "failed" if failures else "passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
