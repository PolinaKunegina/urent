"""Планы на неделю из чатов: партнёр написал план текстом в общий чат или переслал туда сообщение бота.

Шаблон бота («План на неделю (Сб 19.12 - Пт 25.12)… 1. Первые касания…») разбирается точно.
Свободный текст разбирается по ключевым словам построчно: первые касания, повторные (прогрев), продажи.
Автору бот показывает, что понял; поправить можно командой /plan, она заменяет план из чата.
"""
from __future__ import annotations

import re
from datetime import date, timedelta

from .funnel import FIRST, REPEAT, title_of
from .partner_tree import sat_fri_week

CHAT = "chat"                      # источник плана в базе; план из диалога /plan идёт как «bot»
UNKNOWN_PRODUCT = "Продукт не указан"

_START_RE = re.compile(r"^\W{0,3}(?:мой\s+)?план\b(?!\s*/\s*факт)", re.I)
_ITEM_NO_RE = re.compile(r"^\s*\d{1,2}\s*[.)]\s*")
_BULLET_RE = re.compile(r"^\s*[-•*\u2013\u2014]\s*")
_MONEY_RE = re.compile(r"\d[\d\s\u00a0]*(?:[.,]\d+)?\s*(?:₽|руб\w*|р\.|р\b|т\.?\s?р\.?|тыс\w*)", re.I)
_DATE_RE = re.compile(r"\b\d{1,2}[./]\d{1,2}(?:[./]\d{2,4})?\b")
_RANGE_RE = re.compile(r"(\d{1,2})[./](\d{1,2})(?:[./]\d{2,4})?\s*(?:-|\u2013|\u2014|по|до)\s*(?:[а-я]{2}\s+)?(\d{1,2})[./](\d{1,2})")
_DAYS_RE = re.compile(r"\bс\s+(\d{1,2})\s*(?:-?(?:го|ое))?\s+по\s+(\d{1,2})", re.I)
_WORDS = {"один": 1, "одна": 1, "одну": 1, "одного": 1, "два": 2, "две": 2, "двое": 2, "двух": 2,
          "три": 3, "трое": 3, "трех": 3, "четыре": 4, "четверо": 4, "пять": 5, "пятеро": 5,
          "шесть": 6, "семь": 7, "восемь": 8, "девять": 9, "десять": 10}

_SALES_RE = re.compile(r"продаж|продать|продам|сделк")
_REPEAT_RE = re.compile(r"повторн|прогрев")
_FIRST_RE = re.compile(r"перв\w*\s+касан|касани\w*\s+с\s+нов|нов\w*\s+(?:лид|контакт|люд|человек|знакомств)|привлеч")
_BOOK_RE = re.compile(r"\bклу\b|книг|трек|игр\w*\s+в\s+себя")


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", str(s or "").lower().replace("ё", "е")).strip()


def looks_like_plan(text: str) -> bool:
    """Сообщение начинается со слова «План» (не «План/факт» и не «Планы…») и в нём есть цифры."""
    t = (text or "").strip()
    return bool(_START_RE.search(t)) and bool(re.search(r"\d", t))


def _count(line: str) -> int | None:
    """Число людей или штук в строке: без номера пункта, без денег и дат. «Трое» тоже число."""
    s = _ITEM_NO_RE.sub("", _norm(line))
    s = _DATE_RE.sub(" ", _MONEY_RE.sub(" ", s))
    s = re.sub(r"\d{1,3}(?:[ \u00a0]\d{3})+", " ", s)          # «50 000» без знака рубля тоже деньги
    m = re.search(r"(?<![\d\w])(\d{1,4})(?![\d\w])", s)
    if m:
        return int(m.group(1))
    return next((_WORDS[w] for w in re.findall(r"[а-я]+", s) if w in _WORDS), None)


