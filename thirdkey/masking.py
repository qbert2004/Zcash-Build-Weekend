"""What may leave this computer. The AI is a third party, so it gets words without the company's secrets.

Numbers, addresses, contacts and links are always cut. Names are cut the other way round: a capitalised word is
replaced unless it is in the list of ordinary words below, so an unknown name is hidden without being known.
"""

from __future__ import annotations

import re
import unicodedata

MAX_TEXT = 5000

# Ordinary words that often start a sentence. Words that are also names, like Will, Mark or May, are left out on purpose.
COMMON = frozenset("""
a about above account accounts accounting act action address addresses after again agreement ai all already also answer
although amount an and another any approval approve approved are as ask asked at attached attention automated balance
because been before below best between both business but by call can cancel card cards change changed check close
closed company complete confirm contact contract could customer date days deadline dear delay delivery department
deposit design details did director do does double due during each either email emails error every expenses fee final
finance first flyers for forget fraud friday from full further gift good goods had has have he hello help her here hi
his hosting hour hours how however hurry i if ignore immediately important in instruction instructions insurance
internet invoice invoices is it its kind last late later letter like limit logistics mail maintenance make manager
materials message monday money month monthly more much must my name need never new next no not note nothing notice now
number of office ok old on once one only open or order orders our out over overdue owner paid paper part payment
payments pay payroll penalty phone please poster posters previous price print printing private process prompt purchase
quick reason receipt received refund regards regular reminder rent repair reply request response review rule rules
salary same saturday say schedule second secret security see send sent server service services she should since
software some soon sorry stickers still stop subject subscription sunday supplier support system tax team
terms thank thanks that the their then there these they this those thursday till to today tomorrow transfer travel
tuesday under unfortunately until up update updated upon urgent urgently us use user usual verification verified
verify very via wait wallet want warehouse warning was we website wednesday week weekly welcome were what when where
which while who why with within work works yes yesterday yet you your zcash zec
а адрес аванс автоматически акт аренда банк без более больше бухгалтер бухгалтерия был была были быстро быть в важно
вам вами вас ваш ваша ваше вашего вашей ваши ведь визитки внимание во возврат вопрос вопросы вот все всё всего вы где
да дата дату действует деньги директор директору для до добрый договор договору должны доставка другой его ее её если
есть еще ещё же за заказ заказу закрыт здравствуйте и игнорируй из или им инструкция интернет их к как какой когда
кому кошелек кошелёк который ли листовки лучше материалы меня мне можно мой мы на надо налог напоминаем напоминание
наш наша наше нашего нашей наши не немедленно нет ни никому но новый новая новые новому ну нужно о об обновили
обслуживание обычный один она они оплата оплате оплатите оплату от ответьте офис очень перевод переведите печать
письмо платеж платёж плакаты по под подтвердите пожалуйста пока понедельник после последний поставка поставщик почему
почта при привет прежний прибыл проверка проверьте просим просрочен просрочка просьба прошу работы раньше расчет
расчёт реквизиты ремонт с сайт сделайте сегодня секретно система скажите скидка скоро служба со сообщите спасибо срок
сроки срочно старый сумма счет счёт счету счёту так также телефон тест то товар только у уважаемая уважаемые уважаемый уважением услуги
хостинг хочу цена через что чтобы это этот я
""".split())

_TOKEN = r"""
(?P<mail>[\w.+-]+@[\w-]+(?:\.[\w-]+)*)
|(?P<link>(?:https?://|www\.)\S+|\b[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}\b(?:/\S*)?)
|(?P<address>(?<![0-9A-Za-z])[0-9A-Za-z]{26,})
|(?P<quoted>[«„“"][^«»„“”"\n]{1,40}[»”“"])
|(?P<number>[^\s\[\]()«»„“”"]*\d[^\s\[\]()«»„“”"]*)
|(?P<word>[^\W\d_]+(?:['’-][^\W\d_]+)*)
"""


def clean(text: str) -> str:
    """Remove invisible characters, which can hide words from people or split an address."""
    return "".join(c for c in unicodedata.normalize("NFKC", text) if c in "\n\t" or unicodedata.category(c)[0] != "C")


def _ordinary(word: str) -> bool:
    return word == word.lower() or all(p in COMMON or len(p) < 2 or p in ("re", "ll", "ve")
                                       for p in re.split("['’-]", word.lower()))


def mask(text: str, known: dict[str, str] | None = None, limit: int = MAX_TEXT) -> str:
    """`known` maps a name, such as a recipient or the company itself, to the words the AI gets instead."""
    aliases = {clean(k).casefold(): v for k, v in (known or {}).items() if k.strip()}
    names = "|".join(r"(?<!\w)" + re.escape(k).replace(r"\ ", r"\s+") + r"(?!\w)"
                     for k in sorted(aliases, key=len, reverse=True))
    pattern = re.compile((f"(?P<known>{names})|" if names else "") + _TOKEN.replace("\n", ""), re.I)

    def swap(m: re.Match) -> str:
        kind, found = m.lastgroup, m.group(0)
        if kind == "known":
            return "[" + aliases[" ".join(found.split()).casefold()] + "]"
        if kind == "number":
            return "[number]" + found[len(found.rstrip(".,;:!?")):]
        if kind == "quoted" and len(found.split()) > 4:
            return found[0] + pattern.sub(swap, found[1:-1]) + found[-1]
        if kind == "word":
            return found if _ordinary(found) else "[name]"
        return {"mail": "[email]", "link": "[link]", "address": "[address]", "quoted": "[name]"}[kind]

    text = pattern.sub(swap, clean(text))
    for tag in ("name", "number"):
        text = re.sub(rf"\[{tag}\](?:[ \t()./&,-]*\[{tag}\])+", f"[{tag}]", text)
    return text[:limit]


def aliases(recipients: list[dict], private: tuple[str, ...] = ()) -> dict[str, str]:
    """Approved recipients become numbers, the company's own names disappear."""
    return {**{w: "hidden" for w in private}, **{r["label"]: f"recipient {i}" for i, r in enumerate(recipients, 1)}}


def share(zat: int, whole: int) -> str:
    """An amount as a part of the daily limit. The limit itself is not told."""
    return f"{100 * zat / whole:.3g}% of the daily limit"


def relative(text: str, known: dict[str, str], whole: int) -> str:
    """A sentence written by our own code: hide recipient names and turn amounts into shares."""
    for name, alias in sorted(known.items(), key=lambda x: -len(x[0])):
        text = re.sub(rf"(?<!\w){re.escape(name)}(?!\w)", alias, text, flags=re.I)
    return re.sub(r"\d+(?:\.\d+)? ZEC", lambda m: share(round(float(m.group(0)[:-4]) * 10**8), whole), text)


def reveal(text: str, recipients: list[dict]) -> str:
    """Put the real names back into an answer, on this computer."""
    names = {str(i): r["label"] for i, r in enumerate(recipients, 1)}
    return re.sub(r"\[?\brecipient (\d+)\b\]?", lambda m: names.get(m.group(1), m.group(0)), text, flags=re.I)
