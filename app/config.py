import os
from pathlib import Path
from dotenv import load_dotenv

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(_PROJECT_ROOT / ".env")

OVERPAY_TOKEN: str = os.getenv("OVERPAY_TOKEN", "")
OVERPAY_BASE_URL: str = "https://overpay.com/api/v1"
OVERPAY_INFERENCE_LISTING: str = "7d695e95-6c9c-5a26-a685-57fec7f8bfad"

AI_MODEL: str = os.getenv("AI_MODEL", "deepseek/deepseek-v4.1-flash")
AI_MODELS: tuple[str, ...] = (AI_MODEL, "openai/gpt-5-mini", "~z-ai/glm-flash-latest")

ZEC_MERCHANT_ADDRESS: str = os.getenv("ZEC_MERCHANT_ADDRESS", "")
ZEC_NETWORK: str = os.getenv("ZEC_NETWORK", "testnet")

SERVICE_FEE_PERCENT: float = float(os.getenv("SERVICE_FEE_PERCENT", "0.5"))

DATABASE_PATH: str = os.getenv("DATABASE_PATH", str(_PROJECT_ROOT / "zecpay.db"))
