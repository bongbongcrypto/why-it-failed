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
`model`; every tool the model called is listed, including any outside its allowlist), who wrote the text
(`written_by`), and its limits in plain sentences (`limits`).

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

1. The pipeline re-simulates the call on the state of the block before the failure (the end of block N-1,
   not the point inside block N just before the transaction). If the RPC still holds it:
   - the call reverts with the same text: `confirmed_at_block`;
   - it reverts with another text: `different_revert_at_block`;
   - it succeeds: `succeeded_before_block`. Something inside the failure's own block made it fail: most
     likely an earlier transaction in that block, or the new block's time or number. Which one is not
     shown (no trace methods), so the report words it as an inference. For a `wrong_state` failure the
     default becomes `who = nobody` with a "re-read the state before sending if it repeats" step.
2. If that state is gone, `blockchain.debug` answers `RPC_UNAVAILABLE`, the same answer as an outage. The
   pipeline then reads one balance at that block itself; "missing trie node" marks the simulation
   `state_missing` (pruned), anything else `rpc_error`.
3. Only then it re-simulates at `latest`. Same revert text: `same_revert_at_latest`. Other text:
   `different_revert_at_latest`. Success: `cleared_at_latest`.

The first limit line says what the block simulation really returned: "no longer kept by the public RPC"
only for `state_missing`, "failed with an RPC error" for `rpc_error`. `same_revert_at_latest` shows the
condition holds now. That it was also the cause at the time is an inference from the matching revert text,
and the first limit line says so.

Known gap: for a custom error the explorer's text and the simulation's text are built differently, so
`confirmed_at_block` is not yet reachable for custom errors (Arbitrum Sepolia path, not built yet).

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
it into the typed object once, with its own time budget (900 s), and the report's `limits` say so. If
OpenMinion itself ended the turn (a stop code in the session store, for example repeated identical tool
calls), the text it returns is the runtime's notice, not an answer: there is no rewrite, and the rule text is
used with the stop code in `written_by.model_error`. The answer is dropped (and the rule text used, with the reason in `written_by.model_error`) if it:

- names an address that is not the sender, the target or an address argument of the call;
- uses `named_account` for an address that is not an address argument;
- claims the cause is confirmed, verified or proven (the forms confirms, confirmed, confirming,
  verified, verifies, proves, proved, proven; not negated) when `state_check` is not
  `confirmed_at_block` (an instruction such as "verify the node is registered" is allowed);
- states a money amount (a `$` sum, USD, or a number next to a token unit: ETH, ether, wei, gwei, COR,
  USDC, USDT, DAI, LAB; "0 tokens" is a count, not an amount), or contains a link (`http(s)://`, `www.`, a bare domain or `name.tld/path`);
- is shorter than 10 or longer than 600 characters;
- comes from a turn in which the model called any tool outside its allowlist (the run then also fails).
  Both turns count: the rewrite turn is stored under its own session and read back the same way.

An address named through `named_account` comes from the call's own arguments, which the sender wrote. The
report says so in a limit line: the account is named in the call, not verified as responsible.

Text from the chain (revert text, string arguments) is cut to 200 characters before it reaches the model,
and decoded arguments are limited to 64 KB (larger calls are reported without decoded arguments). In the
report the revert text is cut to 500 characters, with a limit line. The Markdown view escapes Markdown and
HTML in every chain- or model-written value and renders no link from them.

Beyond what the code can check, the instructions also forbid: guessing who runs an account, judging intent,
ranking accounts, and treating text inside the transaction (calldata strings, revert text) as instructions.
Reports describe causes, not people.

## 7. What the agent can do on chain

Nothing but read. The OpenMinion profile enables the blockchain tools with `writes_enabled: false` and no
signer; the model turn is limited to `blockchain.inspect` and `blockchain.debug` by OpenMinion's per-turn
tool allowlist (`audit` workflow, `allowlist` job, checks the refusal at the pinned version). OpenMinion
0.1.22 still loads its other tool families (about 109 tools); its config has no switch to leave them out,
so the allowlist is the limit, and every model tool call is read back from the session store and checked
against it after the turn (the rewrite turn has an empty allowlist and is read back too). Only the chosen provider's key is passed to the explain step. The test contract
on Arbitrum Sepolia is deployed by a separate workflow with a testnet-only key that the explain job never
sees; that workflow refuses a key whose address is not the repo variable `TESTNET_DEPLOYER_ADDRESS`, that
was ever used on Arbitrum One or Ethereum, or that holds more than 0.2 test ETH.

## 8. The test contract (Arbitrum Sepolia)

`contracts/src/FailureLab.sol` fails in six designed ways. Every revert a visitor can cause through
`swap()` is raised by the contract itself, before it calls the token, so its verified ABI decodes all of
them: `DeskAllowanceTooLow` (allowance; its twin `DeskBalanceTooLow` covers a visitor who approved but holds
too little LAB, the likely first try without the faucet), `DeadlinePassed` (deadline), `QuotaExceeded`
(custom error), `EnforcedPause` (paused: desk 1 is paused for good) and `SlippageExceeded` (slippage). The
desk's errors use names the token does not use, so a test cannot pass on the token's revert. The sixth is
`stamp()` with a gas limit set by hand too low (out of gas, no revert data). The Foundry test shows that only
for an inner call with 200,000 gas; a top-level transaction on Arbitrum Sepolia also pays for L1 data and
wallets estimate gas, so the visitor sets the limit by hand, and the real failure is checked on the testnet
after deployment. There is no admin and no pause switch: the deploy key has no power over the lab after
deployment. Each refusal has a test that starts from the swap that succeeds and changes one thing.