def _catalog(products) -> list[tuple[str, float, list[str]]]:
    """Справочник в одном виде: (название, цена, синонимы). Принимает Product и пары (название, цена)."""
    out = []
    for p in products or []:
        if isinstance(p, (tuple, list)):
            out.append((str(p[0]), float(p[1] or 0), []))
        else:
            out.append((p.name, float(p.price or 0), list(getattr(p, "aliases", None) or [])))
    return out


def guess_product(line: str, products) -> tuple[str, float]:
    """(продукт из справочника, цена) по тексту строки; ("", 0), если продукт не назван."""
    n = _norm(line)
    cat = _catalog(products)
    rules = sorted(((_norm(a), name, price) for name, price, aliases in cat for a in [name, *aliases] if _norm(a)),
                   key=lambda r: -len(r[0]))
    for alias, name, price in rules:
        if alias in n:
            return name, price
    if _BOOK_RE.search(n):                       # «КЛУ», «книга», «первый трек»: вход в воронку
        hit = next(((name, price) for name, price, _ in cat if "книг" in _norm(name)), None)
        return hit or ("Книга ЛУ", 5000.0)
    return "", 0.0


def plan_week(text: str, sent: date) -> tuple[date, date]:
    """Неделя Сб-Пт, к которой относится план.

    Даты в первых строках («21.12 - 27.12», «с 21 по 27»): берём ту неделю Сб-Пт, с которой больше
    общих дней. Дат нет: план, написанный в пятницу, идёт на следующую неделю, в остальные дни на текущую."""
    head = _norm(" ".join((text or "").splitlines()[:3]))
    span = None
    m = _RANGE_RE.search(head)
    if m:
        d1, m1, d2, m2 = (int(x) for x in m.groups())
        span = _near(sent, d1, m1), _near(sent, d2, m2)
    else:
        m = _DAYS_RE.search(head)
        if m:
            d1, d2 = int(m.group(1)), int(m.group(2))
            a = _near(sent, d1, sent.month)
            b = _near(sent, d2, sent.month) if a else None
            if a and b and b < a:                # «с 29 по 4»: конец в следующем месяце
                nxt = (a.replace(day=1) + timedelta(days=32)).replace(day=1)
                b = _safe(nxt.year, nxt.month, d2)
            span = a, b
    if span and span[0] and span[1] and span[0] <= span[1]:
        a, b = span
        weeks = {sat_fri_week(a + timedelta(days=i)) for i in range((b - a).days + 1)}
        overlap = lambda w: (min(w[1], b) - max(w[0], a)).days + 1
        return max(sorted(weeks), key=overlap)   # при равенстве более ранняя неделя
    if sent.weekday() == 4:
        start, _ = sat_fri_week(sent)
        return start + timedelta(days=7), start + timedelta(days=13)
    return sat_fri_week(sent)


def _safe(y: int, m: int, d: int) -> date | None:
    try:
        return date(y, m, d)
    except ValueError:
        return None


def _near(sent: date, day: int, month: int) -> date | None:
    """Дата «день.месяц» в том году, где она ближе всего к дате сообщения (декабрь и январь рядом)."""
    options = [x for x in (_safe(y, month, day) for y in (sent.year - 1, sent.year, sent.year + 1)) if x]
    return min(options, key=lambda x: abs((x - sent).days)) if options else None


def _item(line: str, products, default_one: bool = False) -> dict | None:
    """Строка продажи → {"product", "count", "price", "total"}."""
    name, price = guess_product(line, products)
    m = re.search(r"(\d{1,4})\s*шт", _norm(line))
    count = int(m.group(1)) if m else _count(line)
    if count is None and name and default_one:
        count = 1                                # «первый трек за 5000 руб.»: продукт назван, штук одна
    if not count:
        return None
    return {"product": name or UNKNOWN_PRODUCT, "count": count, "price": price, "total": count * price}


