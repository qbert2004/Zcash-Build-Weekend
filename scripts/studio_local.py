"""Loopback Policy Studio with real Overpay and a separate wallet-free database."""
import sys
from pathlib import Path

import uvicorn
from dotenv import dotenv_values
from starlette.middleware.trustedhost import TrustedHostMiddleware

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.overpay_client import infer
from thirdkey.policy import Limits
from thirdkey.service import Service
from thirdkey.store import Store
from thirdkey.web import create_app


def read_token():
    values = dotenv_values(ROOT / ".env", encoding="utf-8-sig", interpolate=False)
    token = (values.get("OVERPAY_TOKEN") or "").strip()
    return "" if token == "your_overpay_api_token_here" else token


async def live_inference(prompt):
    # One order per explicit click. Never fall back to simulated replies.
    return await infer(prompt, token=read_token())


def local_app():
    folder = ROOT / "demo-data"
    folder.mkdir(exist_ok=True)
    store = Store(folder / "studio-preview.sqlite", Limits(100000000, 150000000, 500000000, 150000000, 10),
                  cooldown=0)
    app = create_app(store, Service(store, None),
                     {"director": "director-demo", "accountant": "accountant-demo"}, infer=live_inference)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
    app.state.studio_token_ready = lambda: bool(read_token())
    return app


if __name__ == "__main__":
    uvicorn.run(local_app(), host="127.0.0.1", port=8010)
