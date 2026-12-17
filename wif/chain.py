"""Read-only access to an EVM JSON-RPC endpoint and a Blockscout explorer.

Only the standard library is used. Nothing here signs or sends a transaction:
the only RPC methods called are listed in ``READ_METHODS``.
"""

from __future__ import annotations

import http.client
import json
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any

READ_METHODS = frozenset(
    {
        "eth_chainId",
        "eth_blockNumber",
        "eth_getBlockReceipts",
        "eth_getTransactionByHash",
        "eth_getTransactionReceipt",
        "eth_getBalance",
        "eth_call",
        "eth_getBlockByNumber",
        # Read-only: replays a mined transaction on the node; used only through ``call_bounded``.
        "debug_traceTransaction",
    }
)

# Arbitrum Nitro inserts one internal system transaction of this type per block.
SYSTEM_TX_TYPES = frozenset({"0x6a"})

USER_AGENT = "readonly-client/1.0"


class RpcError(RuntimeError):
    def __init__(self, method: str, error: Any) -> None:
        self.method = method
        self.error = error
        super().__init__(f"{method}: {error}")

    @property
    def message(self) -> str:
        if isinstance(self.error, dict):
            return str(self.error.get("message", ""))
        return str(self.error)

    @property
    def is_missing_state(self) -> bool:
        text = self.message.lower()
        return "missing trie node" in text or "historical state" in text


