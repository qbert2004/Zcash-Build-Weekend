"""Spending rules for the third key. Pure code: no AI, no I/O."""

from __future__ import annotations

from dataclasses import dataclass, field

DAY = 86_400
WEEK = 7 * DAY


@dataclass(frozen=True)
class Payment:
    address: str
    amount_zat: int
    memo: str = ""


@dataclass(frozen=True)
class Proposal:
    id: str
    author: str
    payments: tuple[Payment, ...]

    @property
    def total_zat(self) -> int:
        return sum(p.amount_zat for p in self.payments)


@dataclass(frozen=True)
class Limits:
    per_payment_zat: int
    daily_zat: int
    weekly_zat: int
    payee_daily_zat: int
    payments_per_day: int


@dataclass(frozen=True)
class Fee:
    """What the vault pays, in ZEC, to keep the third key working."""

    address: str
    zat: int
    days: int


@dataclass(frozen=True)
class Usage:
    """What the key has already signed, counted over rolling windows."""

    day_zat: int = 0
    week_zat: int = 0
    day_count: int = 0
    payee_day_zat: dict[str, int] = field(default_factory=dict)


def zec(zat: int) -> str:
    return f"{zat / 100_000_000:.8f}".rstrip("0").rstrip(".") + " ZEC"


def violations(
    proposal: Proposal,
    limits: Limits,
    usage: Usage,
    active_from: dict[str, float],
    frozen: bool,
    now: float,
) -> list[str]:
    """Every rule the proposal breaks. An empty list means the key may sign."""
    found: list[str] = []
    if frozen:
        found.append("The key is frozen")
    if not proposal.payments or any(p.amount_zat <= 0 for p in proposal.payments):
        found.append("The proposal has no valid payment")

    per_payee: dict[str, int] = {}
    for p in proposal.payments:
        per_payee[p.address] = per_payee.get(p.address, 0) + p.amount_zat

    for address, amount in per_payee.items():
        if address not in active_from:
            found.append("Recipient is not on the approved list")
        elif now < active_from[address]:
            hours = (active_from[address] - now) / 3600
            found.append(f"Recipient is new, {hours:.1f} hours of waiting left")
        payee_total = usage.payee_day_zat.get(address, 0) + amount
        if payee_total > limits.payee_daily_zat:
            found.append(f"{zec(payee_total)} to this recipient in 24 hours, the limit is {zec(limits.payee_daily_zat)}")

    total = proposal.total_zat
    if total > limits.per_payment_zat:
        found.append(f"{zec(total)} in one payment, the limit is {zec(limits.per_payment_zat)}")
    if usage.day_zat + total > limits.daily_zat:
        found.append(f"{zec(usage.day_zat + total)} in 24 hours, the limit is {zec(limits.daily_zat)}")
    if usage.week_zat + total > limits.weekly_zat:
        found.append(f"{zec(usage.week_zat + total)} in 7 days, the limit is {zec(limits.weekly_zat)}")
    if usage.day_count + 1 > limits.payments_per_day:
        found.append(f"Too many payments in 24 hours, the limit is {limits.payments_per_day}")
    return list(dict.fromkeys(found))
