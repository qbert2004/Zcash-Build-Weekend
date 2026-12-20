"""One pass over open proposals: rules, then AI, then reserve, then sign. Beside it, AI reads letters and the history."""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Awaitable, Callable, Protocol

from thirdkey.analyst import REPORTS_PER_DAY, count, report
from thirdkey.letters import inspect, judge, read
from thirdkey.local_analysis import LocalModel, local_letter, local_report
from thirdkey.masking import aliases, mask
from thirdkey.policy import Proposal
from thirdkey.reviewer import review
from thirdkey.signer import SignerError
from thirdkey.store import Store

log = logging.getLogger(__name__)


class Signer(Protocol):
    def proposals(self) -> tuple[list[Proposal], list[Proposal]]: ...
    def sign(self, proposal_id: str) -> None: ...
    def refuse(self, proposal_id: str) -> None: ...
    def refill(self) -> None: ...


class Service:
    def __init__(self, store: Store, signer: Signer, infer: Callable[[str], Awaitable[dict[str, Any]]] | None,
                 analyst: Callable[[str], Awaitable[dict[str, Any]]] | None = None, private: tuple[str, ...] = ()):
        """Without `infer` the key works by rules only, and every decision records that.

        `analyst` is the same kind of AI call, used for letters and for reports on the history. It never touches
        a signature. `private` are words that no AI may get, such as the name of the company.
        """
        self.private = private
        self.letters: dict[str, dict] = {}  # the last letter of each person, in memory only
        self.store = store
        self.signer = signer
        self.infer = infer
        self.analyst = analyst
        self.local_checks = False
        self.missing_model = False
        self.analysing = False
        self._refill = True
        self._lock = asyncio.Lock()

    @classmethod
    def private_service(cls, store, signer, mode, model_path="", private=()):
        # Explicit "on" always requires a local AI answer before signing ordinary payments.
        model = LocalModel(model_path) if model_path or mode == "on" else None
        service = cls(store, signer, model if mode == "on" else None,
                      model if mode in ("on", "reports") else None, private)
        service.missing_model = mode == "on" and not model_path
        service.local_checks = mode in ("reports", "on") and not model_path
        return service

    @property
    def can_analyse(self):
        return self.local_checks or self.analyst is not None

    async def tick(self) -> None:
        async with self._lock:
            waiting, sent = await asyncio.to_thread(self.signer.proposals)
            self.store.credit_fees(sent)
            self._refill = self._refill or any(self.store.verdict(p.id) is None for p in waiting)
            for proposal in waiting:
                try:
                    await self._handle(proposal)
                except SignerError as e:
                    log.warning("proposal %s: %s", proposal.id, e)
            if self._refill:  # after the signing, so it delays nothing
                try:
                    await asyncio.to_thread(self.signer.refill)
                    self._refill = False
                except SignerError as e:
                    log.warning("refill: %s", e)

    def facts(self) -> list[dict]:
        network = getattr(self.signer, "network", {})
        snapshot = self.store.snapshot()
        overruled = {d["proposal_id"] for d in snapshot["decisions"] if d["verdict"] == "refused"
                     and network.get(d["proposal_id"], {}).get("status") == "Broadcast"}
        return count(snapshot, self.store.now(), self.store.limits, overruled)

    def analysis_due(self) -> bool:
        """A refusal is the moment when the two people need an explanation."""
        if not self.can_analyse or self.analysing or self.store.reports_today() >= REPORTS_PER_DAY:
            return False
        latest, last = self.store.snapshot()["decisions"][:1], self.store.last_report()
        return bool(latest) and latest[0]["verdict"] == "refused" and (not last or last["at"] < latest[0]["at"])

    async def analyse(self, asked_by: str) -> None:
        if self.analysing or not self.can_analyse:
            return
        self.analysing = True
        try:
            snapshot, now = self.store.snapshot(), self.store.now()
            if self.local_checks:
                self.store.save_report(asked_by, local_report(snapshot, self.facts()))
                return
            self.store.save_report(asked_by, await report(
                snapshot, now, self.facts(), self.analyst, self.store.limits.daily_zat, self.private))
        finally:
            self.analysing = False

    def check_letter(self, who: str, text: str) -> None:
        """The part that needs no AI and sends nothing anywhere."""
        facts = inspect(text, self.store.snapshot(), self.store.now(), self.store.limits)
        level = judge(facts, [])
        self.letters[who] = {
            "id": self.store.save_letter(who, level, facts["strangers"]), "text": text, "hide": (), "facts": facts,
            "level": level, "signs": [], "ai": "", "masked": self._masked(text, ())}

    def hide_words(self, who: str, words: tuple[str, ...]) -> None:
        letter = self.letters[who]
        letter["hide"] += words
        letter["masked"] = self._masked(letter["text"], letter["hide"])

    def _masked(self, text: str, hide: tuple[str, ...]) -> str:
        return mask(text, aliases(self.store.snapshot()["recipients"], (*self.private, *hide)))

    async def read_letter(self, who: str) -> None:
        """Send the masked text that the person has just seen, and nothing else."""
        letter = self.letters.get(who)
        if not self.can_analyse or not letter or letter["ai"] in ("reading", "done"):
            return
        letter["ai"] = "reading"
        self.store.letter_sent_to_ai(letter["id"])
        answer = (local_letter(letter["masked"]) if self.local_checks
                  else await read(letter["masked"], self.analyst))
        if "error" in answer:
            letter["ai"] = "error"
            return
        letter.update(signs=answer["signs"], level=judge(letter["facts"], answer["signs"]), ai="done",
                      model=answer["model"], cost_cents=answer["cost_cents"])
        self.store.letter_read(letter["id"], letter["level"], [s["sign"] for s in letter["signs"]], local=self.local_checks)

    async def _handle(self, proposal: Proposal) -> None:
        verdict = self.store.verdict(proposal.id)
        if verdict is None:
            ask = self.infer and not self.store.is_due_fee(proposal)
            concerns, ai = [], {} if ask else {"off": True}
            if ask and not self.store.check(proposal):
                # Every AI check costs money, so a thief must not be able to ask for them without end.
                if self.store.reviews_today() >= 3 * self.store.limits.payments_per_day:
                    concerns = ["Too many AI reviews in 24 hours, two people must decide"]
                else:
                    concerns, ai = await review(
                        proposal, self.store.snapshot(), self.store.now(), self.infer,
                        self.store.limits.daily_zat, self.private)
            verdict = self.store.decide(proposal, concerns, ai)
            if verdict == "refused":
                await asyncio.to_thread(self.signer.refuse, proposal.id)
        if verdict == "reserved" and self.store.may_sign(proposal):
            await asyncio.to_thread(self.signer.sign, proposal.id)
            self.store.mark_signed(proposal.id)
