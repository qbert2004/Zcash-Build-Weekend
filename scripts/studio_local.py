"""Loopback Policy Studio with real Overpay and a separate wallet-free database."""
import os
import sys
from pathlib import Path

import uvicorn
from dotenv import dotenv_values
from starlette.middleware.trustedhost import TrustedHostMiddleware

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from thirdkey.overpay_client import infer
from thirdkey import config
from thirdkey.policy import Fee, Limits
from scripts.preview_vault import PreviewVault
from thirdkey.service import Service
from thirdkey.store import Store
from thirdkey.web import create_app


def read_token():
    values = dotenv_values(os.environ.get("STUDIO_ENV_FILE") or ROOT / ".env", encoding="utf-8-sig", interpolate=False)
    token = (values.get("OVERPAY_TOKEN") or "").strip()
    return "" if token == "your_overpay_api_token_here" else token


async def live_inference(prompt):
    # One order per explicit click. Never fall back to simulated replies.
    return await infer(prompt, token=read_token())


def local_app(simulate=False):
    folder = ROOT / "demo-data"
    folder.mkdir(exist_ok=True)
    limits = Limits(100000000, 150000000, 500000000, 150000000, 10)
    vault = None
    if simulate:
        fee = Fee("udemo1thirdkeyfee0000000003", 5000000, 30)
        store = Store(folder / "studio-simulation.sqlite", limits, fee=fee)
        vault = PreviewVault(store)
    else:
        store = Store(folder / "studio-preview.sqlite", limits, cooldown=0)
    mode = "off" if config.AI_MODE == "off" else "reports"
    service = Service.private_service(store, vault, mode, config.LOCAL_MODEL, config.PRIVATE_WORDS)
    app = create_app(store, service, {"director": "director-demo", "accountant": "accountant-demo"},
                     demo=vault, policy_infer=live_inference if mode != "off" else None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
    app.state.studio_token_ready = lambda: bool(read_token())
    return app


if __name__ == "__main__":
    uvicorn.run(local_app(simulate="--simulate" in sys.argv), host="127.0.0.1", port=8011)
