"""Run the real ThirdKey service for one pass, inside the live test.

The AI is replaced by one that is fully fooled and calls every payment clean,
so this test shows what the coded limits stop on their own.
"""

import asyncio
import json
import logging
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from thirdkey.policy import Fee, Limits
from thirdkey.service import Service
from thirdkey.signer import ZafeSigner
from thirdkey.store import Store

ZEC = 100_000_000
logging.basicConfig(level=logging.WARNING)
work = Path(os.environ["LIVE_WORK"])
store = Store(work / "thirdkey.sqlite", Limits(ZEC, 3 * ZEC // 2, 5 * ZEC, 3 * ZEC // 2, 10), cooldown=0,
              fee=Fee(os.environ["LIVE_FEE"], ZEC // 20, 30))


async def fooled_ai(prompt):
    return {"description": '{"suspicious": false, "reason": "looks fine"}', "model": "fooled-stub"}


match sys.argv[1:]:
    case ["add", address, label]:
        store.confirm(store.ask("recipient", "accountant", address, label), "director")
    case ["freeze", who]:
        store.freeze(who)
    case ["tick"]:
        known = {d["proposal_id"] for d in store.snapshot()["decisions"]}
        signer = ZafeSigner([os.environ["LIVE_ZAFE"], "--home", str(work / "bot")])
        asyncio.run(Service(store, signer, fooled_ai).tick())
        for d in store.snapshot()["decisions"]:
            if d["proposal_id"] not in known:
                print("THIRDKEY", d["verdict"].upper(), d["total_zat"] / ZEC, "ZEC", "; ".join(d["reasons"]))
    case ["report"]:
        print("key paid for, days:", round((store.snapshot()["paid_until"] - time.time()) / 86400))
        print("audit log intact:", store.audit_intact())
        print("signed by the key in 24 h:", store.snapshot()["usage"].day_zat / ZEC, "ZEC")
    case _:
        sys.exit("usage: run_key.py add|freeze|tick|report")
