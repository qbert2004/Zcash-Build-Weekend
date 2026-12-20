"""One pass over open proposals: rules, then AI, then reserve, then sign. Beside it, AI reports on the history."""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Awaitable, Callable, Protocol

from thirdkey.analyst import REPORTS_PER_DAY, count, report
from thirdkey.policy import Proposal
from thirdkey.reviewer import review
from thirdkey.signer import SignerError
from thirdkey.store import Store

log = logging.getLogger(__name__)


class Signer(Protocol):
    def proposals(self) -> tuple[list[Proposal], list[Proposal]]: ...
    def sign(self, proposal_id: str) -> None: ...
    def refuse(self, proposal_id: str) -> None: ...


class Service:
    def __init__(self, store: Store, signer: Signer, infer: Callable[[str], Awaitable[dict[str, Any]]] | None,
                 analyst: Callable[[str], Awaitable[dict[str, Any]]] | None = None):
        """Without `infer` the key works by rules only, and every decision records that.

        `analyst` is the same kind of AI call, used for reports on the history. It never touches a signature.
        """
        self.store = store
        self.signer = signer
        self.infer = infer
        self.analyst = analyst
        self.analysing = False
        self._lock = asyncio.Lock()

    async def tick(self) -> None:
        async with self._lock:
            waiting, sent = await asyncio.to_thread(self.signer.proposals)
            self.store.credit_fees(sent)
            for proposal in waiting:
                try:
                    await self._handle(proposal)
                except SignerError as e:
                    log.warning("proposal %s: %s", proposal.id, e)

    def facts(self) -> list[dict]:
        network = getattr(self.signer, "network", {})
        snapshot = self.store.snapshot()
        overruled = {d["proposal_id"] for d in snapshot["decisions"] if d["verdict"] == "refused"
                     and network.get(d["proposal_id"], {}).get("status") == "Broadcast"}
        return count(snapshot, self.store.now(), self.store.limits, overruled)

    def analysis_due(self) -> bool:
        """A refusal is the moment when the two people need an explanation."""
        if not self.analyst or self.analysing or self.store.reports_today() >= REPORTS_PER_DAY:
            return False
        latest, last = self.store.snapshot()["decisions"][:1], self.store.last_report()
        return bool(latest) and latest[0]["verdict"] == "refused" and (not last or last["at"] < latest[0]["at"])

    async def analyse(self, asked_by: str) -> None:
        if self.analysing or not self.analyst:
            return
        self.analysing = True
        try:
            snapshot, now = self.store.snapshot(), self.store.now()
            self.store.save_report(asked_by, await report(snapshot, now, self.facts(), self.analyst))
        finally:
            self.analysing = False

    async def _handle(self, proposal: Proposal) -> None:
        verdict = self.store.verdict(proposal.id)
        if verdict is None:
            concerns, ai = [], {} if self.infer else {"off": True}
            if self.infer and not self.store.check(proposal):
                # Every AI check costs money, so a thief must not be able to ask for them without end.
                if self.store.reviews_today() >= 3 * self.store.limits.payments_per_day:
                    concerns = ["Too many AI reviews in 24 hours, two people must decide"]
                else:
                    concerns, ai = await review(
                        proposal, self.store.snapshot(), self.store.now(), self.infer)
            verdict = self.store.decide(proposal, concerns, ai)
            if verdict == "refused":
                await asyncio.to_thread(self.signer.refuse, proposal.id)
        if verdict == "reserved" and self.store.may_sign(proposal):
            await asyncio.to_thread(self.signer.sign, proposal.id)
            self.store.mark_signed(proposal.id)
