"""Talks to the headless Zafe member that holds the third key share."""

from __future__ import annotations

import json
import re
import subprocess

from thirdkey.policy import Payment, Proposal

_ID = re.compile(r"[0-9a-f]{32}")


class SignerError(Exception):
    pass


class ZafeSigner:
    def __init__(self, command: list[str], timeout: float = 180):
        self.command = command
        self.timeout = timeout
        self.network: dict[str, dict] = {}

    def _run(self, *args: str) -> str:
        try:
            done = subprocess.run(
                [*self.command, *args], stdin=subprocess.DEVNULL, capture_output=True, timeout=self.timeout,
                encoding="utf-8", errors="replace",
            )
        except (OSError, subprocess.TimeoutExpired) as e:
            raise SignerError(f"{args[0]}: {type(e).__name__}") from e
        if done.returncode:
            last = (done.stderr.strip() or done.stdout.strip()).splitlines()[-1:]
            raise SignerError(f"{args[0]}: {last[0] if last else done.returncode}")
        return done.stdout

    @staticmethod
    def _checked(proposal_id: str) -> str:
        if not _ID.fullmatch(proposal_id):
            raise SignerError("bad proposal id")
        return proposal_id

    def proposals(self) -> tuple[list[Proposal], list[Proposal]]:
        """Return (waiting for signatures, already in a block).

        Zafe calls a payment Broadcast as soon as a member reports the signed transaction, even if it
        never reached the network, so only a block counts as paid.
        """
        rows = json.loads(self._run("proposals", "--json"))
        self.network = {
            self._checked(r["id"]): {"status": r["status"], "signatures": len(r.get("approvals", [])),
                                     "txid": r.get("txid"), "block": r.get("mined_height"), "author": r["author"],
                                     "approved": r.get("approvals", []), "declined": r.get("rejections", [])}
            for r in rows
        }

        def pick(*statuses: str, mined: bool = False) -> list[Proposal]:
            return [
                Proposal(
                    self._checked(r["id"]), r["author"],
                    tuple(Payment(p["address"], p["amount_zat"], p["memo"]) for p in r["payments"]),
                )
                for r in sorted(rows, key=lambda r: r["created_at"])
                if r["status"] in statuses and (not mined or r.get("mined_height"))
            ]
        return pick("Open", "Approved"), pick("Broadcast", mined=True)

    def balance(self) -> dict[str, int]:
        """Read the vault's balance and the chain height from the bot's own wallet."""
        words = self._run("sync").split()
        found = dict(zip(words[::2], words[1::2]))
        try:
            return {"height": int(found["height"]), "total_zat": int(found["total"])}
        except (KeyError, ValueError) as e:
            raise SignerError("sync: unexpected answer") from e

    def sign(self, proposal_id: str) -> None:
        """Safe to repeat: Zafe returns the existing signature if there is one."""
        out = self._run("approve", self._checked(proposal_id))
        if "approved and signed" not in out:
            raise SignerError("approve: no signature was produced")

    def refill(self) -> None:
        """Zafe signs at once from a stock of one-time nonces that each member prepares in advance. Every proposal
        uses some, and the stock lasts for about 16. The app refills it by itself, a headless member must ask."""
        self._run("pool")

    def refuse(self, proposal_id: str) -> None:
        self._run("reject", self._checked(proposal_id))
