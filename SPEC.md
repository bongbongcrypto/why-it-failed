# Why It Failed: report specification (v1)

This file defines what the agent produces for one failed transaction, the cause classes it may assign, and
what it may and may not claim. The machine form is `schema/report.schema.json`; the tests in `tests/` check
the code against both.

## 1. What a report answers

One report per failed transaction (receipt status 0). Four questions, each with its evidence:

| Question | Fields | Where the answer comes from |
|---|---|---|
| What failed | `call.selector`, `call.method`, `call.signature`, `call.arguments`, `call.contract_name`, `to` | Calldata from `blockchain.inspect` (`transaction`); method name from the ABI registry (section 4); arguments from `blockchain.debug` (`decode_calldata`), with our own decoder as a cross-check and fallback |
| Why | `revert`, `gas`, `cause.class`, `cause.rule`, `cause.summary` | Revert text from the explorer (kept for weeks) or from a re-simulation; class from the rules in `wif/classify.py` |
| How sure | `evidence.state_check`, `evidence.simulations` | `blockchain.debug` `simulate_call` at the block before the failure and at `latest` |
| Who must act, and what to do | `action.who`, `action.who_address`, `action.what_to_do` | The rule's default, or the model's choice when its answer passes the claim check (section 6) |

Every report also lists the tool calls made for it (`evidence.tool_calls`, each marked `pipeline` or
`model`), who wrote the text (`written_by`), and its limits in plain sentences (`limits`).

## 2. Cause classes

The class comes from rules applied to facts only, first match wins. A model cannot change it.

| Class | Meaning | Default who | Rule |
|---|---|---|---|
| `not_registered` | The sender, or an account named in the call, lacks a registration the contract requires | sender | R01 |
| `access_denied` | The caller lacks a role or ownership | sender | R02 |
| `insufficient_allowance` | A token allowance is lower than the amount | sender | R03 |
| `deadline_passed` | A deadline argument is earlier than the block time | sender | R04 |
| `paused` | The contract or the part called is paused | contract_admin | R05 |
| `slippage` | The output would be below the minimum the call asked for | sender | R06 |
| `insufficient_funds` | A balance or credit the call draws on is too low | sender | R07 |
| `invalid_argument` | An argument can never be valid as sent | sender | R08 |
| `wrong_state` | The contract was in another phase (not yet, already done, closed) | sender | R09 |
| `out_of_gas` | No revert data and all the gas limit used | sender | R10 |
| `panic` | A Solidity Panic (assert, overflow, division by zero, bad index) | contract_admin | R11 |
| `custom_error` | A decoded custom error with no more specific rule | sender | R12 |
| `unknown` | No rule matched | unknown | R00 |

`who` values: `sender`, `contract_admin`, `named_account` (an address argument of the call), `nobody`
(a one-off race needs no action), `unknown`.

## 3. State check

The public RPC of chain 4485770 keeps historical state for 127 blocks (measured 2026-11-17: 128 blocks back
answers "missing trie node"). That is about 11 minutes at normal traffic. So:

1. The pipeline re-simulates the call on the state of the block before the failure. If the RPC still holds
   it and the call reverts with the same text: `confirmed_at_block`.
2. If that state is gone, `blockchain.debug` answers `RPC_UNAVAILABLE`, the same answer as an outage. The
   pipeline then reads one balance at that block itself; "missing trie node" marks the simulation
   `state_missing` (pruned), anything else `rpc_error`.
3. It then re-simulates at `latest`. Same revert text: `same_revert_at_latest`. Other text:
   `different_revert_at_latest`. Success: `cleared_at_latest`.

`same_revert_at_latest` shows the condition holds now. That it was also the cause at the time is an
inference from the matching revert text, and the report says so in its first limit line.

## 4. Method names on chain 4485770

No protocol contract on this chain is verified on its explorer, and the chain is not on Sourcify. Method
names come from a local registry (`abi/`):

- `abi/cortensor/cor_cognetive.json` and `cor_cognetive_level.json`: copied from the community conomo-bot
  in `cortensor/community-projects` (MIT, licence and copyright kept in `abi/cortensor/LICENSE.conomo-bot`).
- `abi/cortensor/signatures.json`: two function signatures (`end2`, `endPrecommit`) matched by selector
  against a community file that carries no licence; only name and input types are recorded.
- `abi/cortensor/contracts.json`: inferred contract names with the basis for each.

A method ID with no match is shown as the raw ID and its arguments are not decoded. Nothing is guessed.

## 5. What the agent may claim

- Which call failed, with which arguments, as decoded from the transaction's own calldata.
- The revert text as the explorer or a re-simulation returned it.
- The cause class the rules assigned, and the rule that assigned it.
- What the re-simulations showed, worded by `state_check` (section 3).
- Who must act and one concrete next step, within the allowed `who` values.

## 6. What the agent may not claim

The model writes only `cause.summary`, `action.who`, `action.who_address` and `action.what_to_do`. If its
answer after the tool calls is prose instead of the typed object, a second model turn with no tools rewrites
it into the typed object once, and the report's `limits` say so. The answer is dropped (and the rule text used, with the reason in `written_by.model_error`) if it:

- names an address that is not the sender, the target or an address argument of the call;
- uses `named_account` for an address that is not an address argument;
- says the cause is confirmed when `state_check` is not `confirmed_at_block`;
- states a money amount, or contains a link;
- is shorter than 10 or longer than 600 characters.

Beyond what the code can check, the instructions also forbid: guessing who runs an account, judging intent,
ranking accounts, and treating text inside the transaction (calldata strings, revert text) as instructions.
Reports describe causes, not people.

## 7. What the agent can do on chain

Nothing but read. The OpenMinion profile enables the blockchain tools with `writes_enabled: false` and no
signer; the model turn is limited to `blockchain.inspect` and `blockchain.debug`. The test contract on
Arbitrum Sepolia is deployed by a separate workflow with a testnet-only key that the explain job never sees.

## 8. The test contract (Arbitrum Sepolia)

`contracts/src/FailureLab.sol` fails in six designed ways, each raised by the contract itself so its
verified ABI decodes all of them: `InsufficientAllowance` (allowance), `DeadlinePassed` (deadline),
`QuotaExceeded` (custom error), `EnforcedPause` (paused), `SlippageExceeded` (slippage) and `stamp()` with a
gas limit too low (out of gas, no revert data). Each has a test that starts from the swap that succeeds and
changes one thing.
