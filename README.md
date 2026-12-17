# Why It Failed

An OpenMinion agent that reads failed transactions on Cortensor's own chain (Mainnet Full, chain 4485770)
and says in plain words which call failed, with which arguments, why, and who has to do what.

Work in progress for Cortensor Hackathon #5. The report format, cause classes and the limits on what the
agent may claim are in [SPEC.md](SPEC.md).

## How it works

1. **Find failures.** Receipts are read block by block from the public RPC (`eth_getBlockReceipts`,
   status 0, the per-block system transaction skipped), or hashes are given by hand.
2. **Collect facts with OpenMinion's blockchain tools** on the explicit network (`rpc_url` + `chain_id`
   4485770, writes disabled, no signer): `blockchain.inspect` for the transaction and receipt,
   `blockchain.debug` to decode the calldata with the ABI from the local registry and to re-simulate the
   call before its block and at `latest`. The explorer gives the decoded revert text. While the public RPC
   still keeps the state (a short recent window, about 10 to 30 minutes when measured), our own read-only client also reads the call trace
   (`debug_traceTransaction` with the `callTracer`) to show where inside the transaction the failure most
   likely started, inferred from revert data passed up unchanged (`wif/trace.py`, SPEC.md section 3a). All
   traces and facts are read before the first model turn.
3. **Classify** with fixed rules (`wif/classify.py`): one cause class per failure, or `unknown`.
4. **Model turn.** An OpenMinion `Agent` limited to `blockchain.inspect` and `blockchain.debug`, with typed
   output, reads the evidence, checks it with the tools, and writes who must act and what to do. A prose
   answer gets one rewrite into the typed form by a second model turn without tools (not when the runtime itself stopped the turn). The answer is published
   only if it passes the claim check in SPEC.md section 6; otherwise the rule text is used and the report
   says why.
5. **Report**: JSON validated against `schema/report.schema.json`, plus a Markdown view.

## Run it

Everything runs in GitHub Actions; nothing needs installing locally.

- `explain` (Actions, run by hand): installs pinned OpenMinion 0.1.22 from a hash lock, starts a small open
  model on the runner (no key), and explains the latest failures. With a key added to the `model`
  environment, choose `gemini`, `groq` or `cortensor-portal` instead (only that provider's key reaches the
  step). A run with a model is red unless a model-written report backed by working tool calls exists;
  `no_model` runs the pipeline alone in a few minutes.
  Every report, the run summary and each raw tool answer are also printed as marked log lines carrying a
  number drawn at the start of the run (`wif/logmark.py`), so a later job can read them back from the log.
- `archive` (by hand, given an `explain` run id): reads that finished run's log through the GitHub API and
  keeps its reports on the `data` branch: `reports/<tx>.json`, `index.json` (by cause class, no account
  fields), `board.json` (the last hour by block time, or "No failures in the last hour.") and `runs.json`
  (the run ledger). Each run also picks up finished `explain` runs the ledger lacks. It is the only job
  with write permission, and it has no environment and no secret.
- `ci` (every push): unit tests on recorded real failures, the hash-lock check, workflow guards (pinned
  actions, no input or secret pasted into a script, no outsider triggers, no unapproved schedule, write
  permission only in a job with no environment and no secret).
- `contracts` (when contract or deploy-guard files change): Foundry tests of the Arbitrum Sepolia test
  contract, and the deploy guard tested on local anvil chains.
- `audit` (by hand): prints two OpenMinion dependencies for a static read, and checks that OpenMinion's
  per-turn tool allowlist refuses tools outside it.
- `deploy-testnet` (by hand, main branch only, testnet key only): deploys and verifies the test contract,
  only from a fresh testnet-only account whose address is set in the repo variable
  `TESTNET_DEPLOYER_ADDRESS`.

## Prior art and sources

- Block explorers already show the revert text of a failed transaction (Cortensor's explorer is a
  Blockscout instance and returns it decoded). This project adds the method name, the arguments, the
  re-simulation, the cause class and who must act.
- Transaction debuggers for public chains (simulation and trace viewers) do this with traces on chains
  they support. The public RPC of chain 4485770 answers `debug_traceTransaction` only for about the last half
  hour, so this agent reads the call trace when it can and otherwise works from the top-level call.
- Method names: ABI files from the community conomo-bot in `cortensor/community-projects` (MIT), see
  `abi/cortensor/`.
- OpenMinion (Apache-2.0) is used as published on PyPI, pinned by hash.

## Licence

MIT, see [LICENSE](LICENSE). Files under `abi/cortensor/` keep their own licence notice.
