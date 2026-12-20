"""Run the panel and the signer loop: python -m thirdkey [env file]"""

import sys

import uvicorn
from dotenv import load_dotenv

if len(sys.argv) > 1 and not load_dotenv(sys.argv[1], override=True):
    sys.exit(f"Cannot read settings from {sys.argv[1]}")

from app.overpay_client import infer_with_backup
from thirdkey import config
from thirdkey.service import Service
from thirdkey.signer import ZafeSigner
from thirdkey.store import Store
from thirdkey.web import create_app

store = Store(config.DB_PATH, config.limits(), config.COOLDOWN_SECONDS, config.fee())
service = Service(store, ZafeSigner(config.zafe_command()))
uvicorn.run(create_app(store, service, config.codes(), config.POLL_SECONDS,
                       infer=infer_with_backup if config.AI_ON else None), host="127.0.0.1", port=8010)
