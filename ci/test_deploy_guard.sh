#!/usr/bin/env bash
# Tests ci/deploy_guard.sh against three local anvil chains (421614, 42161, 1). The key is anvil's
# own first development account, read from anvil's startup output; it is a public test key.
# Every refusal starts from the case that passes and changes one thing.
set -euo pipefail

dir="${RUNNER_TEMP:-/tmp}/guard-test"
mkdir -p "$dir"
anvil --chain-id 421614 --port 8545 > "$dir/sepolia.log" 2>&1 & p1=$!
anvil --chain-id 42161 --port 8546 > "$dir/arb1.log" 2>&1 & p2=$!
anvil --chain-id 1 --port 8547 > "$dir/eth.log" 2>&1 & p3=$!
trap 'kill $p1 $p2 $p3 2>/dev/null || true' EXIT
for port in 8545 8546 8547; do
  for _ in $(seq 1 50); do cast chain-id --rpc-url "http://127.0.0.1:$port" >/dev/null 2>&1 && break; sleep 0.2; done
done

key=$(grep -A4 "Private Keys" "$dir/sepolia.log" | grep -oE '0x[0-9a-f]{64}' | head -n 1)
echo "::add-mask::${key}"
address=$(cast wallet address --private-key "$key" | tr 'A-F' 'a-f')

export DEPLOYER_KEY="$key" EXPECTED_ADDRESS="$address"
export SEPOLIA_RPC=http://127.0.0.1:8545 ARB1_RPC=http://127.0.0.1:8546 ETH_RPC=http://127.0.0.1:8547
export MAX_SEPOLIA_WEI=200000000000000000

set_balance() { cast rpc anvil_setBalance "$address" "$2" --rpc-url "$1" >/dev/null; }
set_balance "$SEPOLIA_RPC" 0xb1a2bc2ec50000   # 0.05 ETH
set_balance "$ARB1_RPC" 0x0
set_balance "$ETH_RPC" 0x0

failures=0
# expect CODE LAST_LINE [NAME=value ...]: runs the guard with those env changes.
expect() {
  local want_code="$1" want_line="$2" out code
  shift 2
  set +e
  out=$(env "$@" bash ci/deploy_guard.sh 2>&1)
  code=$?
  set -e
  local last
  last=$(printf '%s\n' "$out" | tail -n 1)
  if [ "$code" = "$want_code" ] && [ "$last" = "$want_line" ]; then
    echo "ok   $want_line"
  else
    echo "FAIL want ($want_code) $want_line"
    echo "     got  ($code) $last"
    failures=$((failures + 1))
  fi
}

expect 0 "guard passed: deployer $address, 50000000000000000 wei on chain 421614, unused on chains 42161 and 1"

expect 1 "REFUSED: deployer $address is not TESTNET_DEPLOYER_ADDRESS 0x0000000000000000000000000000000000000001" \
  EXPECTED_ADDRESS=0x0000000000000000000000000000000000000001
expect 1 "REFUSED: TESTNET_DEPLOYER_ADDRESS is not set to an address" EXPECTED_ADDRESS=
expect 1 "REFUSED: TESTNET_DEPLOYER_KEY is not set" DEPLOYER_KEY=
expect 1 "REFUSED: test RPC is chain 42161, not 421614" "SEPOLIA_RPC=$ARB1_RPC"

set_balance "$SEPOLIA_RPC" 0xde0b6b3a7640000   # 1 ETH, over the cap
expect 1 "REFUSED: deployer holds 1000000000000000000 wei on chain 421614, above the cap of 200000000000000000 wei"
set_balance "$SEPOLIA_RPC" 0x0
expect 1 "REFUSED: deployer has no test ETH on chain 421614"
set_balance "$SEPOLIA_RPC" 0xb1a2bc2ec50000

set_balance "$ARB1_RPC" 0x1
expect 1 "REFUSED: deployer $address holds 1 wei on chain 42161; use a fresh testnet-only account"
set_balance "$ARB1_RPC" 0x0

# Last, because a sent transaction cannot be undone on this chain: one transfer on "mainnet".
set_balance "$ETH_RPC" 0xde0b6b3a7640000
cast send --private-key "$key" --rpc-url "$ETH_RPC" 0x0000000000000000000000000000000000000002 --value 1 >/dev/null
set_balance "$ETH_RPC" 0x0
expect 1 "REFUSED: deployer $address has sent 1 transaction(s) on chain 1; use a fresh testnet-only account"

if [ "$failures" -ne 0 ]; then
  echo "$failures deploy guard case(s) failed"
  exit 1
fi
echo "deploy guard: all cases passed"
