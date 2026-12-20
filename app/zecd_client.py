"""Client for zecd, a Zcash wallet server with a Bitcoin-style JSON-RPC API."""

from __future__ import annotations

import json
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import httpx

from app.config import ZECD_RPC_PASSWORD, ZECD_RPC_URL, ZECD_RPC_USER, ZECD_WALLET

_PAGE_SIZE = 500


class WalletError(Exception):
    """The wallet could not answer, so nothing is known about the payment."""


class SpendingWalletError(WalletError):
    """The connected wallet holds spending keys. The site only works with a viewing key."""


@dataclass(frozen=True)
class Payment:
    address: str
    txid: str
    amount: Decimal
    confirmations: int
    # Unix time the wallet first saw it, or its block time once mined. 0 if unknown: zecd
    # forgets mempool times when it restarts.
    time: int = 0


@dataclass(frozen=True)
class SentPayment:
    address: str
    txid: str
    amount: Decimal
    confirmations: int  # -1: the transaction expired and can never confirm
    memo: str = ""
    time: int = 0


def _url(wallet: str) -> str:
    return f"{ZECD_RPC_URL.rstrip('/')}/wallet/{wallet}" if wallet else ZECD_RPC_URL


async def _rpc(method: str, *params: Any, wallet: str = "") -> Any:
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.post(
                _url(wallet),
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


async def _require_safe_wallet(wallet: str) -> None:
    """Testnet only, and never a wallet that can spend: a leaked RPC password or a bug in the
    site must not be able to move the merchant's money."""
    chain = (await _rpc("getblockchaininfo"))["chain"]
    if chain != "test":
        raise WalletError(f"zecd is on chain '{chain}', but this prototype only runs on testnet")
    if (await _rpc("getwalletinfo", wallet=wallet)).get("private_keys_enabled", True):
        raise SpendingWalletError(
            f"The wallet '{wallet or 'default'}' holds spending keys, so ZecPay will not use it. "
            "Connect a watch-only wallet made from its viewing key: bash scripts/wallet.sh watch merchant"
        )


async def new_address(wallet: str = ZECD_WALLET) -> str:
    """A fresh shielded address, so each invoice can be matched to its own payment."""
    await _require_safe_wallet(wallet)
    return await _rpc("getnewaddress", wallet=wallet)


async def received_payments(wallet: str = ZECD_WALLET) -> list[Payment]:
    """Every unexpired payment the wallet received, including unconfirmed ones."""
    return [
        Payment(entry["address"], entry["txid"], Decimal(entry["amount"]), entry["confirmations"],
                int(entry.get("time") or 0))
        for entry in await _history(wallet)
        # -1 confirmations means the transaction expired and can never confirm.
        if entry["category"] == "receive" and entry["confirmations"] >= 0
    ]


async def sent_payments(wallet: str = ZECD_WALLET) -> list[SentPayment]:
    """Every payment made from this wallet. A full viewing key shows those too, with their memos,
    although the spending happens in another wallet."""
    return [
        SentPayment(entry.get("address") or "", entry["txid"], abs(Decimal(entry["amount"])),
                    entry["confirmations"], entry.get("memoStr") or "", int(entry.get("time") or 0))
        for entry in await _history(wallet)
        if entry["category"] == "send"
    ]


async def _history(wallet: str) -> list[dict[str, Any]]:
    await _require_safe_wallet(wallet)
    entries: list[dict[str, Any]] = []
    while True:
        page = await _rpc("listtransactions", "*", _PAGE_SIZE, len(entries), wallet=wallet)
        entries += page
        if len(page) < _PAGE_SIZE:
            return entries


async def is_shielded_address(address: str, wallet: str = ZECD_WALLET) -> bool:
    """Valid on testnet, and able to receive privately (not a transparent-only address)."""
    await _require_safe_wallet(wallet)
    result = await _rpc("validateaddress", address, wallet=wallet)
    return bool(result.get("isvalid")) and bool({"orchard", "sapling"} & set(result.get("receiver_types") or []))


async def is_own_address(address: str, wallet: str = ZECD_WALLET) -> bool:
    return bool((await _rpc("getaddressinfo", address, wallet=wallet)).get("ismine"))
