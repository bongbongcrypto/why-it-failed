"""Read back the tool calls an OpenMinion run recorded in its own session store.

OpenMinion keeps messages in SQLite files under its data root; tool results
sit in each message's ``metadata_json.tool_results`` (the message text column
is ``body`` at 0.1.22). Reading them back gives the report an exact list of the
tools the model called, including any outside the allowlist.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any


def _rows(database: Path) -> list[dict[str, Any]]:
    connection = sqlite3.connect(f"file:{database}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    try:
        return [dict(row) for row in connection.execute("SELECT * FROM messages")]
    finally:
        connection.close()


def describe(root: Path, session_id: str | None = None, limit: int = 40) -> list[str]:
    """Shape of what the run stored, for the job log: tables, columns, and per message of
    the session its role, size, metadata keys and tool names. No message text."""
    lines: list[str] = []
    if not root or not root.exists():
        return [f"no data root {root.name if root else root}"]
    for database in sorted(root.rglob("*.db")):
        name = database.relative_to(root).as_posix()
        try:
            connection = sqlite3.connect(f"file:{database}?mode=ro", uri=True)
            connection.row_factory = sqlite3.Row
            try:
                tables = [r[0] for r in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")]
                for table in tables:
                    if not ("message" in table or "tool" in table or "turn" in table):
                        continue
                    columns = [r[1] for r in connection.execute(f'PRAGMA table_info("{table}")')]
                    count = connection.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
                    lines.append(f"{name} {table} rows={count} columns={columns}")
                if "messages" in tables:
                    for row in connection.execute("SELECT * FROM messages"):
                        row = dict(row)
                        if session_id and "session_id" in row and str(row["session_id"]) != session_id:
                            continue
                        try:
                            metadata = json.loads(row.get("metadata_json") or "{}")
                        except (json.JSONDecodeError, TypeError):
                            metadata = {}
                        tools = []
                        for key in ("tool_results", "tool_calls"):
                            value = metadata.get(key) if isinstance(metadata, dict) else None
                            if isinstance(value, str):
                                try:
                                    value = json.loads(value)
                                except json.JSONDecodeError:
                                    value = []
                            for item in value or []:
                                if isinstance(item, dict):
                                    tools.append(f"{key}:{item.get('tool_name') or item.get('name')}")
                        lines.append(
                            f"  message role={row.get('role')} chars={len(str(row.get('body') or row.get('content') or ''))} "
                            f"meta={sorted(metadata)[:12] if isinstance(metadata, dict) else type(metadata).__name__} tools={tools}"
                        )
                        if len(lines) >= limit:
                            return lines
            finally:
                connection.close()
        except sqlite3.Error as exc:
            lines.append(f"{name} unreadable: {type(exc).__name__}")
    return lines


def tool_results(*roots: Path, session_id: str | None = None, prefix: str | None = None) -> list[dict[str, Any]]:
    """Every tool result the run stored (all tools unless ``prefix`` narrows it). The report needs all
    of them: a call outside the allowlist must be visible, not filtered away."""
    found: list[dict[str, Any]] = []
    seen: set[str] = set()
    for root in roots:
        if not root or not root.exists():
            continue
        for database in sorted(root.rglob("*.db")):
            try:
                rows = _rows(database)
            except sqlite3.Error:
                continue
            for row in rows:
                if session_id and "session_id" in row and str(row["session_id"]) != session_id:
                    continue
                try:
                    metadata = json.loads(row.get("metadata_json") or "{}")
                    results = metadata.get("tool_results") or "[]"
                    if isinstance(results, str):
                        results = json.loads(results)
                except (json.JSONDecodeError, TypeError, AttributeError):
                    continue
                for result in results:
                    name = str(result.get("tool_name", ""))
                    if prefix and not name.startswith(prefix):
                        continue
                    key = json.dumps([str(database), row.get("id"), result.get("call_id"), name], default=str)
                    if key in seen:
                        continue
                    seen.add(key)
                    found.append(result)
    return found
