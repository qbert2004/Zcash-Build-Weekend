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
2. **Coded rules** run first: approved recipients only, plus limits per payment, per day, per week,
   per recipient and on the number of payments.
3. **AI** then looks for what rules miss: pressure, a purpose that does not fit the recipient, one payment
   split into parts. It can only turn a yes into a no.
4. ThirdKey reserves the amount in its ledger and then signs its FROST share, or refuses with a reason.

Adding a recipient takes two people and starts a 24-hour wait. Either person can freeze the key at once.
Turning it back on takes both.

## The website

| Page | What it is for |
|---|---|
| Public page | What the key does, what a thief gets, the price |
| Overview | Shielded balance read by the key itself, how much of the limits is used, latest payments |
| Payments | Every decision with its reason, what became of the payment, the transaction id |
| Recipients | Approved addresses. One person asks, the other confirms |
| Rules and fee | Limits, AI state, paid until |
| Activity log | Hash-chained list of every action |
| Attack lab | Demo vault only: run ordinary payments and attacks with a button and watch each key sign or refuse |

**Freeze now** is on every page of the panel.

## Paid in ZEC

The vault pays for its third key from its own shielded balance. ThirdKey reads the vault through its own
member, so it sees the fee payment on the chain by itself and extends the paid period. No account, card or
invoice is involved.

If the fee is overdue, the key signs nothing except the fee. The two people can still pay together, so the
service can never hold the treasury hostage. The fee address goes through the same two-person approval and the
same limits as any other recipient. Leave `THIRDKEY_FEE_ADDRESS` empty to run your own key for free.

## Tested attacks

`scripts/live/live_test.sh` runs real Zafe members, real FROST shares and real shielded transactions on a
local Zcash chain (regtest). The AI in this test is a stub that calls **every** payment clean, so the result
shows what the coded rules stop by themselves.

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
| AI | Nothing is enforced. It can only add a refusal |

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
bash scripts/live/demo.sh           # starts a vault with 20 test ZEC, then in a second terminal:
python -m thirdkey demo-data/demo.env   # website at http://127.0.0.1:8010
```

Open the website and choose **Try to rob the test vault**. The attack lab walks through the setup, then every
button starts a real payment on the local chain. A script presses the director's and the accountant's buttons
in their Zafe members. The keys, signatures and shielded transactions are real. **Skip 24 hours** moves
ThirdKey's own clock so you do not have to wait for the cooling-off period, and the move is written to the
activity log.

In a demo vault you choose a person without a code, so one viewer can play both. With any other settings the
sign-in codes are required and the attack lab, the clock and the one-click sign-in do not exist.

Start the demo with `DEMO_AI=off` to use the coded rules only. The panel then says so, and so does every
decision.

`scripts/eval_ai.py` measures the AI reviewer on 12 labelled payments with real Overpay credits.

## Overpay

Both parts of the project buy AI from the [Overpay inference API](https://overpay.com/docs/services/inference)
through one client, `app/overpay_client.py`. ThirdKey tries two backup models if the first one fails.

| Where | What the AI does | If Overpay does not answer |
|---|---|---|
| ThirdKey, `thirdkey/reviewer.py` | Second look at a payment that passed every rule. It can only refuse | No signature, the two people decide |
| ZecPay AI, `app/ai_service.py` | Turns a typed sale into an invoice, writes the receipt text | The merchant enters the total. No price is guessed |

On 19 December 2026 ZecPay AI got three paid answers through this client, for $0.00036 in total. On 20 December
Overpay accepted our token but rejected every order, see [Limitations](#limitations).

## Privacy and security

- The AI never receives addresses. Emails, phone numbers and long keys are cut from memos. Recipient names,
  amounts and the rest of the memo **are** sent to Overpay, so do not put personal names there.
- No AI answer means no signature. The two people decide. `THIRDKEY_AI=off` is a separate, visible choice:
  coded rules only, nothing sent to Overpay.
- The amount is reserved before signing, so a crash cannot leave a signature uncounted.
- Memos are untrusted text. A memo that fools the AI still meets the same limits.
- The audit log is hash-chained, so a later edit shows up in the panel.

## Limitations

- **The AI reviewer's accuracy is not measured yet.** On 20 December 2026 Overpay rejected every inference
  order we placed with `upstream_unavailable`, on three models from different vendors, and charged nothing. What we did confirm live is the failure
  path: without an AI answer the payment was refused.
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
settings). The running cost is mostly the AI review. It runs only on payments that already passed every rule,
so blocked attempts cost nothing, and the number of payments per day is capped. Overpay reports the charge for
each answer and ThirdKey stores it with the decision. On 19 December ZecPay, with the same client
and default model, paid about $0.0001 per AI call ([details](docs/ZECPAY.md)). ThirdKey's prompt is longer and
its cost is not measured yet, so the fee is an example and not a calculated price.

## Existing work and AI assistance

- Vault, key generation, FROST signing and transaction checks come from
  [Zafe](https://github.com/zafe-cash/zafe) (MIT or Apache-2.0), which builds on the Zcash Foundation's FROST
  libraries and librustzcash. Our change to it is the patch above
  (its license: `scripts/live/ZAFE-LICENSE-MIT`).
- The local chain is [ths](https://github.com/zcashlabs/thus-spoke-zakura) (MIT).
- Ours: `thirdkey/` (rules, ledger, AI review, signer link, panel), the live tests and the Overpay client.
- `app/` is ZecPay AI, the team's merchant checkout with real testnet payments and refunds. It has its own
  documentation in [docs/ZECPAY.md](docs/ZECPAY.md). ThirdKey shares its Overpay client.
- A significant part of the code and this text was generated with Claude (Anthropic) under the team's
  direction.

What the team decided and did:

- Chose the problem. We started with a checkout, dropped an idea about verifying documents, and added ThirdKey,
  which was Amirkhan's idea.
- Set the rules the code must follow: the shop's website must never be able to spend, test money only, and the
  AI may refuse a payment but never approve one past the limits.
- Set up the Overpay account, its credits and the testnet coins used in the checks.
- Found while trying the checkout that it made up prices when the AI was down, and had it fixed. Now it asks
  the merchant for the total.

## Team and submission

| | |
|---|---|
| Sanzhar Mussainov | Zcash payments: testnet wallets, watch-only site, refunds, sales report |
| Amirkhan Zhanbosynov | ThirdKey: rules, signer, website and attack lab; first version of ZecPay AI |
| Akberen Boribek | Demo and submission |
| Islam Mukhambetkali | User testing |
| Demo video | *add Telegram link* |
| Commit | *add the full hash in the submission form* |
