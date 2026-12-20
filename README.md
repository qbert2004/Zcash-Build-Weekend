# ThirdKey

**A third signature for a Zcash treasury that refuses suspicious payments.**

Primary category: Payments, Finance & Commerce. Challenge: Open for Business (Overpay). License: MIT.

## The problem

If one person holds the key to a company's ZEC, one stolen laptop empties the treasury, and shielded
transactions make the loss hard to trace. Shared control helps, but two people still approve what they are
shown, often in a hurry.

ThirdKey is the third member of a 2-of-3 vault:

| Who signs | What happens |
|---|---|
| Accountant + ThirdKey | Everyday payments inside the rules go out without waiting for the director |
| Director + accountant | Any payment. ThirdKey cannot block the two people |
| ThirdKey alone | Nothing. One share cannot spend |

## What it does

1. Someone proposes a payment in the vault.
2. ThirdKey checks approved addresses, base spending limits, freeze state and the active policy locally.
3. It reserves the amount and signs its FROST share, or refuses with a reason.

## AI Policy Studio

Open **AI Policy Studio** at `/policies` in the ThirdKey panel. The director can use two Overpay tools.

- **Compiler** converts short English or Russian policy instructions into proposed restrictions. Try
  `Require memo. One payment per recipient per day. At night from 22 to 6 UTC halve the limit.`
  or `После 2 отказов подряд пауза на 6 часов.`
- **Audit** reviews the active policy for conflicting requirements and operational tradeoffs.
  Findings are advisory. A suggested patch follows the same approval flow as compiler output.

Preview the exact prompt, then choose **Send to Overpay**. Only a limited vocabulary is accepted.
Digits in compiler instructions become references resolved locally. Unknown words block the request.
Audit shares configured rule values, daily count cap and rounded ratios of limits to the daily cap.
The prompt can reveal policy intent. Never enter transaction details, personal information or secrets.
ThirdKey does not send payment records, dates, recipient labels, addresses, memos or balances to the model.
The separate ZecPay application under `app/` has its own data flow.

Compare the entire proposed policy against the active version. The director submits the first approval.
The accountant signs in separately and confirms or rejects the exact stored proposal. The director can
withdraw it. These are two panel roles, separate from FROST signing. No model response can activate a rule.
An invalid response, unanswered question or unsupported instruction cannot produce a partially approved draft.
Overpay can misinterpret instructions. Both people should check every setting before approval.

Rules merge into the current configuration. Base limits, freeze and address approval always apply.
The new SQLite table is created on startup. Active and pending policies survive restarts.

| Field | Local effect |
|---|---|
| max_payments_per_payee_24h | Count distinct reserved or signed proposals per address over rolling 24 hours |
| require_memo | Require a nonblank memo on every output |
| night_hours_utc + night_limit_multiplier | Apply a factor from 0 through 1 to the proposal cap during [start, end) UTC |
| weekend_limit_multiplier | Apply on Saturday and Sunday UTC. Strictest overlapping factor wins |
| new_recipient_days + new_recipient_cap_pct | Cap rolling 24-hour total per newly active address at a percentage of the daily limit |
| cooloff_after_refusals + cooloff_hours | Pause the whole key after consecutive refusals, including fee payments |

Reservations reset the refusal streak. Approving a new version resets the streak but preserves any running pause.
Refusals during a pause do not extend it. A blocked retry stays reserved because a signature may already exist.
The signer can run without Overpay. This replaces the former per-payment model reviewer.

Adding a recipient takes two people and starts a 24-hour wait. Either person can freeze the key at once.
Turning it back on takes both.

## Paid in ZEC

The vault pays for its third key from its own shielded balance. ThirdKey reads the vault through its own
member, so it sees the fee payment on the chain by itself and extends the paid period. No account, card or
invoice is involved.

If the fee is overdue, the key signs nothing except the fee. The two people can still pay together, so the
service can never hold the treasury hostage. The fee address goes through the same two-person approval and the
same limits as any other recipient. Leave `THIRDKEY_FEE_ADDRESS` empty to run your own key for free.

## Tested attacks

`scripts/live/live_test.sh` runs real Zafe members, real FROST shares and real shielded transactions on a
local Zcash chain (regtest). The signer runs only local checks. The scenarios below cover the base configuration.

| Stolen accountant tries | Result |
|---|---|
| 0.01 ZEC to a new address | Refused, nothing sent |
| 5 × 0.4 ZEC to an approved address, after 0.65 ZEC that day, limit 1.5 | 2 sent, 3 refused |
| 0.01 ZEC after the key was frozen | Refused, nothing sent |
| Approving a new recipient alone | Refused by the panel (unit test and demo) |

