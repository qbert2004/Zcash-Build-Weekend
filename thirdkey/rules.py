"""Local restrictions on top of the vault's immutable base limits."""
from datetime import datetime, timezone
from decimal import Decimal

from thirdkey.policy import DAY, Limits, Proposal, Usage

BOUNDS = {
    "max_payments_per_payee_24h": (1, 1000),
    "cooloff_after_refusals": (1, 100),
    "cooloff_hours": (1, 168),
    "new_recipient_days": (1, 365),
    "new_recipient_cap_pct": (1, 100),
}
MULTIPLIERS = ("night_limit_multiplier", "weekend_limit_multiplier")
PAIRS = (("cooloff_after_refusals", "cooloff_hours"),
         ("night_hours_utc", "night_limit_multiplier"),
         ("new_recipient_days", "new_recipient_cap_pct"))
RULE_GROUPS = {keys[0]: keys for keys in (
    ("max_payments_per_payee_24h",), *PAIRS, ("weekend_limit_multiplier",), ("require_memo",)
)}


def validate(rules: dict) -> dict:
    if type(rules) is not dict:
        raise ValueError("Expected a rule object.")
    for key, v in rules.items():
        if key in BOUNDS:
            lo, hi = BOUNDS[key]
            valid = type(v) is int and lo <= v <= hi
        elif key in MULTIPLIERS:
            valid = type(v) in (int, float) and 0 <= v <= 1
        elif key == "require_memo":
            valid = type(v) is bool
        elif key == "night_hours_utc":
            valid = (type(v) is list and len(v) == 2
                     and all(type(h) is int and 0 <= h <= 23 for h in v) and v[0] != v[1])
        else:
            raise ValueError("Unknown policy field.")
        if not valid:
            raise ValueError(f"Invalid value for {key}.")
    for a, b in PAIRS:
        if (a in rules) != (b in rules):
            raise ValueError(f"Specify both {a} and {b}.")
    return rules


def describe(r: dict) -> list[str]:
    lines = []
    if "max_payments_per_payee_24h" in r:
        lines.append(f"Up to {r['max_payments_per_payee_24h']} proposals per address in rolling 24 hours.")
    if "cooloff_hours" in r:
        lines.append(f"Pause this key for {r['cooloff_hours']} h after {r['cooloff_after_refusals']} consecutive refusals.")
    if "night_hours_utc" in r:
        start, end = r["night_hours_utc"]
        lines.append(f"{start:02}:00–{end:02}:00 UTC · payment limit × {r['night_limit_multiplier']}.")
    if "weekend_limit_multiplier" in r:
        lines.append(f"Sat–Sun UTC · payment limit × {r['weekend_limit_multiplier']}.")
    if "new_recipient_days" in r:
        lines.append(f"First {r['new_recipient_days']} days after activation · per address up to "
                     f"{r['new_recipient_cap_pct']}% of the daily budget in rolling 24 hours.")
    if "require_memo" in r:
        lines.append("Memo required on every output." if r["require_memo"] else "Memo optional.")
    return lines


def check_rules(r: dict, proposal: Proposal, limits: Limits, usage: Usage,
                active: dict, counts: dict, pause_until: float, now: float) -> list[str]:
    errors = []
    if pause_until > now:
        errors.append("Refusal cooldown in progress")
    dt = datetime.fromtimestamp(now, timezone.utc)
    factor = r.get("weekend_limit_multiplier", 1) if dt.weekday() >= 5 else 1
    if "night_hours_utc" in r:
        start, end = r["night_hours_utc"]
        if (dt.hour - start) % 24 < (end - start) % 24:
            factor = min(factor, r["night_limit_multiplier"])
    if factor < 1 and proposal.total_zat > int(limits.per_payment_zat * Decimal(str(factor))):
        errors.append("Time-based payment limit exceeded")
    totals = {}
    for p in proposal.payments:
        totals[p.address] = totals.get(p.address, 0) + p.amount_zat
    if r.get("require_memo") and any(not p.memo.strip() for p in proposal.payments):
        errors.append("Memo required on every output")
    for address, amount in totals.items():
        if counts.get(address, 0) >= r.get("max_payments_per_payee_24h", float("inf")):
            errors.append("Recipient proposal count reached for rolling 24 hours")
        if ("new_recipient_days" in r and address in active
                and 0 <= now - active[address] < r["new_recipient_days"] * DAY
                and usage.payee_day_zat.get(address, 0) + amount >
                limits.daily_zat * r["new_recipient_cap_pct"] // 100):
            errors.append("New recipient daily limit exceeded")
    return list(dict.fromkeys(errors))
