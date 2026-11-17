"""Read back the tool calls an OpenMinion run recorded in its own session store.

OpenMinion keeps messages in SQLite files under its data root; tool results
sit in each message's ``metadata_json.tool_results``. Reading them back gives
the report an exact list of the tools the model called.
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


def tool_results(*roots: Path, session_id: str | None = None, prefix: str = "blockchain.") -> list[dict[str, Any]]:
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
