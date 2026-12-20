"""Run the panel and the signer loop: python -m thirdkey [env file]"""

import sys

import uvicorn
from dotenv import load_dotenv

if len(sys.argv) > 1 and not load_dotenv(sys.argv[1], override=True):
    sys.exit(f"Cannot read settings from {sys.argv[1]}")

from thirdkey.overpay_client import infer_with_backup  # first: it reads .env, which config needs
from thirdkey import config
from thirdkey.demo import Demo
from thirdkey.service import Service
from thirdkey.signer import ZafeSigner
from thirdkey.store import Store
from thirdkey.web import create_app

store = Store(config.DB_PATH, config.limits(), config.COOLDOWN_SECONDS, config.fee())
service = Service.private_service(store, ZafeSigner(config.zafe_command()), config.AI_MODE,
                                  config.LOCAL_MODEL, config.PRIVATE_WORDS)
command = config.demo_command()
demo = Demo(command, config.DEMO_SHOP, config.DEMO_MEMBERS, config.DEMO_STRANGER, lab=config.DEMO_LAB) if command else None
print(f"ThirdKey is at http://127.0.0.1:{config.PORT}", flush=True)
uvicorn.run(create_app(store, service, config.codes(), config.POLL_SECONDS, demo,
                       policy_infer=infer_with_backup if config.AI_MODE != "off" else None),
            host="127.0.0.1", port=config.PORT, log_level="warning", server_header=False)