@dataclass
class Rpc:
    url: str
    timeout: float = 30.0
    retries: int = 2

    def _post(self, payload: Any) -> Any:
        body = json.dumps(payload).encode()
        request = urllib.request.Request(
            self.url,
            data=body,
            headers={"Content-Type": "application/json", "User-Agent": USER_AGENT},
        )
        last: Exception | None = None
        for attempt in range(self.retries + 1):
            try:
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    return json.loads(response.read())
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
                last = exc
                time.sleep(1.5 * (attempt + 1))
        raise RpcError("transport", str(last))

    def call(self, method: str, params: list[Any]) -> Any:
        if method not in READ_METHODS:
            raise ValueError(f"{method} is not a read method")
        reply = self._post({"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
        if "error" in reply:
            raise RpcError(method, reply["error"])
        return reply.get("result")

    def call_bounded(self, method: str, params: list[Any], *, max_bytes: int, timeout: float) -> Any:
        """One request with no retry that reads at most ``max_bytes`` of the reply within ``timeout``
        seconds of wall clock in total. Anything it cannot read comes back as an RpcError.

        A socket timeout applies to each read separately, so a server that sends one byte at a time
        (headers or body) could hold a plain read far longer. The request therefore runs in a daemon
        worker thread that the caller waits for only until the deadline. While it reads the body the worker
        checks the deadline between reads and stops on its own; a worker still waiting for trickled headers
        inside ``urlopen`` is left to end with the server or the process (it is a daemon thread)."""
        if method not in READ_METHODS:
            raise ValueError(f"{method} is not a read method")
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
        request = urllib.request.Request(
            self.url,
            data=body,
            headers={"Content-Type": "application/json", "User-Agent": USER_AGENT},
        )
        deadline = time.monotonic() + timeout
        late = {"message": f"reply not complete within {timeout:g} s"}
        outcome: dict[str, Any] = {}

        def read() -> None:
            chunks: list[bytes] = []
            size = 0
            try:
                with urllib.request.urlopen(request, timeout=timeout) as response:
                    while True:
                        if time.monotonic() > deadline:
                            raise RpcError(method, dict(late))
                        # read1 returns what has arrived (one socket read), not a full 64 KB.
                        chunk = response.read1(65_536)
                        if not chunk:
                            break
                        size += len(chunk)
                        if size > max_bytes:
                            raise RpcError(method, {"message": f"reply larger than {max_bytes} bytes; not read"})
                        chunks.append(chunk)
                outcome["body"] = b"".join(chunks)
            except RpcError as exc:
                outcome["error"] = exc
            except (urllib.error.URLError, TimeoutError, OSError, ValueError, http.client.HTTPException) as exc:
                outcome["error"] = RpcError("transport", str(exc)[:200])
            except Exception as exc:  # noqa: BLE001 - nothing but RpcError leaves this method
                outcome["error"] = RpcError("transport", f"read failed: {type(exc).__name__}")

        worker = threading.Thread(target=read, name="call_bounded", daemon=True)
        worker.start()
        worker.join(max(0.0, deadline - time.monotonic()))
        if worker.is_alive() or not outcome:
            raise RpcError(method, dict(late))
        if "error" in outcome:
            raise outcome["error"]
        try:
            reply = json.loads(outcome["body"])
        except RecursionError:
            raise RpcError(method, {"message": "reply nested too deeply to read"}) from None
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise RpcError(method, {"message": "reply is not JSON"}) from None
        if not isinstance(reply, dict):
            raise RpcError(method, {"message": "reply is not a JSON-RPC object"})
        if "error" in reply:
            raise RpcError(method, reply["error"])
        return reply.get("result")

    def batch(self, method: str, params_list: list[list[Any]]) -> list[Any]:
        """Run one method over many parameter lists; errors come back as RpcError objects."""
        if method not in READ_METHODS:
            raise ValueError(f"{method} is not a read method")
        if not params_list:
            return []
        payload = [
            {"jsonrpc": "2.0", "id": index, "method": method, "params": params}
            for index, params in enumerate(params_list)
        ]
        replies = self._post(payload)
        if isinstance(replies, dict):
            raise RpcError(method, replies.get("error", replies))
        by_id = {reply.get("id"): reply for reply in replies}
        out: list[Any] = []
        for index in range(len(params_list)):
            reply = by_id.get(index, {"error": "missing reply"})
            out.append(RpcError(method, reply["error"]) if "error" in reply else reply.get("result"))
        return out

    def chain_id(self) -> int:
        return int(self.call("eth_chainId", []), 16)

    def head(self) -> int:
        return int(self.call("eth_blockNumber", []), 16)


def failed_in_receipts(receipts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return the failed user transactions in one block's receipts (status 0, system txs skipped)."""
    failed = []
    for receipt in receipts or []:
        if str(receipt.get("type", "")).lower() in SYSTEM_TX_TYPES:
            continue
        if str(receipt.get("status", "")).lower() in {"0x0", "0x00", "0"}:
            failed.append(receipt)
    return failed


def scan_failures(
    rpc: Rpc,
    *,
    head: int,
    max_blocks: int,
    want: int,
    batch_size: int = 40,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Walk back from ``head`` until ``want`` failed transactions are found or ``max_blocks`` are read.

    ``want=0`` means no limit. Returns the failed receipts, newest first, and scan counters.
    """
    found: list[dict[str, Any]] = []
    stats = {"blocks_read": 0, "transactions_read": 0, "first_block": head, "last_block": head}
    upper = head
    lower_limit = max(0, head - max_blocks + 1)
    while upper >= lower_limit and (not want or len(found) < want):
        lower = max(lower_limit, upper - batch_size + 1)
        numbers = list(range(upper, lower - 1, -1))
        results = rpc.batch("eth_getBlockReceipts", [[hex(n)] for n in numbers])
        for number, receipts in zip(numbers, results):
            if isinstance(receipts, RpcError):
                raise receipts
            stats["blocks_read"] += 1
            stats["transactions_read"] += sum(
                1 for r in receipts or [] if str(r.get("type", "")).lower() not in SYSTEM_TX_TYPES
            )
            stats["last_block"] = number
            for receipt in failed_in_receipts(receipts):
                found.append(receipt)
        upper = lower - 1
    return found[:want] if want else found, stats


@dataclass
class Explorer:
    """Blockscout v2 API. Used only for the decoded revert reason of one transaction."""

    base_url: str
    timeout: float = 30.0

    def transaction(self, tx_hash: str) -> dict[str, Any] | None:
        url = f"{self.base_url.rstrip('/')}/api/v2/transactions/{tx_hash}"
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                return json.loads(response.read())
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
            return None


def explorer_revert(detail: dict[str, Any] | None) -> dict[str, Any]:
    """Pull the revert facts out of a Blockscout transaction detail."""
    if not detail:
        return {"available": False}
    reason = detail.get("revert_reason")
    out: dict[str, Any] = {"available": True, "result": detail.get("result"), "raw": None, "text": None}
    if isinstance(reason, dict):
        out["raw"] = reason.get("raw")
        params = reason.get("parameters") or []
        for param in params:
            if param.get("type") == "string":
                out["text"] = param.get("value")
                break
        if out["text"] is None and reason.get("method_call"):
            out["text"] = reason.get("method_call")
    elif isinstance(reason, str):
        out["text"] = reason
    return out