In the same run the unpaid key refused 0.6 ZEC, signed its own 0.05 ZEC fee, saw it on the chain and started
working. With the key frozen, director and accountant still paid 2 ZEC themselves.

## Zcash

- Shielded payments in the Ironwood pool, so outsiders see neither the amounts nor the suppliers.
- Zcash shielded pools have no scripts or contracts, so spending rules cannot live on chain. ThirdKey puts
  them in front of one FROST share instead.
- On chain the result is one ordinary signature. Nothing shows that a vault or a policy exists.

| Enforced by | What |
|---|---|
| Zcash and FROST | Privacy, and that no single share can spend |
| ThirdKey's code | Recipients, limits, waiting period, freeze |
| AI | Drafts and audits policy. Both humans must approve changes |

## Run it

Needs Python 3.12 and, for the live parts, Linux or WSL with Rust and
[ths 0.5.1](https://github.com/zcashlabs/thus-spoke-zakura).

```bash
pip install -r requirements.txt pytest
pytest                              # unit tests, no network
cp .env.example .env                # add OVERPAY_TOKEN
```

Build Zafe with the small patch that prints proposals as JSON:

```bash
git clone https://github.com/zafe-cash/zafe && cd zafe
git checkout ecd72f77ad843e59536fe91f1c647fd8c166ffc1
git apply /path/to/this/repo/scripts/live/zafe-proposals-json.patch
cargo build --locked -p zafe-cli -p zafe-relay
cargo build --locked -p zafe-core --example vault_address --example attacker_address
```

Then, with `ZAFE_DIR` set to that folder and `THS` to the `ths` program:

```bash
bash scripts/live/live_test.sh      # automatic, about two minutes
bash scripts/live/demo.sh           # interactive, then in a second terminal:
python -m thirdkey demo-data/demo.env   # panel at http://127.0.0.1:8010
```

The demo writes both sign-in codes to `demo-data/demo.env`. Set `DEMO_AI=off` for a demo without AI tools,
or `THIRDKEY_AI=off` in a custom environment. Local policy enforcement remains enabled in both cases.
For a custom configuration run `python -m thirdkey .env` with the two role codes and Zafe command configured.

## Privacy and security

- The signer has no inference client. Policy Studio sends a prompt only on explicit director request.
- When Overpay is unavailable, approved rules still apply. Existing policies continue until superseded.
- The amount is reserved before signing, so a crash cannot leave a signature uncounted.
- The audit log is hash-chained, so a later edit shows up in the panel.

## Limitations

- AI responses are proposals. Offline tests use simulated responses. Check real Overpay availability before a demo.
- Experimental and unaudited, like the Zafe code under it. Tested on regtest only. Do not use real funds.
- If the accountant **and** the ThirdKey machine are both stolen, the attacker has two shares and no rule
  helps. Keep ThirdKey on its own machine.
- A stolen accountant can still send up to the limit to an already approved recipient.
- A refused payment holds its notes until the author cancels it, the director refuses it too, or it expires
  (7 days by default). A stolen account can use this to tie up funds, but not to take them.
- Someone with full access to the ThirdKey machine can rewrite the whole audit log.
- The panel has two fixed codes, no accounts, and listens on this computer only.

## Business model

A company pays a monthly fee in ZEC for a hosted third key (0.05 ZEC for 30 days in the demo, both are
settings). Overpay inference costs arise when a director compiles or audits rules. Payment volume does not trigger
inference calls. Actual costs and subscription margins have not been measured for Policy Studio.

## Existing work and AI assistance

- Vault, key generation, FROST signing and transaction checks come from
  [Zafe](https://github.com/zafe-cash/zafe) (MIT or Apache-2.0), which builds on the Zcash Foundation's FROST
  libraries and librustzcash. Our change to it is the patch above
  (its license: `scripts/live/ZAFE-LICENSE-MIT`).
- The local chain is [ths](https://github.com/zcashlabs/thus-spoke-zakura) (MIT).
- Ours: `thirdkey/` (rules, ledger, AI review, signer link, panel), the live tests and the Overpay client.
- `app/` is ZecPay AI, the team's merchant checkout with real testnet payments. It has its own
  documentation in [docs/ZECPAY.md](docs/ZECPAY.md). ThirdKey shares its Overpay client.
- A significant part of the code and this text was generated with Claude (Anthropic) under the team's
  direction.

## Team and submission

| | |
|---|---|
| Team | *add names* |
| Demo video | *add Telegram link* |
| Commit | *add the full hash in the submission form* |
