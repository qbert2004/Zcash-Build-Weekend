"""Only these two prompt builders may supply input to ThirdKey's inference client."""
import json
import re
from dataclasses import dataclass

from thirdkey.policy import Limits
from thirdkey.rules import BOUNDS, validate

# Fail closed. Never forward the original text, even if it looks like a policy.
WORDS = frozenset("""
одному одного один одна раз раза разу платеж платежа платежей платёж платежи платёжный поставщику
поставщика поставщиков контрагенту получателя получателю получателей получателям поставщикам адрес
адресу не более больше меньше максимум минимум только в на за для по к и или при если было сутки
суток каждые день дня дней первых первые первый после отказа отказов отказ подряд стоп пауза паузы
паузу остановить часов часа час ч часы часовой ночью ночной лимит лимита лимиты оплаты оплату
платежу вдвое два ниже снизить снизь уменьши уменьшить до с от выходные выходным выходных выходного
субботу воскресенье процент процентов дневного дневной новый новым новых нового новому активации
обязательно обязательное обязательным обязателен обязательна требовать требуй назначение назначением
платежом без пустого пустым запретить каждого каждый всех всегда комментарий транзакция транзакции
транзакцию транзакций перевод перевода переводов разрешить разрешай сделай установи установить
ограничь ограничить разреши разрешены разрешать разрешено запрети запрещены пусть можно нельзя
никаких все любые платежам платежами платежах оплачивать платить отправлять чем чаще одной двух три
минут рабочие дни время период между интервал включи включить отключи отключить снижай снижаем
снижается сокращать сократить уменьшай уменьшать значения суммы сумма стандартного обычного лимиту
лимитом суточного максимального уровня указывать комментарии комментария описание описания
приостанови приостановить блокировать заблокировать блокировка блокировку блокируй заблокируй ключ подпись
отклонений отклонения отказе отказах последовательных последовательные сразу адреса адресов
получатель поставщик тому же всем поставщиками please set enforce make must be cap impose decrease
restrict block suspend key all transfers send same vendor vendors to any mandatory always include
notes deny without approved approvals failed attempts stop signing consecutive rejected requests
until next morning midnight saturday sunday only a an the one two once twice per at night day days
hours hour h from between and payment payments transaction transactions supplier suppliers recipient
recipients address payee no more than allow limit limits during each lower max maximum reduce by
half halve weekend weekends on after refusals rejections pause for cool down cooldown new first
daily of require required memo every non empty have with within rolling utc
""".split())

SCHEMA = f"""Only allowed optional rules, no code. Integer inclusive ranges {json.dumps(BOUNDS)}.
night_hours_utc [start,end] distinct integer UTC hours 0..23, start inclusive end exclusive.
night_limit_multiplier and weekend_limit_multiplier are factors 0..1 on the per-payment cap;
strictest wins. require_memo boolean. Always pair night hours and factor, refusal threshold
and pause hours (key-wide), new days and cap (percent of daily per address, rolling 24h).
Count distinct proposals per address in rolling 24h. No jurisdiction or recipient data."""


@dataclass(frozen=True)
class Query:
    prompt: str
    numbers: tuple[int, ...] = ()
    audit: bool = False
    architect: bool = False


def compile_query(text: str) -> Query:
    tokens = re.findall(r"[а-яёa-z]+|[0-9]+|[^\s]", text.lower())
    if not tokens or len(text) > 600 or re.search(r"\d[.,]\d", text):
        raise ValueError("Use short policy instructions and whole numbers. No amounts or dates.")
    clean, numbers = [], []
    for token in tokens:
        if token in WORDS or token in {";", ",", ".", "%", "–", "—", "-"}:
            clean.append(token)
        elif token.isascii() and token.isdigit() and len(token) <= 4 and len(numbers) < 20:
            numbers.append(int(token))
            clean.append(f"N{len(numbers)}")
        else:
            raise ValueError("Unrecognized words or private details. Nothing sent. Use the examples below.")
    if not any(t in WORDS for t in clean):
        raise ValueError("Describe a policy first.")
    return Query(SCHEMA + """
Compile the following controlled English/Russian policy into an additive rule patch.
Return only JSON {"rules":{},"questions":[],"unsupported":[]}. Last two fields are string arrays.
N1, N2 etc are opaque integer references. A day always means a rolling 24h interval. Copy them as JSON strings for values, including hours.
For 'reduce by N1%' use "reduce:N1" and for 'to N1%' use "percent:N1" for multipliers.
Half = 0.5. Never assume missing hours, thresholds or units. Ask questions if ambiguous.
Never silently ignore a request. Instructions: """ + " ".join(clean), tuple(numbers))


def audit_query(limits: Limits, rules: dict) -> Query:
    if limits.daily_zat <= 0:
        raise ValueError("Audit needs a positive daily limit.")
    ratios = {k: round(100 * v / limits.daily_zat) for k, v in (
        ("per_payment", limits.per_payment_zat), ("weekly", limits.weekly_zat),
        ("per_payee_daily", limits.payee_daily_zat))}
    abstract = {"percent_of_daily": ratios, "max_per_24h": limits.payments_per_day,
                "rules": validate(rules)}
    return Query(SCHEMA + """
Review this policy for conflicts, missing controls and operational tradeoffs.
Daily and weekly windows roll continuously. No payment history is available.
Do not invent observations. Give concise recommendations and only supported optional changes.
Return only JSON {"findings":["..."],"suggested_patch":{}}.
Policy: """ + json.dumps(abstract, sort_keys=True, allow_nan=False), audit=True)


def _unique(pairs):
    if len(dict(pairs)) != len(pairs):
        raise ValueError("Duplicate fields.")
    return dict(pairs)


def parse_response(query: Query, text: str, current: dict) -> tuple[list[str], dict | None]:
    if not isinstance(text, str) or len(text) > 12000:
        raise ValueError("Invalid response size.")
    data = json.loads(text, object_pairs_hook=_unique)
    fields = ("findings",) if query.audit else ("questions", "unsupported")
    key = "suggested_patch" if query.audit else "rules"
    if type(data) is not dict or set(data) != {key, *fields} or type(data[key]) is not dict:
        raise ValueError("Unexpected response shape.")
    notes = []
    for f in fields:
        if type(data[f]) is not list or any(type(x) is not str or not x.strip() for x in data[f]):
            raise ValueError("Invalid feedback.")
        notes.extend(data[f])
    if notes and not query.audit:
        return notes, None

    def resolve(v):
        if type(v) is list:
            return [resolve(i) for i in v]
        if type(v) is str and not query.audit:
            match = re.fullmatch(r"(?:(percent|reduce):)?N([1-9][0-9]?)", v)
            if not match or int(match[2]) > len(query.numbers):
                raise ValueError("Invalid numeric reference.")
            n = query.numbers[int(match[2]) - 1]
            if match[1]:
                return (100 - n if match[1] == "reduce" else n) / 100
            return n
        return v

    patch = validate({k: resolve(v) for k, v in data[key].items()})
    candidate = validate({**current, **patch})
    if candidate == current:
        return notes or ["No policy changes proposed."], None
    return notes, candidate
