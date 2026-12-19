# ZecPay AI — AI-Powered Merchant Checkout for Zcash

**Primary category:** Payments, Finance & Commerce  
**Challenge:** Open for Business (Overpay)  
**License:** MIT

## Team

| Name | Role |
|------|------|
| *Your Name Here* | Developer |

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
- **Self-sustaining model**: The service charges a small fee (0.5%) per invoice that can cover AI inference costs — the AI pays for itself in ZEC.

### How the main use case works

1. Merchant visits the dashboard and clicks "New Invoice".
2. Merchant describes the sale in natural language (any language, any format).
3. AI (Overpay inference API → DeepSeek Flash) parses the description into structured line items.
4. System converts KZT total to ZEC at the current exchange rate, adds a 0.5% service fee.
5. A ZIP-321 payment URI and QR code are generated with an encoded memo.
6. Merchant shares the checkout link with the customer.
7. Customer scans the QR code with their Zcash wallet and pays.
8. Payment is detected (simulated in testnet demo; production would use viewing key monitoring).
9. AI generates a receipt confirming the private payment.

## Zcash Integration

### Why Zcash?

- **Privacy**: Shielded transactions keep payment amounts and parties private — critical for small merchants who don't want to expose their revenue on a public ledger.
- **Low fees**: Zcash transaction fees are negligible compared to card processing fees.
- **ZIP-321 standard**: Universal payment request format works across wallets.
- **Memo field**: Encodes invoice identifiers directly in the payment for automatic reconciliation.

### Tools and libraries used

| Tool | Purpose |
|------|---------|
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
| Payment detection and matching | **Application (viewing key, simulated in demo)** |
| Service fee calculation | **Application** |

### Privacy

- Payment amounts and parties are shielded by Zcash when using shielded addresses.
- The merchant's viewing key would be used to detect payments without exposing spending authority.
- No customer personal data is collected or stored.
- Invoice data is stored locally in SQLite — only the merchant's server holds it.
- The Overpay API receives only the natural language description for parsing (no customer data).

## Installation and Running

### Prerequisites

- Python 3.11+
- An [Overpay](https://overpay.com) account with API key and credits (loaded via ZEC)
- A Zcash testnet wallet address (optional, placeholder used if not set)

### Setup

```bash
cd zecpay-ai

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
# Edit .env with your Overpay token and Zcash address
```

### Configuration (`.env`)

```
OVERPAY_TOKEN=your_overpay_api_token_here
ZEC_MERCHANT_ADDRESS=your_zcash_testnet_address
ZEC_NETWORK=testnet
```

**Important:** Never commit your `.env` file or expose your API keys.

### Run

```bash
uvicorn app.main:app --reload --port 8000
```

Open http://localhost:8000 in your browser.

## Testing

### Automated tests

```bash
cd zecpay-ai
pip install pytest
pytest tests/ -v
```

### Manual verification

1. Start the server (`uvicorn app.main:app --reload --port 8000`).
2. Open http://localhost:8000 and click "New Invoice".
3. Enter a sale description: `2 cappuccinos at 1200 KZT each and 1 croissant at 800 KZT`.
4. Verify that AI parsed items correctly with KZT prices.
5. Click "Open Checkout Page" — verify QR code and ZIP-321 URI are generated.
6. Click "Simulate Payment Received" — verify receipt is generated.
7. Return to dashboard — verify invoice status is "paid".

### Expected results

- Invoice creation: AI correctly parses items, quantities, prices.
- Payment link: Valid `zcash:` URI with amount and encoded memo.
- QR code: Scannable PNG encoding the payment URI.
- Receipt: AI-generated confirmation text with payment details.

## Limitations

- **Payment detection is simulated**: The testnet demo uses a manual "Simulate Payment" button. Production implementation would use viewing key monitoring via `lightwalletd` or similar.
- **Exchange rate**: Uses CoinGecko free API; falls back to a hardcoded estimate if the API is unavailable. Not suitable for high-precision financial settlement.
- **Single merchant**: The prototype serves one merchant. Multi-tenant support would require authentication.
- **No refund flow**: Refund functionality is not implemented.
- **AI fallback**: If the Overpay API is unavailable or the token is not set, the system falls back to regex-based price extraction.

## Existing Work and AI Assistance

- **Started before Build Weekend**: Project was conceived and scaffolded on December 19, 2026.
- **AI assistance**: Significant portions of code were generated with Claude (Anthropic), used as a coding assistant for:
  - Project architecture and structure
  - FastAPI route handlers and templates
  - Zcash utility functions (ZIP-321 URI building, QR generation)
  - Overpay API integration
  - CSS styling
  - Test scaffolding
  - README composition
- **Third-party libraries**: FastAPI, Jinja2, httpx, qrcode, aiosqlite, pydantic (all MIT/BSD licensed).
- **Team contributions**: Architecture decisions, Overpay/Zcash integration design, testing, demo recording.

## Submitted Version and Demo

- **Repository**: *GitHub URL here*
- **Commit**: *Full commit hash here*
- **Demo video**: *Telegram link here*
- **Live URL**: Not applicable (local server)
