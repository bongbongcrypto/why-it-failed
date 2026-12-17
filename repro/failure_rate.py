"""How often transactions fail on Cortensor's chain: count them over the newest blocks of the public RPC.

Run: python repro/failure_rate.py [blocks]     (default 360; standard library only, no key)
"""

from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from wif.chain import Rpc, scan_failures  # noqa: E402

RPC = "https://mainnet1-rpc.cortensor.org"


def main() -> int:
    blocks = int(sys.argv[1]) if len(sys.argv) > 1 else 360
    rpc = Rpc(RPC)
    failed, stats = scan_failures(rpc, head=rpc.head(), max_blocks=blocks, want=0)
    print(f"chain {rpc.chain_id()}, read {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC")
    print(f"blocks {stats['last_block']} to {stats['first_block']} ({stats['blocks_read']} blocks)")
    print(f"user transactions {stats['transactions_read']}, failed {len(failed)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
