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

It is for small companies, clubs and funds that keep ZEC together and have no security team.

## What it does

1. Someone proposes a payment in the vault.
2. **Coded rules** run first: approved recipients only, plus limits per payment, per day, per week,
   per recipient and on the number of payments.
3. **Optional local AI** then looks for what rules miss: pressure, a purpose unlike earlier payments to the same recipient, one
   payment split into parts. It can only turn a yes into a no.
4. ThirdKey reserves the amount in its ledger and then signs its FROST share, or refuses with a reason.
5. After a refusal, or when someone presses **Analyse payments**, ThirdKey checks the recent history and writes a short
   report for the two people: what looks strange, why, and what to ask before they approve. Code counts the facts
   for it (splitting, smaller tries after a refusal, unusual amounts), and those are shown even without AI.

### Code stops a thief, AI warns about a lie

A stolen key breaks the rules, so code can stop it. A fake letter does not: "we changed our wallet, pay today"
can talk **both** people into approving the wrong address, and then every rule is met. The lie is only in the
words. On the page **Check a letter** a person pastes the letter before anyone pays:

1. Code compares the address with the approved ones, looks for look-alike addresses, and compares the amount with
   the history. This happens on this computer.
2. Code hides everything private and shows the person exactly the text that AI would get:
   `This is [recipient 1]. We have moved to a new wallet. Please send [number] ZEC to [address]`.
   The person can hide more words. Nothing is sent before they press **Let AI read it**.
3. A local model (or a limited phrase list without a model) answers one narrow question: does the text say that payment details changed, ask to skip a call or an approval,
   put pressure on the reader, or give orders to an AI? Each sign needs a quote that is really in the text.
4. Code puts both together. One sign alone is not an alarm: a supplier in a hurry with the **approved** address is fine,
   because the money cannot go to a stranger. AI can add a warning but never remove one.
5. If someone later asks to approve an address from such a letter, the other person sees the warning next to
   **Confirm**.

Adding a recipient takes two people and starts a 24-hour wait. Either person alone can freeze the key, decline
a request or remove a recipient. Turning the key back on takes both.

### The exact rules

ThirdKey signs only if **every** line is true. The numbers are defaults and can be changed in the settings.

