"""Settings from the environment. Amounts are written in ZEC."""

from __future__ import annotations

import os
import shlex
from decimal import Decimal

from thirdkey.policy import Fee, Limits


def _zat(name: str, default: str) -> int:
    return int(Decimal(os.getenv(name, default)) * 100_000_000)


def limits() -> Limits:
    return Limits(
        per_payment_zat=_zat("THIRDKEY_PER_PAYMENT", "1"),
        daily_zat=_zat("THIRDKEY_DAILY", "1.5"),
        weekly_zat=_zat("THIRDKEY_WEEKLY", "5"),
        payee_daily_zat=_zat("THIRDKEY_PAYEE_DAILY", "1.5"),
        payments_per_day=int(os.getenv("THIRDKEY_PAYMENTS_PER_DAY", "10")),
    )


def fee() -> Fee | None:
    """No address means a self-hosted key without a fee."""
    address = os.getenv("THIRDKEY_FEE_ADDRESS", "").strip()
    if not address:
        return None
    found = Fee(address, _zat("THIRDKEY_FEE", "0.05"), int(os.getenv("THIRDKEY_FEE_DAYS", "30")))
    if found.zat <= 0 or found.days <= 0:
        raise SystemExit("THIRDKEY_FEE and THIRDKEY_FEE_DAYS must be above zero")
    return found


def codes() -> dict[str, str]:
    found = {who: os.getenv(f"THIRDKEY_{who.upper()}_CODE", "") for who in ("director", "accountant")}
    if any(len(c) < 12 for c in found.values()) or found["director"] == found["accountant"]:
        raise SystemExit(
            "Set THIRDKEY_DIRECTOR_CODE and THIRDKEY_ACCOUNTANT_CODE: "
            "two different codes, 12 characters or longer")
    return found


def demo_command() -> list[str]:
    """Set only by scripts/live/demo.sh. It also turns on sign-in without a code."""
    return shlex.split(os.getenv("THIRDKEY_DEMO", ""))


def zafe_command() -> list[str]:
    command = os.getenv("THIRDKEY_ZAFE", "")
    if not command:
        raise SystemExit("Set THIRDKEY_ZAFE to the command that runs the bot's Zafe member")
    return shlex.split(command)


DEMO_SHOP = os.getenv("THIRDKEY_DEMO_SHOP", "")
DEMO_STRANGER = os.getenv("THIRDKEY_DEMO_STRANGER", "")
# "test" means the public Zcash testnet: payments by hand, but no attack lab, which needs a chain of its own.
DEMO_LAB = os.getenv("THIRDKEY_DEMO_NETWORK", "regtest") == "regtest"
# Which Zafe member is which person: director=<id>,accountant=<id>
DEMO_MEMBERS = dict(m.split("=", 1) for m in os.getenv("THIRDKEY_DEMO_MEMBERS", "").split(",") if "=" in m)
# Only the exact word "off" turns the AI review off.
# on: AI checks every payment and writes reports. reports: it only writes reports. off: no AI.
AI_MODE = os.getenv("THIRDKEY_AI", "on").strip().lower()
if AI_MODE not in ("on", "reports", "off"):
    raise SystemExit("THIRDKEY_AI must be on, reports or off")
# The company's own names, people and projects, separated by commas. The AI never gets these words.
PRIVATE_WORDS = tuple(w.strip() for w in os.getenv("THIRDKEY_PRIVATE_WORDS", "").split(",") if w.strip())
DB_PATH = os.getenv("THIRDKEY_DB", "thirdkey.sqlite")
PORT = int(os.getenv("THIRDKEY_PORT", "8010"))
COOLDOWN_SECONDS = float(os.getenv("THIRDKEY_COOLDOWN_HOURS", "24")) * 3600
POLL_SECONDS = float(os.getenv("THIRDKEY_POLL_SECONDS", "5"))
