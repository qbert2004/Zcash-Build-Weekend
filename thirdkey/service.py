"""One pass over open proposals: rules, then AI, then reserve, then sign."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Awaitable, Callable, Protocol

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
    def __init__(self, store: Store, signer: Signer, infer: Callable[[str], Awaitable[dict[str, Any]]] | None):
        """Without `infer` the key works by rules only, and every decision records that."""
        self.store = store
        self.signer = signer
        self.infer = infer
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

    async def _handle(self, proposal: Proposal) -> None:
        verdict = self.store.verdict(proposal.id)
        if verdict is None:
            concerns, ai = [], {} if self.infer else {"off": True}
            if self.infer and not self.store.check(proposal):
                concerns, ai = await review(
                    proposal, self.store.snapshot(), time.time(), self.infer)
            verdict = self.store.decide(proposal, concerns, ai)
            if verdict == "refused":
                await asyncio.to_thread(self.signer.refuse, proposal.id)
        if verdict == "reserved" and not self.store.frozen():
            await asyncio.to_thread(self.signer.sign, proposal.id)
            self.store.mark_signed(proposal.id)
