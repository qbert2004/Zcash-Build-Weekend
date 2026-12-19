"""Client for zecd, a Zcash wallet server with a Bitcoin-style JSON-RPC API."""

from __future__ import annotations

import json
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import httpx

from app.config import ZECD_RPC_PASSWORD, ZECD_RPC_URL, ZECD_RPC_USER

_PAGE_SIZE = 500


class WalletError(Exception):
    """The wallet could not answer, so nothing is known about the payment."""


@dataclass(frozen=True)
class Payment:
    address: str
    txid: str
    amount: Decimal
    confirmations: int
    # Unix time the wallet first saw it, or its block time once mined. 0 if unknown: zecd
    # forgets mempool times when it restarts.
    time: int = 0


async def _rpc(method: str, *params: Any) -> Any:
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.post(
                ZECD_RPC_URL,
                auth=(ZECD_RPC_USER, ZECD_RPC_PASSWORD),
                content=json.dumps({"jsonrpc": "1.0", "id": "zecpay", "method": method, "params": params}),
            )
        if response.status_code == 401:
            raise WalletError("zecd rejected the RPC user or password")
        # Decimal, not float: amounts are compared exactly.
        body = json.loads(response.text, parse_float=Decimal)
    except (httpx.HTTPError, json.JSONDecodeError) as error:
        raise WalletError(f"zecd is not reachable: {error}") from error
    if body.get("error"):
        raise WalletError(f"zecd: {body['error']['message']}")
    return body["result"]


async def _require_testnet() -> None:
    chain = (await _rpc("getblockchaininfo"))["chain"]
    if chain != "test":
        raise WalletError(f"zecd is on chain '{chain}', but this prototype only runs on testnet")


async def new_address() -> str:
    """A fresh shielded address, so each invoice can be matched to its own payment."""
    await _require_testnet()
    return await _rpc("getnewaddress")


async def received_payments() -> list[Payment]:
    """Every unexpired payment the wallet received, including unconfirmed ones."""
    await _require_testnet()
    payments = []
    skip = 0
    while True:
        page = await _rpc("listtransactions", "*", _PAGE_SIZE, skip)
        payments += [
            Payment(entry["address"], entry["txid"], Decimal(entry["amount"]), entry["confirmations"],
                    int(entry.get("time") or 0))
            for entry in page
            # -1 confirmations means the transaction expired and can never confirm.
            if entry["category"] == "receive" and entry["confirmations"] >= 0
        ]
        if len(page) < _PAGE_SIZE:
            return payments
        skip += _PAGE_SIZE
