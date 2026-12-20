"""One pass over open proposals: local rules, then reserve, then sign."""

from __future__ import annotations

import asyncio
import logging
from typing import Protocol

from thirdkey.policy import Proposal
from thirdkey.signer import SignerError
from thirdkey.store import Store

log = logging.getLogger(__name__)


class Signer(Protocol):
    def proposals(self) -> tuple[list[Proposal], list[Proposal]]: ...
    def sign(self, proposal_id: str) -> None: ...
    def refuse(self, proposal_id: str) -> None: ...


class Service:
    def __init__(self, store: Store, signer: Signer):
        self.store = store
        self.signer = signer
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
            verdict = self.store.decide(proposal, ai={"off": True})
            if verdict == "refused":
                await asyncio.to_thread(self.signer.refuse, proposal.id)
        if verdict == "reserved" and self.store.may_sign(proposal):
            await asyncio.to_thread(self.signer.sign, proposal.id)
            self.store.mark_signed(proposal.id)
