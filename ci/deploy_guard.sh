#!/usr/bin/env bash
# Refuses to deploy unless the key in DEPLOYER_KEY belongs to a fresh, testnet-only account:
#  - its address equals EXPECTED_ADDRESS (the repo variable TESTNET_DEPLOYER_ADDRESS, set by the owner),
#  - it has never sent a transaction and holds nothing on Arbitrum One and Ethereum mainnet,
#  - it holds some test ETH on Arbitrum Sepolia, but no more than MAX_SEPOLIA_WEI.
# Read-only calls only. RPC URLs come from env so the test (ci/test_deploy_guard.sh) can point them
# at local anvil chains.
set -euo pipefail

SEPOLIA_RPC="${SEPOLIA_RPC:-https://sepolia-rollup.arbitrum.io/rpc}"
ARB1_RPC="${ARB1_RPC:-https://arb1.arbitrum.io/rpc}"
ETH_RPC="${ETH_RPC:-https://ethereum-rpc.publicnode.com}"
MAX_SEPOLIA_WEI="${MAX_SEPOLIA_WEI:-200000000000000000}"

refuse() { echo "REFUSED: $*"; exit 1; }

test -n "${DEPLOYER_KEY:-}" || refuse "TESTNET_DEPLOYER_KEY is not set"
expected=$(printf '%s' "${EXPECTED_ADDRESS:-}" | tr 'A-F' 'a-f')
[[ "$expected" =~ ^0x[0-9a-f]{40}$ ]] || refuse "TESTNET_DEPLOYER_ADDRESS is not set to an address"

chain=$(cast chain-id --rpc-url "$SEPOLIA_RPC")
test "$chain" = "421614" || refuse "test RPC is chain $chain, not 421614"

deployer=$(cast wallet address --private-key "$DEPLOYER_KEY" | tr 'A-F' 'a-f')
test "$deployer" = "$expected" || refuse "deployer $deployer is not TESTNET_DEPLOYER_ADDRESS $expected"

for pair in "42161 $ARB1_RPC" "1 $ETH_RPC"; do
  want=${pair%% *}
  url=${pair#* }
  got=$(cast chain-id --rpc-url "$url")
  test "$got" = "$want" || refuse "mainnet check RPC is chain $got, not $want"
  nonce=$(cast nonce "$deployer" --rpc-url "$url")
  test "$nonce" = "0" || refuse "deployer $deployer has sent $nonce transaction(s) on chain $want; use a fresh testnet-only account"
  balance=$(cast balance "$deployer" --rpc-url "$url")
  test "$balance" = "0" || refuse "deployer $deployer holds $balance wei on chain $want; use a fresh testnet-only account"
done

balance=$(cast balance "$deployer" --rpc-url "$SEPOLIA_RPC")
test "$balance" != "0" || refuse "deployer has no test ETH on chain 421614"
python3 -c 'import sys; sys.exit(0 if int(sys.argv[1]) <= int(sys.argv[2]) else 1)' "$balance" "$MAX_SEPOLIA_WEI" \
  || refuse "deployer holds $balance wei on chain 421614, above the cap of $MAX_SEPOLIA_WEI wei"

echo "guard passed: deployer $deployer, $balance wei on chain 421614, unused on chains 42161 and 1"
