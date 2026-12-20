"""Business descriptions stay in the browser. Only this fixed vocabulary can be sent."""
import json

from thirdkey.policy_ai import Query, SCHEMA, _unique
from thirdkey.rules import BOUNDS, MULTIPLIERS, RULE_GROUPS, describe, validate

PROFILE = {
    "Business": ("Software and IT", "Commerce", "Professional services", "Nonprofit", "Manufacturing"),
    "Operations": ("Weekday office hours", "Weekend work", "Around the clock", "Urgent expenses"),
    "Expenses": ("Subscriptions", "Contractors", "New suppliers", "Recurring invoices", "Payroll", "Infrastructure"),
    "Priorities": ("Fewer approvals", "Strict oversight", "Document every expense", "Limit new supplier risk"),
}
ALLOWED = frozenset(tag for tags in PROFILE.values() for tag in tags)


def architect_query(tags: list[str], language: str) -> Query:
    if language not in ("English", "Russian") or not tags or set(tags) - ALLOWED:
        raise ValueError("Choose at least one supported business characteristic.")
    profile = [tag for options in PROFILE.values() for tag in options if tag in tags]
    return Query(SCHEMA + """
Design a small set of practical additional treasury restrictions for this business.
Choose concrete parameters yourself. Explain EACH recommended group in """ + language + """.
Explain why the chosen numbers suit a selected characteristic and mention the tradeoff.
Do not invent business facts, payments, absolute amounts or local time zones. Hours are UTC.
Avoid shutting down essential operations. Recommend only relevant controls. Use positive factors.
Return JSON only with two objects: {"rules":{...},"reasons":{...}}.
Use flat rule keys and literal numeric values. Each reason is one short string, keyed by
the FIRST field in the corresponding group. Include every field of each selected group.
Groups: """ + json.dumps(RULE_GROUPS) + "\nBusiness characteristics: " + json.dumps(profile), architect=True)


def parse_architecture(text: str, current: dict):
    if not isinstance(text, str) or len(text) > 12000:
        raise ValueError("Invalid reply")
    answer = json.loads(text, object_pairs_hook=_unique)
    if type(answer) is not dict or set(answer) != {"rules", "reasons"}:
        raise ValueError("Invalid proposal")
    patch = validate(answer["rules"])
    reasons = answer["reasons"]
    if not patch or type(reasons) is not dict or set(reasons) != RULE_GROUPS.keys() & patch.keys():
        raise ValueError("Missing explanation")
    if any(type(v) is not str or not v.strip() or len(v) > 800 for v in reasons.values()):
        raise ValueError("Invalid explanation")
    if any(patch.get(k) == 0 for k in MULTIPLIERS):
        raise ValueError("Automatic shutdown is not supported")
    candidate = validate({**current, **patch})
    return reasons, candidate if candidate != current else None


def explain(rules, reasons):
    return [(describe({k: rules[k] for k in RULE_GROUPS[name]})[0], text)
            for name, text in reasons.items()]


def manual_rules(form, current):
    # Empty fields leave existing settings alone. Removal has a dedicated approval path.
    allowed = set(BOUNDS) | set(MULTIPLIERS) | {"night_start", "night_end", "require_memo", "version"}
    if set(form) - allowed or any(len(form.getlist(key)) != 1 for key in form):
        raise ValueError("Invalid form fields.")
    values = dict(current)
    for key in BOUNDS.keys() | set(MULTIPLIERS):
        raw = form.get(key, "")
        if raw:
            values[key] = float(raw) if key in MULTIPLIERS else int(raw)
    start, end = form.get("night_start"), form.get("night_end")
    if start or end:
        if not start or not end:
            raise ValueError("Enter both UTC hours.")
        values["night_hours_utc"] = [int(start), int(end)]
    memo = form.get("require_memo", "")
    if memo:
        if memo not in ("yes", "no"):
            raise ValueError("Invalid memo setting.")
        values["require_memo"] = memo == "yes"
    return validate(values)
