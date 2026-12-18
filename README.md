# Why It Failed

An OpenMinion agent that reads failed transactions on Cortensor's own chain (Mainnet Full, chain 4485770)
and says in plain words which call failed, with which arguments, why, and who has to do what.

Built for Cortensor Hackathon #5. In a scan of 2,000 blocks on 2026-12-17, 317 of 2,001 user transactions had
failed ([record](repro/failure_rate-2026-12-17.txt), [script](repro/failure_rate.py)). The explorer shows their revert text, but not the method name, because the protocol contracts are not
verified there. A node operator or app builder sees `0x51e1ba76` and "The task is already ended", and still has
to work out which call that was and what to change.

## One real result

Run [49947161970](https://github.com/bongbongcrypto/why-it-failed/actions/runs/49947161970), transaction `0x6410b9f3...1976`, written by the model after its own receipt check:

| Question | Answer |
|---|---|
| Which call | `SessionQueue.end2(sessionId=172, taskId=2378, forceEnd=true)` |
| Why | "The task is already ended" (class `wrong_state`) |
| How sure | The same call, re-run on the state just before its block, gave the same revert |
| Where | In the top-level call itself, from the call trace |
| Who must act | The sender |
| What to do | Check the task state before calling `end2`, and filter out repeated completion triggers |

Full report: [Markdown](examples/report-0x6410b9f3.md), [JSON](examples/report-0x6410b9f3.json).

## For judges

- **Demo video (3 min):** https://youtu.be/KtuDZQhW8C0
- **Submission:** [pull request](https://github.com/cortensor/community-projects/pull/245), [DoraHacks BUIDL](https://dorahacks.io/build/55188)
- **Findings:** [Building Blocks Tested](docs/BUILDING-BLOCKS-TESTED.md) (every model run, failed ones
  included) and [What We Learned](docs/WHAT-WE-LEARNED.md).
- **Quickest check, no model and no key:** `repro/pruned_block.py` shows one OpenMinion 0.1.27 problem in
  about 15 seconds (recorded in run [49951855335](https://github.com/bongbongcrypto/why-it-failed/actions/runs/49951855335)). On Linux x86_64 with CPython 3.12:
  ```bash
  bash ci/install-openminion.sh ci/openminion-0.1.27.lock.txt
  .venv/bin/python repro/pruned_block.py
  ```
- **Archived reports and the run ledger:** the [data branch](https://github.com/bongbongcrypto/why-it-failed/tree/data).
- **The pipeline without a model:** the commands under "On your own machine" below.
- **Report format, cause classes and what the agent may not claim:** [SPEC.md](SPEC.md).

## How it works

1. **Find failures.** Receipts are read block by block from the public RPC (`eth_getBlockReceipts`,
   status 0, the per-block system transaction skipped), or hashes are given by hand.
2. **Collect facts with OpenMinion's blockchain tools** on the explicit network (`rpc_url` + `chain_id`
   4485770, writes disabled, no signer): `blockchain.inspect` for the transaction and receipt,
   `blockchain.debug` to decode the calldata with the ABI from the local registry and to re-simulate the
   call before its block and at `latest`. The explorer gives the decoded revert text. While the public RPC
   still keeps the state (about half an hour when measured on 2026-12-17), our own read-only client also reads the call trace
   (`debug_traceTransaction` with the `callTracer`) to show where inside the transaction the failure most
   likely started, inferred from revert data passed up unchanged (`wif/trace.py`, SPEC.md section 3a). All
   traces and facts are read before the first model turn.
3. **Classify** with fixed rules (`wif/classify.py`): one cause class per failure, or `unknown`.
4. **Model turn.** An OpenMinion `Agent` limited to `blockchain.inspect` and `blockchain.debug`, with typed
   output, reads the evidence, checks it with the tools, and writes who must act and what to do. An answer that
   is not in the typed form gets one rewrite by a second model turn without tools (not when the runtime itself
   stopped the turn). The answer is published only if it passes the claim check in SPEC.md section 6; otherwise the rule text is used and the report
   says why.
5. **Report**: JSON validated against `schema/report.schema.json`, plus a Markdown view.

## The OpenMinion SDK workflow

| Step | OpenMinion part | Code |
|---|---|---|
| Configure | `openminion setup --no-chat`, then an explicit read-only network and action policy in `agents.json` | `wif/omconfig.py` |
| Collect facts | `APIRuntime.from_config_path` and `execute_tool_run` with `blockchain.inspect` and `blockchain.debug` | `wif/agent.py`, `RuntimeGateway` |
| Reason | `Agent(tools=[...], forced_tools=["blockchain.inspect"], output_type=...)`, one turn per failure | `wif/agent.py`, `model_turn` |
| Repair the form | a second `Agent(tools=[], output_type=...)` turn, only if the first answer is not typed | `wif/agent.py` |
| Check | the session store is read to count the model's own tool calls; a report without one is not accepted as model-written by the run's kill check | `wif/omtrace.py`, `kill_check` in `wif/__main__.py` |

The cause class comes from fixed rules, not from the model. The model says who must act and what to do.

## Run it

Everything runs in GitHub Actions; nothing needs installing locally.

To run it in a fork, enable Actions, create an environment named `model`, and add a secret `GEMINI_API_KEY`
to it (the free tier is enough for about one report at a time). Then start `explain` with provider `gemini`.

- `explain` (Actions, run by hand): installs pinned OpenMinion 0.1.22 from a hash lock and explains the latest
  failures, with a hosted model (one key) or a small open model on the runner (no key). For a hosted one, add
  its key to the `model` environment and choose `gemini`, `groq` or `cortensor-portal` (only that provider's
  key reaches the step). A run with a model is red unless a model-written report backed by working tool calls exists;
  `no_model` runs the pipeline alone in a few minutes.
  Every report, the run summary and each raw tool answer are also printed as marked log lines carrying a
  number drawn at the start of the run (`wif/logmark.py`), so a later job can read them back from the log.
- `repro` (by hand): reproduces finding BB-1 on OpenMinion 0.1.27, with no model and no key.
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

## On your own machine

The same commands the workflow runs, for Linux x86_64 with CPython 3.12, such as Ubuntu 24.04 (the lock file is made for it):

```bash
bash ci/install-openminion.sh
.venv/bin/python -m wif explain --provider local --model local-model --no-model --max-failures 1 --lookback-blocks 200 --out reports
```

This finds the latest failure, reads it with OpenMinion's tools and writes a report by fixed rules. For a
model-written one, set `GEMINI_API_KEY` and use `--provider gemini` without `--model` and `--no-model`. The
traced call and the re-run need a recent failure: the public RPC keeps about half an hour of state.

## Limits

- Use a hosted model for advice you act on. Of the small local models tried on a 2-CPU runner, one finished a
  report backed by its own tool call (about 26 minutes): it got the cause right and wrongly said nobody has to act. A report now says when
  the model and the fixed rule disagree like that; the run table has each case.
- All live failures checked so far started in the top-level call. Nested failures are covered by tests with
  made-up traces only.
- Contract and method names come from matching method IDs, because no protocol contract is verified.
- Cortensor Portal is wired in as a provider but untested: we had no access.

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