def parse_chat_plan(text: str, sent: date, products=None) -> dict | None:
    """План из текста сообщения. None, если ни одной цифры плана не нашлось."""
    if not looks_like_plan(text):
        return None
    first = repeat = None
    sales = {"own": [], "net": []}
    header_count = {"own": None, "net": None}
    section = None                               # идём по разделу продаж: own | net
    for raw in (text or "").splitlines()[1:]:
        line = _norm(raw)
        if not line:
            section = None                       # пустая строка закрывает раздел продаж
            continue
        if "сумм" in line:                       # итоговые строки шаблона и «продажи на сумму…»: это деньги
            continue
        numbered, bullet = bool(_ITEM_NO_RE.match(raw)), bool(_BULLET_RE.match(raw))
        if _SALES_RE.search(line) and not (section and bullet):
            section = "net" if "сетк" in line else "own"
            header_count[section] = _count(line)
            item = _item(line, products)
            if item and item["product"] != UNKNOWN_PRODUCT:      # «Продажа КЛУ - 3 человека»: всё в одной строке
                sales[section].append(item)
                header_count[section] = None
            continue
        if section and not numbered:             # строки под заголовком продаж: «- Книга ЛУ: 7 шт…»
            item = _item(line, products, default_one=True)
            if item and (bullet or item["product"] != UNKNOWN_PRODUCT):
                sales[section].append(item)
            continue
        section = None
        if _REPEAT_RE.search(line):
            repeat = _count(line) if repeat is None else repeat
        elif _FIRST_RE.search(line):
            first = _count(line) if first is None else first
    for key in ("own", "net"):                   # «План личных продаж: 3 шт» без расшифровки по продуктам
        if not sales[key] and header_count[key]:
            sales[key] = [{"product": UNKNOWN_PRODUCT, "count": header_count[key], "price": 0.0, "total": 0.0}]
    if not (first or repeat or sales["own"] or sales["net"]):
        return None
    start, end = plan_week(text, sent)
    return {
        "week_start": start.isoformat(), "week_end": end.isoformat(),
        "first_touches": first or 0, "repeat_touches": repeat or 0,
        "personal_sales": sales["own"], "personal_total": sum(x["total"] for x in sales["own"]),
        "network_sales": sales["net"], "network_total": sum(x["total"] for x in sales["net"]),
        "source": CHAT,
    }


def find_partner(directory, username: str = "", full_name: str = ""):
    """Автор сообщения в справочнике партнёров: по нику, иначе по имени. None, если его там нет."""
    p = directory.by_username(username) if username else None
    if p is None and full_name:
        name, known = directory.resolve(full_name)
        p = next((x for x in directory.partners if x.name == name), None) if known else None
    return p


def save_chat_plan(store, plan: dict) -> bool:
    """Сохраняет план из чата. План, сданный через /plan, главнее: его не трогаем (False)."""
    old = store.get_weekly_plan(plan["week_start"], plan["partner"])
    if old and old.get("source", "bot") != CHAT:
        return False
    store.save_weekly_plan(plan)
    return True


def describe_plan(plan: dict) -> str:
    """Что бот понял из текста: три строки для ответа автору или руководителю (HTML)."""
    def sales(items: list[dict], total: float) -> str:
        n = sum(int(x.get("count") or 0) for x in items)
        if not n:
            return "0"
        names = ", ".join(f"{title_of(x['product'], x.get('price'))} {int(x['count'])}" for x in items)
        money = f" на {round(total):,} ₽".replace(",", " ") if total else ""
        return f"<b>{n} шт</b> ({names}){money}"
    out = [f"{FIRST}: <b>{int(plan['first_touches'])}</b>",
           f"{REPEAT}: <b>{int(plan['repeat_touches'])}</b>",
           f"личные продажи: {sales(plan['personal_sales'], plan['personal_total'])}"]
    if plan.get("network_sales"):
        out.append(f"продажи в сетке: {sales(plan['network_sales'], plan['network_total'])}")
    return "\n".join(out)