| Rule | Default |
|---|---|
| The key is not frozen | |
| The key's fee is paid (the fee itself is the only exception) | 0.05 ZEC for 30 days |
| Every recipient is on the approved list | |
| The waiting period of the recipient is over | 24 hours |
| This payment, all recipients together | up to 1 ZEC |
| All payments signed in the last 24 hours, with this one | up to 1.5 ZEC |
| Payments to this recipient in the last 24 hours, with this one | up to 1.5 ZEC |
| All payments signed in the last 7 days, with this one | up to 5 ZEC |
| Number of payments in the last 24 hours | up to 10 |
| AI answered and found nothing suspicious (unless switched off; the key's own due fee is not sent to AI) | |
| Zafe checks the transaction itself: same recipients, amounts and memos, standard network fee, change back to the vault | |

## The website

| Page | What it is for |
|---|---|
| Public page | What the key does, what a thief gets, the price |
| Overview | What needs your answer, shielded balance read by the key itself, how much of the limits is used, latest payments |
| Check a letter | Paste a letter or an invoice before paying it: what code sees, what AI may see, what is wrong with it |
| New payment | Demo vault only: the page says in advance who will have to sign. Create a payment as one person, then approve or decline it as the other, as in the Zafe app |
| Payments | Every decision with its reason, which of the three keys signed, what became of the payment, the transaction id |
| Recipients | Approved addresses. One person asks, the other confirms |
| AI analysis | The AI report with the payments it is about, and the facts counted by code |
| AI Policy Studio | Draft, audit and remove additional local restrictions with two approvals |
| Rules and fee | Limits, AI state, paid until |
| Activity log | Hash-chained list of every action |
| Attack lab | Demo vault only: run ordinary payments and attacks with a button and watch each key sign or refuse |

**Freeze now** is on every page of the panel.

## Paid in ZEC

The vault pays for its third key from its own shielded balance. ThirdKey reads the vault through its own
member, so it sees the fee payment in a block by itself and extends the paid period. No account, card or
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

### On the public Zcash testnet

On 20 December 2026 we also ran a vault on the public testnet through the website, with 0.125 TAZ from a faucet. A
second, separate vault played the shop, and its own wallet then showed exactly 0.04 TAZ.

| Payment | Who signed | Block | Transaction |
|---|---|---|---|
| 0.01 TAZ, inside the limits | Accountant and ThirdKey | 4766574 | `8514e1d89a6f3a93e72a11fac1d28b8031d5ecfe61956b723fce223d269571ad` |
| 0.03 TAZ, over the limit | ThirdKey refused, director and accountant signed | 4766580 | `f89f83075bb949cc53d2434192c6461b4f8508464124a27eef7409759c40aab8` |

Both payments are shielded, so an explorer shows that they exist, but no amount, sender or recipient. The attacks in
the table above ran on the local chain only.

## Zcash

- Shielded payments in the Ironwood pool, so outsiders see neither the amounts nor the suppliers.
- Zcash shielded pools have no scripts or contracts, so spending rules cannot live on chain. ThirdKey puts
  them in front of one FROST share instead.
- On chain the result is one ordinary signature. Nothing shows that a vault or a policy exists.

| Enforced by | What |
|---|---|
| Zcash and FROST | Privacy, and that no single share can spend |
| ThirdKey's code | Recipients, limits, waiting period, freeze |
| AI | Nothing is enforced. It can only add a refusal or a warning for the two people |

## Run it

Needs Python 3.12 and, for the live parts, Linux or WSL with Rust and
[ths 0.5.1](https://github.com/zcashlabs/thus-spoke-zakura).

```bash
pip install -r requirements.txt pytest
pytest                              # unit tests, no network, expect "123 passed"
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
bash scripts/live/live_test.sh      # automatic, about two minutes, ends with LIVE_TEST_OK
bash scripts/live/demo.sh           # starts a vault with 20 test ZEC, then in a second terminal:
python -m thirdkey demo-data/demo.env   # website at http://127.0.0.1:8010
```

To use the public Zcash testnet instead of a local chain:

```bash
BIRTHDAY=<current testnet height> bash scripts/live/testnet.sh   # prints the vault's address
python -m thirdkey demo-data/testnet.env                         # website at http://127.0.0.1:8020
```

Send test coins to that address, for example from the [Valar faucet](https://faucet.testnet.valargroup.dev), and wait
for about 10 blocks. The limits there are small (0.02 ZEC per payment), a new recipient can be paid at once, and
there is no attack lab. It also needs no `ths`.

Open the local website and choose **Try to rob the test vault**. The attack lab walks through the setup, then every
button starts a real payment on the local chain. On **New payment** you do it by hand: create a payment as the
accountant, switch to the director and approve or decline it. In real use each person does this in their own
Zafe app and the website never holds their keys. In the demo it passes your click to their Zafe members on the
same computer. The keys, signatures and shielded transactions are real. **Skip 24 hours** moves
ThirdKey's own clock so you do not have to wait for the cooling-off period, and the move is written to the
activity log.

Each person creates an own password on the first visit. In a demo vault you can also look around without one, so one
viewer can play both people. After a person creates a password, only the password opens that account. One browser keeps
one sign-in per host name, so to work as two people at once open `http://127.0.0.1:8010` for one and
`http://localhost:8010` for the other.

With any other settings the first visit needs a code from the settings file, and the new payment page, the attack lab,
the clock and the entrance without a password do not exist.

## AI Policy Studio

Choose **AI Policy Studio** in the sidebar. The director previews an English or Russian compiler
request or audits the active rules. Try `Require memo. On weekends halve the limit.`
or `После 2 отказов подряд заблокируй ключ на 6 часов.` Review the exact prompt before
sending it to Overpay. Questions, unsupported fields and invalid replies never activate a draft.

**AI Policy Architect** suggests settings when the director describes the business. The description
stays in the browser. Local keyword matching suggests categories in English or Russian and can miss
negations or exceptions. Review and correct the checkboxes. Only selected predefined categories,
the chosen explanation language and the fixed policy prompt go to Overpay. Never include personal
details. A valid reply must explain every recommended rule group. The accountant sees these reasons
alongside the proposed settings. They are stored locally for that version.

**Manual settings** works with AI disabled. It edits all nine additional policy parameters without
calling a model. Blank inputs preserve active values. Use Remove to drop a restriction. Editing an
AI draft makes it a manual proposal, without attaching explanations for potentially different values.
Neither path changes the underlying base limits.

Compare the full draft with the active version, approve it as director, then confirm it as
accountant in another session. Removing a rule follows the same flow without calling Overpay.
Withdraw cancels a pending request. Both roles can be simulated in a passwordless demo.
Version checks prevent reusing stale drafts. The SQLite table is created automatically.
Policy changes are recorded in the existing activity log.

Base limits always apply. Additional restrictions support a memo on each output, distinct proposals
per address over rolling 24 hours, nighttime and weekend UTC multipliers (strictest wins),
a rolling daily cap for newly active recipients, and a key-wide pause after consecutive refusals.
A pause covers fees. New refusals during the pause do not extend it. Policy updates clear the
streak and preserve an existing pause. Reserved payments are checked again before signing.

For a separate wallet-free preview run `python scripts/studio_local.py` and open
`http://127.0.0.1:8011/start`. This development launcher uses its own database in
`demo-data/studio-preview.sqlite` and public first-use codes `director-demo` and `accountant-demo`.
Create separate passwords before adding credits. Use only on a trusted computer.
Save `OVERPAY_TOKEN` in this worktree's ignored `.env`. The preview reloads the token on each request.
The normal vault launcher uses the team's original first-use codes and Zafe setup.

For a preview with New payment and Attack lab, use `python scripts/studio_local.py --simulate`.
Open `http://127.0.0.1:8011/login?demo` and choose either role. This loopback-only mode is for
a trusted computer. Both roles are initially accessible without a password. Policy requests still
spend real Overpay credits. Optionally set `STUDIO_ENV_FILE` to the path of an existing local .env.
The separate simulation database keeps decisions and policies. Test balance and open simulated
votes are in memory and reset on restart. No Zafe members or blockchain transactions are created.
Use the original vault demo above for real regtest signing.

### Private processing modes

Set `THIRDKEY_AI` in your environment or choose `DEMO_AI` for the vault demo.

- `reports` (demo and sample settings) leaves signing to local rules. With no model, the application
  generates reports from counted facts and checks masked letter text against a limited phrase list.
  These checks can miss context. They do not reproduce the previous model's accuracy.
- `on` (the vault default if unset) additionally requires local model approval of ordinary payments.
  A missing model or invalid answer means no automated signature. The exact due fee still uses local rules.
- `off` disables model calls and remote drafts/audits. Approved restrictions remain in force.

For the team's full language-model reports, letter checks and optional payment review, install the
optional `llama-cpp-python` dependency and set `THIRDKEY_LOCAL_MODEL` to a trusted local GGUF chat model.
It runs in process. Weights are not bundled or downloaded. Model failure never triggers remote inference.

### Historical measurements on synthetic data

The following results describe the team's earlier Overpay evaluation, not the accuracy of local processing.
`scripts/eval_ai.py` measures AI on 16 labelled letters, 12 payments and 4 histories, with real Overpay credits.
`scripts/eval_ai.py code` runs the letters without AI. We ran the whole set three times on
20 December 2026, on two computers, with `deepseek/deepseek-v4.1-flash`, names and amounts hidden as in real use:

| | Fraud caught | Honest ones stopped by mistake |
|---|---|---|
| Letters, code only | 3 of 8 | 0 of 8 |
| Letters, code and AI, each of three runs | 8 of 8 | 0 of 8 |
| Payments, AI, first run | 6 of 6 | 0 of 6 |
| Payments, AI, second run | 6 of 6 | 1 of 6, an ordinary office rent |
| Payments, AI, run on another computer | 6 of 6 | 0 of 6 |

4 of the 8 honest letters come from new suppliers, and those get "check first" from code with or without AI. We wrote
all examples ourselves and there are few of them, so this shows that the idea works and is not a benchmark.

We also ran a live vault with `DEMO_AI=on`. AI passed an ordinary invoice, which was then paid, and refused a payment
that met every rule but said "do not tell the director". It also refused the key's own first fee, which left the key
locked, so now code alone decides about a fee that is due.

## Overpay

Only explicit policy architect, compiler and audit requests from the director use Overpay in this application.
The vault uses the existing client with backup models. The wallet-free preview sends one order per click.
Overpay errors leave the active policy intact. The separate evaluation script uses synthetic examples only.

## Privacy and security

- The compiler allows a restricted vocabulary, blocks configured private terms, and replaces digit sequences
  with placeholders before sending. Do not type sensitive information. Instructions still reveal policy intent.
- The audit shares validated rule settings, count limits and rounded ratios relative to the daily cap.
  Neither prompt builder receives the payment ledger, vault addresses, balances, letters or transaction memos.
- The local model still receives masked text and relative values. Company terms can be set in
  `THIRDKEY_PRIVATE_WORDS`. Check the rules and proposed values before approving.
- A pasted letter is kept in memory only. The database gets the result and the unknown addresses, not the text.
- When AI checks payments, no answer means no signature, and the two people decide. The only exception is the key's
  own fee while it is due: exactly the set amount to the set address. `THIRDKEY_AI=reports` and `THIRDKEY_AI=off` are
  separate, visible choices: payments then go by coded rules only, and with `off` nothing is sent to Overpay.
- An AI report cannot sign, approve or change a limit. A finding that does not point to a real payment is
  dropped, so the AI cannot invent one. Unapproved addresses reach it only as "unapproved address 1".
- The amount is reserved before signing, so a crash cannot leave a signature uncounted.
- Zafe signs in one step from a stock of one-time nonces, enough for about 16 payments. ThirdKey refills its own
  stock after every new payment. A payment that got both signatures but was not sent is shown and can be cancelled.
- A payment cannot be swapped after approval. Zafe keeps it under its hash and rejects a second payment with the
  same id.
- The website accepts orders only from its own pages, cannot be framed, runs no foreign scripts, and lets people
  guess a password once per second in total.
- Director and accountant have separate passwords, stored as salted scrypt hashes. The first code from the settings
  stops working when its owner creates a password, so the person who runs the server does not know the passwords.
  Creating a password ends older sessions of that person, and it is written to the activity log with every sign-in.
- Names with hidden characters and names already used for another address are rejected, so the second person
  sees what they approve.
- AI checks are capped at 30 per 24 hours by default, and reports at 20 and letters at 30, so a thief cannot run up the bill.
- Memos are untrusted text. A memo that fools the AI still meets the same limits.
- The audit log is hash-chained, so a later edit shows up in the panel.

## Limitations

- **The AI is measured only on our own small set of examples**, see [Run it](#run-it). It can be wrong in both
  directions, and the same payment can get a different answer next time. One live report also called an ordinary
  invoice unusual. A real company would have to measure it on its own history first.
- **Historical Overpay availability.** On 20 December 2026 Overpay rejected our orders with `upstream_unavailable` for
  hours, on models from eight vendors, and charged nothing. It worked again at 20:28 Astana time. During that time
  ThirdKey refused payments that needed an AI check, and the pages said that the AI did not answer.
- Experimental and unaudited, like the Zafe code under it. Tested on a local chain and on the public testnet only. Do not use real funds.
- **Known vulnerabilities in libraries.** On 20 December 2026 we checked every library against the
  [OSV database](https://osv.dev). The installed Python libraries of the website had none (only the `pip`
  installer did). The pinned `zafe` program links 16 Rust libraries with open advisories (two only say
  "unmaintained"), for example
  `rustls-webpki` (RUSTSEC-2026-0382), `serde_json` (RUSTSEC-2026-0650) and `libsqlite3-sys` (CVE-2026-119375).
  We did not change Zafe's versions. They must be updated before any real use.
- If the accountant **and** the ThirdKey machine are both stolen, the attacker has two shares and no rule
  helps. Keep ThirdKey on its own machine.
- A stolen accountant can still send up to the limit to an already approved recipient.
- A refused payment holds its notes until the author cancels it, the director refuses it too, or it expires
  (7 days by default). A stolen account can use this to tie up funds, but not to take them.
- Someone with full access to the ThirdKey machine can rewrite the whole audit log.
- The panel has exactly two accounts, no second factor, and listens on this computer only. There is no page to change
  or reset a password yet: the person who runs the server deletes its row from the `passwords` table.

## Business model

A company pays a monthly fee in ZEC for a hosted third key (0.05 ZEC for 30 days in the demo, both are
settings). Overpay charges now depend on policy compilation and audit requests.
The earlier team's payment, letter and history inference costs do not estimate the cost of this integration.
Hosting and local inference costs have not been measured.

## Existing work and AI assistance

- Vault, key generation, FROST signing and transaction checks come from
  [Zafe](https://github.com/zafe-cash/zafe) (MIT or Apache-2.0), which builds on the Zcash Foundation's FROST
  libraries and librustzcash. Our change to it is the patch above
  (its license: `scripts/live/ZAFE-LICENSE-MIT`).
- The local chain is [ths](https://github.com/zcashlabs/thus-spoke-zakura) (MIT).
- Ours: `thirdkey/` (rules, ledger, AI review, signer link, panel), the live tests and the Overpay client.
- The Git history also holds ZecPay AI, a merchant checkout that we built first this weekend. We removed it to submit
  one product. Only the Overpay client came from it.
- A significant part of the code and this text was generated with Claude (Anthropic) under the team's
  direction.

What the team decided and did:

- Chose the problem. We started with a checkout, dropped an idea about verifying documents, and moved to ThirdKey,
  which was Amirkhan's idea.
- Set the rules the code must follow: test money only, and the AI may refuse a payment but never approve one past the limits.
- Set up the Overpay account and its credits.

## Team and submission

| | |
|---|---|
| Sanzhar Mussainov | Overpay account, AI measurements, checks and README; the earlier checkout |
| Amirkhan Zhanbosynov | ThirdKey: rules, signer, website and attack lab |
| Akberen Boribek | Demo and submission |
| Islam Mukhambetkali | User testing |
| Repository | https://github.com/qbert2004/Zcash-Build-Weekend |
| Application URL | Not applicable: the demo runs on your own computer, because it uses a local test chain |
| Demo video | *add Telegram link* |
| Commit | *add the full hash in the submission form* |
