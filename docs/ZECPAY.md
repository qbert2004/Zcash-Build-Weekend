# ZecPay AI — AI-Powered Merchant Checkout for Zcash

**Primary category:** Payments, Finance & Commerce  
**Challenge:** Open for Business (Overpay)  
**License:** MIT

## Team

See [Team and submission](../README.md#team-and-submission).

## Problem and Solution

### Who is this for?

Small merchants in Kazakhstan (campus cafés, freelancers, tutors, second-hand sellers) who want to accept Zcash payments without technical complexity.

### What problem does it solve?

Accepting cryptocurrency payments requires merchants to manually calculate exchange rates, generate payment addresses, track invoices, and verify payments. This is error-prone and time-consuming, especially when pricing in KZT (Kazakhstani tenge) but settling in ZEC.

### What works now

- **AI-powered invoice creation**: Describe a sale in natural language (e.g., "2 cappuccinos at 1200 KZT each and 1 croissant at 800 KZT") and the AI parses it into a structured invoice with line items, quantities, and prices.
- **KZT → ZEC conversion**: Fetches live exchange rates from CoinGecko and converts KZT totals to ZEC.
- **ZIP-321 payment links & QR codes**: Generates standard Zcash payment request URIs with encoded memos, scannable by any compatible wallet.
- **Merchant dashboard**: View, manage, and track all invoices with status (pending/paid).
- **Customer checkout page**: Clean QR-code payment page with privacy notice.
- **AI-generated receipts**: After payment confirmation, an AI generates a human-readable receipt.
- **ZecPay earns in ZEC to pay for its AI**: the merchant buys packs of AI invoices (100 for 0.01 ZEC) through the same checkout. Each invoice parsed by AI uses one. Packs are paid to ZecPay's own wallet, not the merchant's, and the dashboard shows ZEC earned next to what was spent on AI. On testnet this is a model only: see [How ZecPay pays for its AI](#how-zecpay-pays-for-its-ai).
- **Invoices expire**: the exchange rate is held for 15 minutes; late payments are shown to the merchant, never accepted silently.
- **Every payment is accounted for**: the shop keeps watching an address after the sale, and tells apart paid, underpaid, overpaid and late money, with all transaction IDs.
- **Sales report**: `/report` shows sales in KZT and ZEC for today, 7 days, 30 days or all time (Kazakhstan time), lists invoices that need attention first, and exports CSV.
- **Refunds**: the customer can leave a shielded refund address before paying. The site checks the amount and prepares a payment link; the shop pays it from its own wallet, and the site confirms it from the blockchain. See [How refunds work](#how-refunds-work).
- **Watch-only website**: the site works from viewing keys and cannot spend.

### How the main use case works

1. Merchant visits the dashboard and clicks "New Invoice".
2. Merchant describes the sale in natural language (any language, any format).
3. AI (Overpay inference API → DeepSeek Flash) parses the description into structured line items.
4. System converts the KZT total to ZEC at the current exchange rate. There is no fee on sales: the merchant pays for AI with AI invoice packs instead.
5. A ZIP-321 payment URI and QR code are generated with an encoded memo.
6. Merchant shares the checkout link with the customer.
7. Customer scans the QR code with their Zcash wallet and pays.
8. The zecd wallet reports the payment. The invoice becomes paid once the full amount has 3 confirmations (about 1-2 minutes). The exchange rate is held for 15 minutes: after that the QR code is hidden and the merchant can reissue the invoice at today's rate with one click.
9. AI generates a receipt confirming the private payment.

## Zcash Integration

### Why Zcash?

- **Privacy**: Shielded transactions keep payment amounts and parties private — critical for small merchants who don't want to expose their revenue on a public ledger.
- **Low fees**: Zcash transaction fees are negligible compared to card processing fees.
- **ZIP-321 standard**: Universal payment request format works across wallets.
- **Fresh shielded addresses**: Every invoice gets its own address, so a payment is matched to its invoice without asking who paid.
- **Memo field**: Carries the invoice number, readable only by the customer and the merchant.

### Tools and libraries used

| Tool | Purpose |
|------|---------|
| [zecd](https://zecd.org) | Testnet wallet server: creates addresses and reports received payments |
| [ZIP-321](https://zips.z.cash/zip-0321) | Payment request URI format |
| [Overpay Inference API](https://overpay.com/docs/services/inference) | AI text generation (invoice parsing, receipt generation) |
| [CoinGecko API](https://www.coingecko.com/en/api) | ZEC/KZT exchange rate |
| [qrcode (Python)](https://pypi.org/project/qrcode/) | QR code generation |

### Network

**Testnet** — all payment demonstrations use testnet addresses (TAZ). No real ZEC is handled by the prototype.

### What Zcash guarantees vs. what the app enforces

| Guarantee | Source |
|-----------|--------|
| Payment privacy (shielded transactions) | **Zcash protocol** |
| Payment request format (ZIP-321) | **Zcash standard** |
| Memo delivery in shielded transactions | **Zcash protocol** |
| Invoice parsing from natural language | **Application (Overpay AI)** |
| KZT → ZEC conversion accuracy | **Application (CoinGecko rate)** |
| Payment detection and matching | **Application (zecd wallet, testnet)** |
| The website cannot spend the merchant's funds | **Zcash viewing keys** (the site's wallet holds only a UFVK) + **application** (refuses a spending wallet) |
| AI invoice packs: credit counting, ZEC earned, AI spent | **Application** (pack payments detected by ZecPay's watch-only wallet) |

### Privacy

- Payment amounts and parties are shielded by Zcash when using shielded addresses.
- **The website cannot spend.** It talks to a watch-only zecd wallet made from the merchant's viewing key (UFVK). That wallet can hand out fresh addresses and see incoming and outgoing payments, but has no spending key: `sendtoaddress` fails with error -4. If the site is connected to a wallet that can spend (`getwalletinfo.private_keys_enabled` is true), it refuses to create invoices or check payments and says why.
- The spending wallet stays separate and is started only when the merchant wants to move funds. A leaked RPC password or a bug in the site can reveal payments, but cannot move money.
- The app talks to zecd over localhost with a password.
- A refund address is optional. It is stored in the shop's local database and never sent to Overpay.
- The wallet reads the chain through a public lightwalletd server (testnet.zec.rocks), which sees the wallet's IP address and the transactions it requests.
- No customer personal data is collected or stored.
- Invoice data is stored locally in SQLite — only the merchant's server holds it.
- The Overpay API receives only the natural language description for parsing (no customer data).

## How refunds work

Shielded payments do not reveal the sender's address, so the shop cannot simply send money back. The app solves that without learning who paid:

1. On the checkout page the customer may leave a refund address. It must be a valid shielded testnet address that does not belong to the shop. Once a payment arrives it cannot be changed, so nobody can redirect a refund. If the customer left none, the shop can add one on the invoice page after the invoice closes.
2. On the invoice page the shop chooses an amount. The app suggests the extra money of an overpayment, or the whole sum of a late or partial payment. It refuses more than the confirmed money received, counting every refund already made or prepared.
3. The app shows a ZIP-321 link and QR code with a unique memo. **The site cannot pay it**: the shop does, from its own wallet.
4. A full viewing key also shows outgoing payments, so the watch-only wallet sees the refund. It is matched by its memo, or by exact address and amount if the wallet dropped the memo, and becomes "confirmed" after 3 confirmations. The report then subtracts it.

## How ZecPay pays for its AI

Overpay charges for every AI call. ZecPay covers that from ZEC its users pay it:

1. A new shop gets 3 AI invoices to try (`AI_TRIAL_INVOICES`).
2. After that, it buys a pack: **100 AI invoices for 0.01 ZEC** (`AI_PACK_INVOICES`, `AI_PACK_PRICE_ZEC`). "Buy" on the dashboard opens a normal ZecPay checkout, but the address comes from **ZecPay's own wallet** (`ZECD_ZECPAY_WALLET`), not the shop's. A payment that reaches the shop's wallet buys nothing.
3. Each invoice parsed by AI uses one AI invoice. Its receipt is written by AI once and saved, so viewing it again costs nothing. With no AI invoices left, the shop can still bill: the merchant enters the total and the invoice says it was created without AI.
4. The app records the cost Overpay reports for every AI order (`charged_cents`). The dashboard shows **ZEC earned by ZecPay**, **dollars spent on AI**, and the average AI cost per AI invoice.

Does it cover the cost? One AI invoice is 1-2 Overpay calls (parsing, and later the receipt), measured at roughly $0.0001-0.0004 each (the testnet sale above cost $0.00024 in total), so at most about $0.0008. A pack charges 0.0001 ZEC per AI invoice, which covers that whenever ZEC is above $8.

**What is real and what is not:**
- Real, tested on testnet: pack invoices, payment to ZecPay's separate wallet, detection, credits, the spending ledger.
- Not real income: packs are paid in testnet TAZ, which has no value. The ZEC "earned" here cannot buy Overpay credits.
- Not automated: on mainnet ZecPay would send ZEC from its wallet to its Overpay allowance address when credits run low, as in Overpay's [self-funding agent guide](https://overpay.com/docs/guides/self-funding-agent). This prototype does not send anything to Overpay.

## Installation and Running

### Prerequisites

- Python 3.11+
- An [Overpay](https://overpay.com) account with API key and credits (loaded via ZEC)
- For real testnet payments: Linux or Windows with WSL, and [zecd](https://github.com/zecrocks/zecd/releases) 0.11.0-rc1 or newer
- To try the interface without a wallet, only Python is needed (see Demo mode)

### Setup

```bash
git clone https://github.com/qbert2004/Zcash-Build-Weekend
cd Zcash-Build-Weekend

# Create virtual environment
python -m venv .venv

# Activate (Linux/macOS)
source .venv/bin/activate
# Activate (Windows)
.venv\Scripts\activate

# Install dependencies
pip install -r requirements.txt

# Configure
cp .env.example .env
# Edit .env with your Overpay token and a wallet password
```

### Configuration (`.env`)

```
OVERPAY_TOKEN=your_overpay_api_token_here
ZECD_RPC_PASSWORD=any_long_random_password
```

**Important:** Never commit your `.env` file or expose your API keys.

### Wallet (testnet)

The website never holds a spending key. It uses watch-only copies of the wallets, made from their viewing keys ([zecd watch-only guide](https://zecd.org/guide/watch-only.html)).

1. Put the `zecd` binary in `~/zecpay-wallet` (on Windows, inside WSL; from Git Bash prefix commands with `MSYS_NO_PATHCONV=1 wsl -d Ubuntu --`).
2. Create the spending wallets once: `bash scripts/wallet.sh init merchant` (the shop's) and `bash scripts/wallet.sh init zecpay` (ZecPay's, receives AI pack payments). The seed phrases are saved to `~/zecpay-wallet/seed-backup*.txt`.
3. Make the watch-only copies for the website: `bash scripts/wallet.sh watch merchant zecpay`. The viewing keys are passed from one zecd command to the other and are not printed or saved anywhere else. One zecd serves both, at `/wallet/merchant` and `/wallet/zecpay`.
4. Start the watch-only wallet and leave it running: `bash scripts/wallet.sh` (port 18232, the one in `.env`).
5. To send money, start the spending wallet separately: `bash scripts/wallet.sh spend merchant` (port 18233). The website never connects to it.

The merchant wallet does not need any funds to receive payments. Customers can get free TAZ from the [Valar faucet](https://faucet.testnet.valargroup.dev).

### Demo mode (no wallet)

Set `DEMO_MODE=1` in `.env`. Payments are then simulated with a button, and the receipt says so.

### Run

```bash
uvicorn app.main:app --reload --port 8000
```

Open http://localhost:8000 in your browser.

## Testing

### Automated tests

```bash
pip install pytest
pytest tests/ -v
```

### Verified on Zcash testnet (19 December 2026)

Four separate zecd 0.11.0-rc1 wallets, light mode against `testnet.zec.rocks`: the shop's spending wallet, ZecPay's spending wallet, a separate customer wallet, and one watch-only zecd for the website holding the viewing keys of the shop and ZecPay. The website was connected only to the watch-only one.

| Step | Result | Transaction |
|------|--------|-------------|
| Fund the customer wallet from the shop's wallet | 0.02 TAZ | `00de4ef5a1a9e97a3e5707ada9b67011c0106da9443ed02e558edd57b7718783` |
| Sale: "2 cappuccinos at 1200 KZT each and 1 croissant at 800 KZT" | AI parsed 2 items, 3,200 KZT = 0.01009868 ZEC; paid from the **customer** wallet; invoice `paid` after 3 confirmations, about 1.5 minutes | `9cd37da1941aa7992dea07097d954e8c88173227afe5592c7bd764cdd6b9e3a5` |
| AI invoice pack: 100 AI invoices for 0.01 ZEC | paid from the shop's wallet to **ZecPay's** wallet; pack `paid`, AI invoices left went from 2 to 102 | `b1e7c07439f85786ca670c0e1985e9303ffa8fb5f970c5646b9e24b71761b078` |
| Spending from the website's wallet | `sendtoaddress` refused: error -4 "Private keys are disabled for this wallet" | none |
| Website pointed at the shop's spending wallet | refused: "holds spending keys, so ZecPay will not use it" | none |

AI cost recorded for that sale: $0.000113 for parsing and $0.000128 for the receipt, $0.00024 in total.

### Payment problems and refunds, verified on testnet (20 December 2026)

The customer paid from its own separate wallet, and the shop refunded from its spending wallet using only the link shown by the site. The payments and refunds were sent by commands to the wallets; no phone wallet was used. The website was connected only to the watch-only wallet. Totals were entered by hand, because Overpay was rejecting orders at the time.

| Step | Result | Transaction |
|------|--------|-------------|
| Invoice for 0.00287879 ZEC paid in two parts | first `underpaid`, then `paid`; both transactions recorded | `4f80b9e5eaee56aa6b6e8abb43eb952ecd8961dc39a640234b6792a692e4a09c`, `2a99cd827b2526344588871dd70aa48054815ac017500ad83d3d7985b5a29e53` |
| Underpayment: 0.0005 of 0.00192801 ZEC, then the invoice expired | `underpaid`, 0.0005 ZEC to settle | `b542cf8e303f78a20a4870e057103c45a2df05805f9353e9964074ae27ffb800` |
| Overpayment: 0.001 for 0.00048197 ZEC | `overpaid` by 0.00051803 ZEC | `fad411ed4718ecd15ed13bc86402a504697e74ceff4f443087fd3054dd6ae2df` |
| Refund of that overpayment | recognised by the watch-only wallet, `confirmed` in under 2 minutes; received by the customer's wallet with its memo | `575ea015c99688c300d1ce1d6083b979b79c861c1b5e8faa42e155f091d33715` |
| Late payment: 0.00048197 ZEC, sent after the invoice expired | `late`, not counted as a sale | `f8b4a24c01a49db2ba90c5af174803f3dc3e56d17d7f771c4a1680496fba1d23` |
| Refund of the late payment, to the address the customer left before paying | recognised and `confirmed` | `38d53b12bab84eff47eff3f7e2853640d7e4a1fd103cc2be41ad1f28d9da2808` |
| Sale paid from its QR code: a screenshot of the checkout page was decoded with OpenCV, and the customer's wallet paid exactly what the code said | `paid`, 0.00096053 ZEC | `b6825c7dfce4b7a1cbc05db284ec2dc3e4bb49f13d91196e7aba63d75fa2cc62` |
| Refund of that sale from its QR code, decoded the same way | recognised 3 seconds after sending, and the QR code was removed from the page | `45be830bdf5a22aef300dd5884f692891156f58e0ba05fb45ec1437ae67e6c0e` |
| The same refund link paid a second time, on purpose | both payments recorded; the invoice and the report warn that 0.00096053 ZEC was refunded beyond what was received | `0b0be18d0232188838bdcbd54b6b9878d1f1dc2cc5df67752acef4a5a497d4ca` |
| Refund address that is transparent, or belongs to the shop; changing it after payment; refunding more than received | all refused | none |

### Manual verification

1. Start the server (`uvicorn app.main:app --reload --port 8000`).
2. Open http://localhost:8000 and click "New Invoice".
3. Enter a sale description: `2 cappuccinos at 1200 KZT each and 1 croissant at 800 KZT`.
4. Verify that AI parsed items correctly with KZT prices.
5. Click "Open Checkout Page" — verify QR code and ZIP-321 URI are generated.
6. Pay from a testnet wallet. The page shows the confirmations and then opens the receipt with the transaction ID. (In demo mode, click "Simulate payment".)
7. Return to dashboard — verify invoice status is "paid".

### Expected results

- Invoice creation: AI correctly parses items, quantities, prices.
- Payment link: Valid `zcash:` URI with amount and encoded memo.
- QR code: Scannable PNG encoding the payment URI.
- Receipt: AI-generated confirmation text with payment details.

## Limitations

- **Testnet only**: The app refuses to use a mainnet wallet. The code is unaudited.
- **Late payments**: An invoice holds its exchange rate for 15 minutes (`INVOICE_TTL_MINUTES`). A payment the wallet saw before then counts, even if it confirms later. A payment seen after that is shown to the merchant as a late payment and is never accepted automatically; the merchant can refund it or settle it with the customer. "Seen" means the earliest of: when the app first noticed it (the server checks every 15 seconds), the wallet's mempool time, and its block time.
- **No login**: Anyone who can open the site can see and create invoices. Run it on localhost only.
- **Exchange rate**: Uses the CoinGecko free API. If it does not answer, a rate at most 10 minutes old is reused; otherwise no invoice is created. Not suitable for high-precision financial settlement.
- **Single merchant**: The prototype serves one merchant. Multi-tenant support would require authentication.
- **Refunds are paid by hand**: The app prevents preparing too large or repeated refunds, but it cannot stop the shop from paying the same link twice in its wallet. It removes the QR code once the wallet shows the payment, and if the link is paid again it records both payments and warns on the invoice and in the report. Refunds are in ZEC as received; the exchange rate may have changed since the sale.
- **Refund address without login**: Anyone who can open the checkout page can set the refund address until a payment arrives.
- **Report**: It is a working summary, not a tax document. Money settled outside the app (for example in cash) stays in the "to settle" list.
- **AI outages**: If Overpay is unavailable, or the AI finds no valid price for every item, no invoice is created. The merchant is asked to enter the total; the app never guesses a price. The AI can still misread a sale, so check the items before sharing an invoice.

## Existing Work and AI Assistance

- **Started before Build Weekend**: Project was conceived and scaffolded on December 19, 2026.
- **AI assistance**: Significant portions of code were generated with Claude (Anthropic), used as a coding assistant for:
  - Project architecture and structure
  - FastAPI route handlers and templates
  - Zcash utility functions (ZIP-321 URI building, QR generation)
  - Overpay API integration
  - Page design and CSS, checked against the rules of the open-source [UI/UX Pro Max](https://github.com/nextlevelbuilder/ui-ux-pro-max-skill) skill
  - Test scaffolding
  - README composition
- **Third-party libraries**: FastAPI, Jinja2, httpx, qrcode, aiosqlite, pydantic (all MIT/BSD licensed).
- **Team contributions**: Architecture decisions, Overpay/Zcash integration design, testing, demo recording.

## Submitted Version and Demo

- **Repository**: *GitHub URL here*
- **Commit**: *Full commit hash here*
- **Demo video**: *Telegram link here*
- **Live URL**: Not applicable (local server)
