import os
from decimal import Decimal
from pathlib import Path
from dotenv import load_dotenv

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(_PROJECT_ROOT / ".env")

OVERPAY_TOKEN: str = os.getenv("OVERPAY_TOKEN", "")
OVERPAY_BASE_URL: str = "https://overpay.com/api/v1"
OVERPAY_INFERENCE_LISTING: str = "7d695e95-6c9c-5a26-a685-57fec7f8bfad"

AI_MODEL: str = os.getenv("AI_MODEL", "deepseek/deepseek-v4.1-flash")
AI_MODELS: tuple[str, ...] = (AI_MODEL, "openai/gpt-5-mini", "~z-ai/glm-flash-latest")


# zecd wallet server. The prototype refuses to run on anything but testnet.
ZECD_RPC_URL: str = os.getenv("ZECD_RPC_URL", "http://127.0.0.1:18232/")
ZECD_RPC_USER: str = os.getenv("ZECD_RPC_USER", "zecpay")
ZECD_RPC_PASSWORD: str = os.getenv("ZECD_RPC_PASSWORD", "")
# The merchant's watch-only wallet inside zecd. It must be made from a viewing key: the site
# refuses a wallet that can spend. Empty means zecd's default wallet.
ZECD_WALLET: str = os.getenv("ZECD_WALLET", "merchant")
ZEC_MIN_CONFIRMATIONS: int = max(1, int(os.getenv("ZEC_MIN_CONFIRMATIONS", "3")))

# How long an invoice holds its exchange rate. A payment the wallet sees after this is not
# counted automatically: the merchant sees it as a late payment.
INVOICE_TTL_MINUTES: int = max(1, int(os.getenv("INVOICE_TTL_MINUTES", "15")))

# How often the server asks the wallet about open invoices, so it notes when each payment was
# first seen even if nobody has a page open. 0 turns this off.
PAYMENT_POLL_SECONDS: int = max(0, int(os.getenv("PAYMENT_POLL_SECONDS", "15")))

# Try the interface without a wallet: payments are simulated and labelled as such.
DEMO_MODE: bool = os.getenv("DEMO_MODE", "0") == "1"

# How ZecPay pays for its AI: the merchant buys packs of AI invoices in ZEC, through this same
# checkout, and each invoice parsed by AI uses one. Packs are paid to ZecPay's own watch-only
# wallet in zecd, never to the merchant's. Empty ZECD_ZECPAY_WALLET turns pack sales off.
ZECD_ZECPAY_WALLET: str = os.getenv("ZECD_ZECPAY_WALLET", "zecpay")
AI_PACK_INVOICES: int = max(1, int(os.getenv("AI_PACK_INVOICES", "100")))
AI_PACK_PRICE_ZEC: Decimal = Decimal(os.getenv("AI_PACK_PRICE_ZEC", "0.01"))
AI_TRIAL_INVOICES: int = max(0, int(os.getenv("AI_TRIAL_INVOICES", "3")))

DATABASE_PATH: str = os.getenv("DATABASE_PATH", str(_PROJECT_ROOT / "zecpay.db"))
