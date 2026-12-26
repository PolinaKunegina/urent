"""Закрытая таблица «Деньги»: сделки, касса, лиды, посещения и дашборд для Кира.

Листы с данными пишет бот (каждый прогон целиком), дашборд — формулы поверх них: Кир меняет даты
и партнёра, цифры пересчитываются сразу. Доступ к таблице — только у руководителей и бота.

Откуда что:
  • «Сделки» — покупки из воронки партнёров (статус / «Продукт»), цена — из «Продуктов»,
    сумма — из кассы, если оплата нашлась; иначе по справочнику (помечено).
  • «Касса» — фактические поступления: оргвзносы из «Трекера комьюнити» (номер покупки и сумма
    из админки), позже — все оплаты админки напрямую.
  • «Лиды» — клиенты партнёров по дате первого касания и «Откуда пришёл».
  • «Посещения» — партнёры на встречах по трекеру; команда может поправить галочку.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from .modes import REPORTING

MONEY_TABS = ["Дашборд", "Сделки", "Касса", "Лиды", "Посещения", "Посещаемость", "По месяцам",
              "Партнёры", "Сеть", "Продукты", "_расчёт"]
DEALS_HEAD = ["Дата", "Партнёр", "Режим", "Клиент", "Продукт", "Ступень", "Цена по справочнику, ₽",
              "Пришло, ₽", "Откуда сумма", "Сверка", "Дальше купил", "№ покупки", "Вкладка партнёра", "Тип"]
CASH_HEAD = ["Дата оплаты", "Плательщик", "Почта", "Товар", "Сумма, ₽", "Деньгами, ₽", "Баллами, ₽",
             "Статус", "№ покупки", "Партнёр", "Источник", "Сверка", "Продукт", "Тип"]
MATCHED = "✓ есть у партнёра"     # оплата нашлась в воронке: в итогах считается один раз, через сделку
# Перевод или перезачёт: человеку открыли продукт или зачли баллы, новых денег не пришло.
# Такая строка не идёт ни в число продаж, ни в сумму, но видна на отдельном листе.
TRANSFER, SALE = "перевод/перезачёт", "продажа"
WHY_NO_PAYMENT = "в воронке продажа, оплаты в кассе нет"
WHY_POINTS, WHY_POINTS_PART = "оплата баллами", "часть оплаты баллами"
WHY_FREE, WHY_REFUND = "0 ₽: бесплатный продукт", "возврат"
WAITING = "ждёт возврата"        # запись отменена, деньги ещё не вернули: статус «ждёт возврата 5 000 ₽»
TRANSFERS_TAB = "Переводы и перезачёты"
TRANSFERS_HEAD = ["Дата", "Партнёр", "Кто", "Продукт", "Сумма, ₽", "Почему не продажа", "№ покупки", "Откуда строка"]
TRANSFERS_TOP = 4                 # строка заголовка на листе: выше пояснение и итог за период дашборда
LEADS_HEAD = ["Дата первого касания", "Партнёр", "Режим", "Клиент", "Откуда пришёл", "С мероприятия",
              "Статус сейчас"]
VISITS_HEAD = ["Дата", "Встреча", "Тип", "Партнёр", "Был", "Формат", "Откуда отметка"]
PARTNERS_HEAD = ["Партнёр", "Режим", "Ключевой", "Линия от Кира", "Вкладка", "Telegram", "Где ведётся", "Наставник"]
NETWORK_TAB = "Сеть"
NETWORK_LINES = 6
NETWORK_HEAD = ["Линия 1", "Линия 2", "Линия 3", "Линия 4", "Линия 5", "Линия 6",
                "Партнёр", "Линия", "Режим", "Продаж за период, шт", "Личный оборот, ₽", "Оборот с веткой, ₽"]
PRODUCTS_HEAD = ["Продукт", "Цена сейчас, ₽", "Базовая цена, ₽", "Подставлять сам при статусе",
                 "Показывать партнёрам", "Ступень", "Комментарий"]
MONTH_HEAD = ["Партнёр", "Режим", "Ключевой", "Месяц", "Продаж, шт", "Сумма, ₽", "Лидов",
              "Лидов с мероприятий", "Посещений встреч"]
STAGES = ["вход", "пакет", "оргвзнос", "подписка"]

# Продукт по статусу, пока у партнёров нет колонки «Продукт» (и для старых строк)
STATUS_PRODUCT = [(r"(?<!\d)95(?!\d)", "Пакет ментора"), (r"(?<!\d)(?:240|280)(?!\d)", "Пакет Старшего Ментора"),
                  (r"(?<!\d)650(?!\d)", "Пакет Ведущего Ментора"), (r"книг", "Книга ЛУ"),
                  (r"маленький продукт|купил продукт", "")]


@dataclass
class Deal:
    day: date
    partner: str
    client: str
    product: str
    price: float | None = None
    paid: float | None = None
    paid_from: str = ""
    check: str = ""
    later: str = ""
    purchase_no: str = ""
    stage: str = ""
    contact: str = ""          # «Контакт» из воронки: почта в нём точнее всего связывает клиента с оплатой
    email: str = ""            # почта плательщика, если оплата нашлась
    kind: str = ""             # TRANSFER, то есть перевод/перезачёт: не продажа и не деньги
    why: str = ""              # почему перевод
    paired: bool = False       # оплата в кассе нашлась


@dataclass
class Cash:
    day: date
    payer: str
    email: str = ""
    item: str = ""
    amount: float | None = None
    cash: float | None = None
    points: float | None = None
    status: str = "оплачена"
    number: str = ""
    partner: str = ""
    source: str = ""
    check: str = ""
    product: str = ""          # товар без подробностей: «Оргвзнос», «Пакет ментора» — для свода по продуктам
    kind: str = ""             # TRANSFER, то есть перевод/перезачёт: не продажа и не деньги
    why: str = ""              # почему перевод

    @property
    def waiting(self) -> bool:
        """Клиент отменил запись, деньги ещё не вернули."""
        return self.status.startswith(WAITING)

    @property
    def money(self) -> float:
        """Сколько пришло деньгами: сумма без части, оплаченной баллами."""
        return max((self.amount or 0) - (self.points or 0), 0)


@dataclass
class Visit:
    day: date
    title: str
    kind: str
    partner: str
    came: bool = True
    fmt: str = ""
    source: str = "трекер"


@dataclass
class Products:
    rows: list = field(default_factory=list)   # [Product] из bot.products

    def by_name(self, name: str):
        n = (name or "").strip().lower()
        return next((p for p in self.rows if p.name.strip().lower() == n), None)

    def canonical(self, name: str) -> str:
        """Как продукт записали руками или как он называется в админке → название из справочника.
        Сверяем с названием и синонимами (колонка H листа «Продукты»); совпадение целиком или по началу:
        «Создание книги… с Киром» тоже книга. Незнакомое название возвращаем как есть."""
        key = lambda x: re.sub(r"\s+", " ", str(x or "").strip().lower().replace("ё", "е"))
        n = key(name)
        if not n:
            return name
        rules = sorted(((key(a), p.name) for p in self.rows for a in [p.name, *(p.aliases or [])] if key(a)),
                       key=lambda r: -len(r[0]))
        return next((full for a, full in rules if n == a or n.startswith(a)), name)


def _num(x) -> float | None:
    s = re.sub(r"[^\d,.\-]", "", str(x or "")).replace(",", ".")
    try:
        return float(s) if s else None
    except ValueError:
        return None


def _day(raw: str, today: date) -> date | None:
    """«26.11», «26.11 16:36», «5.11», «26.11.2026» → дата (год — ближайший прошлый)."""
    m = re.match(r"\s*(\d{1,2})\.(\d{1,2})(?:\.(\d{2,4}))?", str(raw or ""))
    if not m:
        return None
    y = int(m[3]) + (2000 if m[3] and len(m[3]) == 2 else 0) if m[3] else today.year
    try:
        d = date(y, int(m[2]), int(m[1]))
    except ValueError:
        return None
    if not m[3] and d > today + timedelta(days=60):
        d = d.replace(year=d.year - 1)
    return d


def meeting_kind(title: str, day: date, events: list | None = None) -> str:
    """Тип встречи: из справочника мероприятий по дате, иначе по названию и дню недели."""
    for e in events or []:
        if e.day == day and e.kind:
            return e.kind
    t = (title or "").lower()
    if re.search(r"метапрофесс|бизнес", t):
        return "Бизнес-встреча"
    if re.search(r"продукт|встреча партн|личный проект", t):
        return "Продуктовая встреча"
    return {1: "Продуктовая встреча", 3: "Бизнес-встреча"}.get(day.weekday(), "Другое")


def _short_title(title: str) -> str:
    """«Метапрофессия. Как создать…, 26.11, Citrus Hall, зал …» → до первой запятой."""
    return re.split(r",\s*(?:\d|лофт|зал|citrus|casa|земляной|народная)", title or "", flags=re.I)[0].strip()


# ---------- трекер: посещения и касса ----------

def parse_tracker_money(rows: list[list], directory, today: date, events: list | None = None
                        ) -> tuple[list[Visit], list[Cash]]:
    """Лист «Мероприятие оплаты»: A дата, B мероприятие, C участник, D статус, E комментарий,
    F списано через админку, G № покупки, H оплачено (дата время), I баллами, J формат."""
    visits, cash = [], []
    seen = set()
    for r in rows[1:]:
        get = lambda i: str(r[i]).strip() if i < len(r) and r[i] is not None else ""
        day = _day(get(0), today)
        who = get(2)
        if not day or not who:
            continue
        title = _short_title(get(1))
        base = re.sub(r"\s*\(.*\)\s*$", "", who)
        inner = re.search(r"\(([^)]*)\)", who)
        guest = re.search(r"гост", who, re.I)
        partner, known = directory.resolve(base)
        if not known and inner and not guest:
            partner, known = directory.resolve(inner[1])
        fmt = get(9).lower()
        if known and not guest and not fmt.startswith("не был"):
            key = (day, partner)
            if key not in seen:
                seen.add(key)
                visits.append(Visit(day, title, meeting_kind(get(1), day, events), partner, True, fmt or ""))
        amount, number = _num(get(5)), get(6)
        if amount and number:
            paid_at = _day(get(7), today) or day
            cash.append(Cash(paid_at, who, "", f"Оргвзнос · {day:%d.%m} · {title}", amount,
                             (amount or 0) - (_num(get(8)) or 0), _num(get(8)) or 0, "оплачена", number,
                             partner if known and not guest else "", "трекер (админка)", product="Оргвзнос"))
    return visits, cash


# ---------- воронка: сделки и лиды ----------

def _product_for(lead, products: Products) -> str:
    if getattr(lead, "product", ""):
        return lead.product
    st = (lead.status or "").lower()
    for p in products.rows:                                  # «Подставлять сам при статусе»
        if p.status and p.status.strip().lower() == st:
            return p.name
    for rx, name in STATUS_PRODUCT:
        if re.search(rx, st):
            return name or "Маленький продукт (уточнить)"
    return ""


def funnel_deals(tabs: list, modes: dict, products: Products, today: date,
                 purchases: list[tuple] | None = None) -> list[Deal]:
    """Покупки из воронки. Дата — когда бот впервые увидел продукт у клиента (журнал покупок),
    иначе последнее прошедшее касание (примерно)."""
    seen = {(t, c, p): d for _, t, c, p, d in (purchases or [])}
    deals = []
    for t in tabs:
        for c in t.clients:
            if not re.search(r"купил|оплатил", c.status or "", re.I):
                continue
            prod = _product_for(c, products)
            if not prod:
                continue
            raw, prod = prod, products.canonical(prod)     # «книга ЛУ» руками → «Книга ЛУ» из справочника
            d = seen.get((t.name, c.name, raw)) or seen.get((t.name, c.name, prod))
            if d:
                day, how = date.fromisoformat(d), ""
            else:
                past = [x.when for x in c.touches if x.when and x.when <= today]
                day, how = (max(past) if past else today), "дата примерно (по касанию)"
            p = products.by_name(prod)
            deals.append(Deal(day, t.name, c.name, prod, p.price if p else None, None, how,
                              stage=(p.stage if p and getattr(p, "stage", "") else _guess_stage(prod)),
                              contact=getattr(c, "contact", "") or ""))
    return deals


def _guess_stage(product: str) -> str:
    p = (product or "").lower()
    if re.search(r"книг|трек", p) and "пакет" not in p:
        return "вход"                      # «…с личным ментором. Индивидуальный трек «Книга…»»: это вход, пакетом его не считаем
    if re.search(r"пакет|95|240|280|650|ментор", p):
        return "пакет"
    if "оргвзнос" in p:
        return "оргвзнос"
    if "подписк" in p or "продлен" in p:
        return "подписка"
    if re.search(r"книг|трек|маленький продукт", p):
        return "вход"                      # вход в воронку: книга, трек — от них считаем конверсию в пакет
    return ""


def mark_later(deals: list[Deal]) -> None:
    """У покупок «вход» отмечаем, если тот же клиент потом купил пакет: конверсия вход → пакет."""
    by_client: dict[tuple, list[Deal]] = {}
    for d in deals:
        by_client.setdefault((d.partner, d.client.strip().lower()), []).append(d)
    for ds in by_client.values():
        for d in ds:
            if d.stage != "вход":
                continue
            nxt = [x for x in ds if x.stage == "пакет" and x.day >= d.day]
            if nxt:
                x = min(nxt, key=lambda x: x.day)
                d.later = f"{x.product} · {x.day:%d.%m}"


# Уменьшительные → полное имя: партнёр пишет «Дима», в оплате «Дмитрий»
_SHORT_NAMES = {
    "александр": "саша шура", "алексей": "леша", "анастасия": "настя", "анатолий": "толя", "андрей": "",
    "анна": "аня", "антон": "тоша", "борис": "боря", "вадим": "", "валентина": "валя", "валерия": "лера",
    "василий": "вася", "вера": "", "виктор": "витя", "виктория": "вика", "владимир": "вова володя",
    "галина": "галя", "дарья": "даша", "дмитрий": "дима митя", "евгений": "женя", "екатерина": "катя",
    "елена": "лена алена", "иван": "ваня", "игорь": "", "илья": "", "ирина": "ира", "кирилл": "",
    "константин": "костя", "ксения": "ксюша", "людмила": "люда мила", "любовь": "люба", "максим": "макс",
    "марина": "", "мария": "маша", "михаил": "миша", "надежда": "надя", "наталья": "наташа наталия",
    "николай": "коля", "олег": "", "олеся": "леся", "ольга": "оля", "павел": "паша", "петр": "петя",
    "роман": "рома", "светлана": "света", "сергей": "сережа", "софья": "соня софия", "татьяна": "таня",
    "юлия": "юля", "юрий": "юра", "яна": "",
}
_FULL_NAME = {v: full for full, short in _SHORT_NAMES.items() for v in [full, *short.split()]}
_PATRONYMIC = re.compile(r"(?:ович|евич|ьич|овна|евна|ична|инична)$")


def _name_words(name: str) -> set[str]:
    """Слова имени в одном виде: без ников, кавычек, скобок и отчеств; «Наташа» = «Наталья»."""
    s = re.sub(r"\"[^\"]*\"|«[^»]*»|\([^)]*\)|@\S+", " ", str(name or "").lower().replace("ё", "е"))
    words = [w for w in re.findall(r"[a-zа-я]+", s) if len(w) > 1]
    return {_FULL_NAME.get(w, w) for w in words if not _PATRONYMIC.search(w)}


def _same_product(d: Deal, c: Cash) -> bool:
    """Один товар: то же название или обе покупки «вход» — книга и трек продаются под разными именами."""
    name = (c.product or c.item).strip().lower()
    return d.product.strip().lower() == name or (d.stage == "вход" and _guess_stage(name) == "вход")


def _match_level(d: Deal, c: Cash) -> int | None:
    """Насколько уверенно сделка и оплата — одна покупка: 0 — почта, 1 — имя с фамилией,
    2 — имя у того же партнёра, 3 — то же, но фамилии разные (в воронке и в оплате записан по-разному)."""
    if not _same_product(d, c):
        return None
    gap = abs((d.day - c.day).days)
    if c.email and c.email.strip().lower() in re.findall(r"[\w.+-]+@[\w.-]+\w", d.contact.lower()):
        return 0 if gap <= 60 else None
    dn, cn = _name_words(d.client), _name_words(c.payer)
    common = dn & cn
    if len(common) >= 2:
        return 1 if gap <= 60 else None
    if not common or not d.partner or d.partner != c.partner:
        return None
    if not (dn - common and cn - common):
        return 2 if gap <= 21 else None
    return 3 if gap <= 3 and common & set(_SHORT_NAMES) else None


def reconcile(deals: list[Deal], cash: list[Cash]) -> None:
    """Сделка ↔ оплата: одна покупка считается один раз. Сумма и дата — из кассы; несовпадения подписываем."""
    pairs: dict[int, tuple[int, str]] = {}
    used = set()
    for n, d in enumerate(deals):                            # имя целиком и товар совпали дословно
        name = d.client.strip().lower()
        hit = next((i for i, c in enumerate(cash) if i not in used and name and name in c.payer.lower()
                    and d.product.lower().split()[0] in c.item.lower()), None)
        if hit is not None:
            used.add(hit)
            pairs[n] = (hit, "✓")
    found = [(level, abs((d.day - c.day).days), n, i) for n, d in enumerate(deals) if n not in pairs
             for i, c in enumerate(cash) if i not in used and (level := _match_level(d, c)) is not None]
    for level in range(4):                                   # от надёжных к слабым, внутри — ближайшие по дате
        left = [f for f in sorted(found) if f[0] == level and f[2] not in pairs and f[3] not in used]
        for _, _, n, i in left:
            if n in pairs or i in used:
                continue
            if level == 3 and (sum(f[2] == n for f in left) > 1 or sum(f[3] == i for f in left) > 1):
                continue                                     # кандидатов несколько — не гадаем
            used.add(i)
            pairs[n] = (i, "✓" if level < 3 else f"✓ по имени и дате, в оплате: {cash[i].payer}")
    mark_cash_kinds(cash)
    for n, d in enumerate(deals):
        if n in pairs:
            c = cash[pairs[n][0]]
            d.paid, d.paid_from, d.purchase_no, d.check = c.money, "касса", c.number, pairs[n][1]
            d.day, d.email, d.paired = c.day, c.email, True
            d.kind, d.why = c.kind, c.why                    # оплата целиком баллами или на 0 ₽: продажей не считаем
            if "уточнить" in d.product:                      # партнёр не выбрал продукт — берём из оплаты
                d.product = c.product or c.item
            c.check = MATCHED
        else:                                                # партнёр отметил покупку, денег в кассе нет
            d.paid = None
            d.paid_from = d.paid_from or "оплаты в кассе нет"
            d.kind, d.why = TRANSFER, WHY_NO_PAYMENT
            d.check = "⚠ у партнёра продажа, оплаты в кассе нет" if d.stage in ("пакет", "вход") else ""
    for i, c in enumerate(cash):
        if i not in used and not c.check and not c.item.startswith("Оргвзнос") and c.kind != TRANSFER:
            c.check = "⚠ деньги пришли, у партнёра пусто"


def mark_cash_kinds(cash: list[Cash]) -> None:
    """Оплата на 0 ₽ (бесплатный продукт, возврат, ожидание возврата) и оплата целиком баллами: перевод/перезачёт."""
    for c in cash:
        if not (c.amount or 0):
            c.kind = TRANSFER
            c.why = c.status if c.waiting else WHY_REFUND if c.status == "возвращена" else WHY_FREE
        elif (c.points or 0) > 0 and c.money <= 0:
            c.kind, c.why = TRANSFER, WHY_POINTS


def funnel_leads(tabs: list, modes: dict, events: list | None, today: date) -> list[list]:
    keys = {e.key for e in events or []}
    out = []
    for t in tabs:
        for c in t.clients:
            if re.search(r"событие", c.status or "", re.I):
                continue
            dates = [x.when for x in c.touches if x.when and x.when <= today]
            if not dates:
                continue
            src = (c.source or "").strip()
            ev = src if src in keys else ""
            out.append([min(dates), t.name, modes.get(t.name, ""), c.name, src, ev, c.status or ""])
    return sorted(out, key=lambda r: r[0], reverse=True)


# ---------- значения листов ----------

def _d(x: date | None):
    return x if x else ""


def deals_values(deals: list[Deal], modes: dict, links: dict) -> list[list]:
    rows = [DEALS_HEAD]
    for d in sorted(deals, key=lambda d: d.day, reverse=True):
        rows.append([d.day, d.partner, modes.get(d.partner, ""), d.client, d.product, d.stage,
                     d.price if d.price is not None else "", d.paid if d.paid is not None else "",
                     d.paid_from, d.check, d.later, d.purchase_no, links.get(d.partner, ""), d.kind or SALE])
    return rows


def cash_values(cash: list[Cash]) -> list[list]:
    rows = [CASH_HEAD]
    for c in sorted(cash, key=lambda c: c.day, reverse=True):
        rows.append([c.day, c.payer, c.email, c.item, c.amount, c.cash, c.points, c.status, c.number,
                     c.partner, c.source, c.check, c.product or c.item, c.kind or SALE])
    return rows


def visits_values(visits: list[Visit]) -> list[list]:
    rows = [VISITS_HEAD]
    for v in sorted(visits, key=lambda v: (v.day, v.partner), reverse=True):
        rows.append([v.day, v.title, v.kind, v.partner, v.came, v.fmt, v.source])
    return rows


def attendance_grid(visits: list[Visit], partners: list[str], last: int = 10) -> list[list]:
    """Партнёры × последние встречи: ✓ — был. Нули — повод поговорить."""
    meets = sorted({(v.day, v.kind) for v in visits}, reverse=True)[:last]
    meets.reverse()
    came = {(v.day, v.partner) for v in visits if v.came}
    head = ["Партнёр", *[f"{d:%d.%m} · {'бизнес' if 'бизнес' in k.lower() else 'продукт' if 'продукт' in k.lower() else k.lower()}"
                         for d, k in meets], "Всего"]
    rows = [head]
    for p in partners:
        marks = ["✓" if (d, p) in came else "" for d, _ in meets]
        rows.append([p, *marks, sum(1 for m in marks if m)])
    return rows


def month_values(deals: list[Deal], leads: list[list], visits: list[Visit], partners: list[tuple],
                 money: list[list] | None = None) -> list[list]:
    """partners: [(имя, режим, ключевой)]. Строка на партнёра и месяц, где что-то было.
    money — строки money_rows (дата, партнёр, продукт, сумма): деньги из воронки и кассы вместе."""
    rows = [MONTH_HEAD]
    if money is not None:
        deals = [Deal(r[0], r[1], "", r[2], paid=r[3], stage=r[4] if len(r) > 4 else "") for r in money[1:] if r[1]]
    months = sorted({d.day.strftime("%Y-%m") for d in deals} | {l[0].strftime("%Y-%m") for l in leads}
                    | {v.day.strftime("%Y-%m") for v in visits}, reverse=True)
    for m in months:
        for name, mode, key in partners:
            ds = [d for d in deals if d.partner == name and d.day.strftime("%Y-%m") == m
                  and d.product != "Оргвзнос"]
            ds_money = [d for d in deals if d.partner == name and d.day.strftime("%Y-%m") == m]
            ls = [l for l in leads if l[1] == name and l[0].strftime("%Y-%m") == m]
            vs = [v for v in visits if v.partner == name and v.came and v.day.strftime("%Y-%m") == m]
            rows.append([name, mode, key, m, len(ds), sum(d.paid or 0 for d in ds_money), len(ls),
                         sum(1 for l in ls if l[5]), len(vs)])
    return rows


def reporting(partners: list) -> list:
    return [p for p in partners if p.mode in REPORTING]


def money_rows(deals: list[Deal], cash: list[Cash], products=None) -> list[list]:
    """Все деньги одним списком для дашборда: сделки + касса, которой нет в сделках. Оплата, найденная
    и там и там, идёт один раз, через сделку. В сумме только деньги: часть, оплаченная баллами, сюда
    не входит. Переводы и перезачёты (TRANSFER) сюда не попадают, они в transfer_rows().
    Колонки: дата, партнёр, продукт, сумма, ступень, «дальше купил» (для входа: пакет того же
    покупателя позже), покупатель (почта или имя)."""
    def stage(name):
        p = products.by_name(name) if products is not None else None
        return (p.stage if p and p.stage else _guess_stage(name))
    sold = [d for d in deals if d.kind != TRANSFER]          # переводы и перезачёты идут на свой лист
    items = [[d.day, d.partner, d.product, d.paid or 0, d.stage or stage(d.product), "", d.client.strip().lower()]
             for d in sold]
    items += [[c.day, c.partner, c.product or c.item, c.money, stage(c.product or c.item), "",
               (c.email or c.payer).strip().lower()] for c in cash if c.check != MATCHED and c.kind != TRANSFER]
    by_buyer: dict[str, list] = {}
    emails = [d.email.strip().lower() for d in sold] + [""] * (len(items) - len(sold))
    for r, email in zip(items, emails):
        for key in {r[6], email} - {""}:                     # найденная оплата связывает имя из воронки с почтой
            by_buyer.setdefault(key, []).append(r)
    for rs in by_buyer.values():
        for r in rs:
            if r[4] == "вход":
                nxt = [x for x in rs if x[4] == "пакет" and x[0] >= r[0]]
                if nxt:
                    x = min(nxt, key=lambda x: x[0])
                    r[5] = f"{x[2]} · {x[0]:%d.%m}"
    return [["Дата", "Партнёр", "Продукт", "Пришло, ₽", "Ступень", "Дальше купил", "Покупатель"]] + items


def transfer_rows(deals: list[Deal], cash: list[Cash]) -> list[list]:
    """Всё, что не продажа и не деньги, одним списком: продажа из воронки без оплаты, оплата на 0 ₽,
    оплата баллами целиком и та часть обычной оплаты, которую закрыли баллами.
    Колонки TRANSFERS_HEAD; строка кассы идёт один раз, даже если её нашли в воронке."""
    rows = [[d.day, d.partner, d.client, d.product, d.price or 0, d.why, "", "воронка партнёра"]
            for d in deals if d.kind == TRANSFER and not d.paired]
    for c in cash:
        if c.kind == TRANSFER:
            rows.append([c.day, c.partner, c.payer, c.product or c.item, c.points or 0, c.why, c.number, "касса"])
        elif (c.points or 0) > 0:
            rows.append([c.day, c.partner, c.payer, c.product or c.item, c.points, WHY_POINTS_PART, c.number, "касса"])
    return sorted(rows, key=lambda r: r[0], reverse=True)


def transfers_sheet_values(rows: list[list], sep: str) -> list[list]:
    """Лист «Переводы и перезачёты»: пояснение, итог за период дашборда (формулы), заголовок, строки."""
    from .workbook import fx
    a, e = f"$A${TRANSFERS_TOP + 1}:$A", f"$E${TRANSFERS_TOP + 1}:$E"
    period = f'{a},">="&Дашборд!$K$3,{a},"<="&Дашборд!$L$3'
    return [["Здесь то, что не считается продажей и не идёт в сумму: партнёр отметил покупку, а оплаты в кассе нет; "
             "оплата на 0 ₽; оплата баллами; возврат, в том числе когда деньги ещё не вернули. "
             "Когда оплата появится в кассе, строка сама уйдёт в продажи."],
            ["За период дашборда, строк:", fx(f"=COUNTIFS({period})", sep), "на сумму, ₽:",
             fx(f"=SUMIFS({e},{period})", sep), "из них баллами, ₽:",
             fx(f'=SUMIFS({e},{period},$F${TRANSFERS_TOP + 1}:$F,"*баллами*")', sep)],
            [], TRANSFERS_HEAD, *rows]


def parse_transfers(values: list[list], today: date) -> list[list]:
    """Лист «Переводы и перезачёты» обратно в строки [дата, партнёр, кто, продукт, сумма, почему]."""
    out = []
    for r in values[TRANSFERS_TOP:]:
        d = _day(r[0], today) if r else None
        if not d:
            continue
        get = lambda i: str(r[i]).strip() if i < len(r) and r[i] is not None else ""
        out.append([d, get(1), get(2), get(3), _num(get(4)) or 0.0, get(5)])
    return out


# ---------- запись в таблицу «Деньги» (бот, каждые 30 минут) ----------

def _txt(x):
    """Дата → «дд.мм.гггг» (таблица в русской локали поймёт её как дату), число как есть."""
    return x.strftime("%d.%m.%Y") if isinstance(x, date) else ("" if x is None else x)


def calc_values(rep: list, sep: str) -> list[list]:
    """«_расчёт»: A–H — партнёры за выбранный на дашборде период (формулы), J — список партнёров."""
    from .workbook import fx
    P, Q = "Дашборд!$K$3", "Дашборд!$L$3"          # начало и конец периода (считаются из выбора на дашборде)
    rows = [["Партнёр", "Режим", "Ключевой", "Продаж, шт", "Сумма, ₽", "Лидов", "Лидов с мероприятий",
             "Посещений встреч", "", "Все"]]
    for i, p in enumerate(rep, start=2):
        a = f"$A{i}"
        rows.append([p.name, p.mode,
                     fx(f'=IF(IFERROR(VLOOKUP({a},Партнёры!$A:$C,3,0),FALSE),"★","")', sep),
                     # продажи и деньги — по всем оплатам, где партнёр указан (воронка + касса, без оргвзносов в штуках)
                     fx(f'=COUNTIFS($M:$M,{a},$L:$L,">="&{P},$L:$L,"<="&{Q},$N:$N,"<>Оргвзнос")', sep),
                     fx(f'=SUMIFS($O:$O,$M:$M,{a},$L:$L,">="&{P},$L:$L,"<="&{Q})', sep),
                     fx(f'=COUNTIFS(Лиды!$B:$B,{a},Лиды!$A:$A,">="&{P},Лиды!$A:$A,"<="&{Q})', sep),
                     fx(f'=COUNTIFS(Лиды!$B:$B,{a},Лиды!$F:$F,"?*",Лиды!$A:$A,">="&{P},Лиды!$A:$A,"<="&{Q})', sep),
                     fx(f'=COUNTIFS(Посещения!$D:$D,{a},Посещения!$E:$E,TRUE,Посещения!$A:$A,">="&{P},'
                        f'Посещения!$A:$A,"<="&{Q})', sep),
                     "", p.name])
    return rows


def keep_partner_marks(old: list[list], partners: list, modes: dict, links: dict,
                       plan_names: list[str] | None = None, cash: list | None = None) -> list[list]:
    """Лист «Партнёры» в «Деньгах» — все партнёры до одного: с вкладкой, архивные, только из таблицы
    планирования, рефереры из оплат и добавленные руками. «Ключевой» и «Линию от Кира» ведут люди."""
    from .partners import _key
    marks = {str(r[0]).strip(): r for r in old[1:] if r and str(r[0]).strip()}

    def mark(name):
        r = marks.get(name, [])
        key = r[2] if len(r) > 2 else False
        key = key is True or str(key).upper() in ("TRUE", "ИСТИНА", "1", "✓")
        mentor = str(r[7]).strip() if len(r) > 7 and r[7] is not None else ""
        return key, (r[3] if len(r) > 3 else ""), mentor

    rows, seen = [PARTNERS_HEAD], set()

    def add(name, mode, link, tg, where):
        k = _key(name)
        if not name or k in seen:
            return
        seen.add(k)
        key, line, mentor = mark(name)
        rows.append([name, mode, key, line, link, tg, where, mentor])

    for p in partners:
        where = "архив" if p.archived else ("вкладка" if links.get(p.name) else "нет вкладки")
        add(p.name, modes.get(p.name, p.mode), links.get(p.name, "") if not p.archived else "",
            "@" + p.telegram.lstrip("@") if p.telegram else "", where)
    known = {_key(v) for p in partners for v in [p.name, *p.aliases]}
    for n in plan_names or []:
        base = re.sub(r"\s*\(.*\)\s*$", "", n).strip()
        if _key(base) not in known:
            add(base, "", "", "", "только в таблице планирования")
    for c in cash or []:
        if c.partner and _key(c.partner) not in known:
            add(c.partner, "", "", "", "из оплат админки")
    for name, r in marks.items():                              # добавленные руками — не теряем
        if _key(name) not in seen:
            add(name, r[1] if len(r) > 1 else "", r[4] if len(r) > 4 else "", r[5] if len(r) > 5 else "",
                r[6] if len(r) > 6 and r[6] else "добавлен вручную")
    return rows


def _net_norm(s) -> str:
    return re.sub(r"\s+", " ", str(s or "").strip().lower()).replace("ё", "е")


def _parse_line(v) -> int | None:
    m = re.search(r"\d+", str(v or ""))
    return int(m[0]) if m else None


def network_chain_values(partners_rows: list[list], sep: str) -> list[list]:
    """Лист «Сеть»: цепочка Линия 1..6 + формулы продаж, личного оборота и оборота ветки за период Дашборда."""
    from .workbook import col_letter, fx

    if not partners_rows:
        return [NETWORK_HEAD]

    head = [_net_norm(c) for c in partners_rows[0]]
    name_col = next((i for i, h in enumerate(head) if "партнер" in h), 0)
    mode_col = next((i for i, h in enumerate(head) if "режим" in h), 1)
    line_col = next((i for i, h in enumerate(head) if "линия" in h), 3)
    mentor_col = next((i for i, h in enumerate(head) if "наставник" in h), 7)

    def cell(row: list, idx: int) -> str:
        return str(row[idx]).strip() if idx < len(row) and row[idx] is not None else ""

    canon: dict[str, str] = {}
    mentor_of: dict[str, str] = {}
    line_of: dict[str, int | None] = {}
    records: list[tuple[str, str, str, int | None]] = []

    for r in partners_rows[1:]:
        name = cell(r, name_col)
        k = _net_norm(name)
        if not name or k in canon:
            continue
        canon[k] = name
        mode = cell(r, mode_col)
        declared_line = _parse_line(cell(r, line_col))
        mentor_raw = cell(r, mentor_col)
        if mentor_raw and _net_norm(mentor_raw) != k:
            mentor_of[k] = mentor_raw
        line_of[k] = declared_line
        records.append((name, k, mode, declared_line))

    # Вершина сети — тот, у кого «Линия» 0, и наставник любого партнёра 1-й линии (имя в код не зашиваем)
    roots = {k for k, ln in line_of.items() if ln == 0}
    roots |= {_net_norm(m) for k, m in mentor_of.items() if line_of.get(k) == 1}

    built: list[tuple[list[str], str, int | None, str]] = []
    for name, k, mode, declared_line in records:
        if k in roots:
            built.append(([""] * NETWORK_LINES, name, 0, mode))
            continue

        chain = [name]
        seen = {k}
        reached_root = False
        cur_mentor = mentor_of.get(k, "")
        while cur_mentor:
            mk = _net_norm(cur_mentor)
            if mk in roots:
                reached_root = True
                break
            if mk in seen:
                break
            chain.append(canon.get(mk, cur_mentor.strip()))
            seen.add(mk)
            cur_mentor = mentor_of.get(mk, "")

        chain.reverse()

        start_idx = 0
        eff_line: int | None = None
        if reached_root:
            start_idx = 0
            eff_line = len(chain)
        elif declared_line is not None and declared_line >= 1:
            eff_line = declared_line
            start_idx = max(0, eff_line - len(chain))
        else:
            anchor = next(
                ((i, line_of[_net_norm(p)]) for i, p in enumerate(chain)
                 if (line_of.get(_net_norm(p)) or 0) >= 1),
                None,
            )
            if anchor is not None:
                i, anc_line = anchor
                start_idx = max(0, anc_line - 1 - i)
                eff_line = start_idx + len(chain)
            elif len(chain) > 1:
                start_idx = 0
                eff_line = len(chain)

        slots = [""] * NETWORK_LINES
        if eff_line is not None:
            for offset, person in enumerate(chain):
                idx = start_idx + offset
                if 0 <= idx < NETWORK_LINES:
                    slots[idx] = person

        built.append((slots, name, eff_line, mode))

    built.sort(key=lambda item: (
        0 if item[0][0] else (1 if any(item[0]) else 2),
        tuple(_net_norm(s) for s in item[0]),
        _net_norm(item[1]),
    ))

    rows: list[list] = [NETWORK_HEAD]
    for row_idx, (slots, name, eff_line, mode) in enumerate(built, start=2):
        sales_f = fx(
            f"=COUNTIFS('_расчёт'!$M:$M,$G{row_idx},'_расчёт'!$L:$L,\">=\"&Дашборд!$K$3,"
            f"'_расчёт'!$L:$L,\"<=\"&Дашборд!$L$3,'_расчёт'!$N:$N,\"<>Оргвзнос\")",
            sep,
        )
        personal_f = fx(
            f"=SUMIFS('_расчёт'!$O:$O,'_расчёт'!$M:$M,$G{row_idx},'_расчёт'!$L:$L,\">=\"&Дашборд!$K$3,"
            f"'_расчёт'!$L:$L,\"<=\"&Дашборд!$L$3)",
            sep,
        )
        if eff_line is not None and 1 <= eff_line <= NETWORK_LINES and slots[eff_line - 1] == name:
            col = col_letter(eff_line - 1)
            branch_f = fx(f"=SUMIF(${col}$2:${col},$G{row_idx},$K$2:$K)", sep)
        else:
            branch_f = f"=K{row_idx}"
        rows.append([*slots, name, eff_line if eff_line is not None else "", mode, sales_f, personal_f, branch_f])
    return rows


def network_tab_format_requests(gid: int, max_rows: int = 500) -> list[dict]:
    """Первичное оформление листа «Сеть»: шапка, ширины, форматы чисел, фильтр по любой линии."""
    widths = [175] * 7 + [65, 135, 120, 145, 155]
    reqs: list[dict] = [
        {"updateSheetProperties": {"properties": {"sheetId": gid, "gridProperties": {"frozenRowCount": 1}},
                                   "fields": "gridProperties.frozenRowCount"}},
        {"repeatCell": {
            "range": {"sheetId": gid, "startRowIndex": 0, "endRowIndex": 1,
                      "startColumnIndex": 0, "endColumnIndex": len(NETWORK_HEAD)},
            "cell": {"userEnteredFormat": {
                "backgroundColor": {"red": 0.93, "green": 0.95, "blue": 0.97},
                "textFormat": {"bold": True},
                "verticalAlignment": "MIDDLE",
                "wrapStrategy": "WRAP",
            }},
            "fields": "userEnteredFormat(backgroundColor,textFormat,verticalAlignment,wrapStrategy)",
        }},
        {"updateCells": {
            "range": {"sheetId": gid, "startRowIndex": 0, "endRowIndex": 1,
                      "startColumnIndex": 9, "endColumnIndex": 10},
            "rows": [{"values": [{"note": "Считается автоматически за период, выбранный на листе «Дашборд» (ячейки K3:L3)."}]}],
            "fields": "note",
        }},
    ]
    for idx, px in enumerate(widths):
        reqs.append({"updateDimensionProperties": {
            "range": {"sheetId": gid, "dimension": "COLUMNS", "startIndex": idx, "endIndex": idx + 1},
            "properties": {"pixelSize": px},
            "fields": "pixelSize",
        }})
    for col in (7, 9):
        reqs.append({"repeatCell": {
            "range": {"sheetId": gid, "startRowIndex": 1, "endRowIndex": max_rows,
                      "startColumnIndex": col, "endColumnIndex": col + 1},
            "cell": {"userEnteredFormat": {
                "numberFormat": {"type": "NUMBER", "pattern": "0"},
                "horizontalAlignment": "CENTER",
            }},
            "fields": "userEnteredFormat(numberFormat,horizontalAlignment)",
        }})
    reqs.append({"repeatCell": {
        "range": {"sheetId": gid, "startRowIndex": 1, "endRowIndex": max_rows,
                  "startColumnIndex": 10, "endColumnIndex": 12},
        "cell": {"userEnteredFormat": {"numberFormat": {"type": "NUMBER", "pattern": "#,##0\" ₽\""}}},
        "fields": "userEnteredFormat.numberFormat",
    }})
    reqs.append({"setBasicFilter": {"filter": {
        "range": {"sheetId": gid, "startRowIndex": 0, "endRowIndex": max_rows,
                  "startColumnIndex": 0, "endColumnIndex": len(NETWORK_HEAD)},
    }}})
    return reqs


def keep_manual_visits(old: list[list], visits: list[Visit], today: date) -> list[Visit]:
    """Галочку «Был» команда может снять, а строку — добавить вручную: такие правки не затираем."""
    out = list(visits)
    by_key = {(v.day, v.partner): v for v in visits}
    for r in old[1:]:
        if len(r) < 5 or not r[0] or not r[3]:
            continue
        day = _day(str(r[0]), today)
        if not day:
            continue
        came = r[4] is True or str(r[4]).upper() in ("TRUE", "ИСТИНА")
        src = str(r[6]).strip() if len(r) > 6 else ""
        v = by_key.get((day, str(r[3]).strip()))
        if v is not None:
            v.came = came                                      # трекер говорит «был», команда сняла галочку
        elif src and src != "трекер":
            out.append(Visit(day, str(r[1]), str(r[2]), str(r[3]).strip(), came,
                             str(r[5]) if len(r) > 5 else "", src))
    return out


MANUAL_CASH_TAB = "Касса вручную"
MANUAL_CASH_HEAD = ["Дата оплаты", "Покупатель", "Почта", "Продукт", "Сумма, ₽", "Из них баллами, ₽",
                    "№ покупки", "Партнёр", "Комментарий"]


def parse_manual_cash(rows: list[list], directory, today: date) -> list[Cash]:
    """Лист «Касса вручную»: наличные, переводы, пересланные уведомления о продажах."""
    out = []
    for r in rows[1:]:
        get = lambda i: str(r[i]).strip() if i < len(r) and r[i] is not None else ""
        day, amount = _day(get(0), today), _num(get(4))
        if not day or not amount:
            continue
        points = _num(get(5)) or 0
        partner = directory.resolve(get(7))[0] if get(7) and directory is not None else get(7)
        out.append(Cash(day, get(1) or get(2), get(2).lower(), get(3), amount, amount - points, points, "оплачена",
                        get(6).lstrip("№").strip(), partner if partner != "Без партнёра — уточнить" else "",
                        "вручную", product=get(3)))
    return out


def merge_cash(*sources: list[Cash]) -> list[Cash]:
    """Одна оплата — одна строка: по номеру покупки побеждает первый источник (админка, потом вручную, трекер)."""
    out, numbers = [], set()
    for src in sources:
        for c in src:
            if c.number and c.number in numbers:
                continue
            if c.number:
                numbers.add(c.number)
            out.append(c)
    return out


SALE_FIELDS = {"продукт": "product", "сумма": "amount", "покупатель": "payer", "почта": "email",
               "партнёр": "partner", "партнер": "partner", "покупка": "purchase"}


def _clean_field(v: str) -> str:
    return re.sub(r"\s+", " ", v.replace("**", "").replace("\\", "")).strip(" *")


def parse_sale_messages(text: str) -> list[dict]:
    """Все уведомления «Новая продажа» в тексте: пересланное сообщение или выгрузка чата Telegram.
    Поля «Продукт: … / Сумма: … / Покупатель: … / Почта: … / Партнёр: … / Покупка: №N от дд.мм.гггг»."""
    out, seen = [], set()
    parts = re.split(r"новая продажа", text or "", flags=re.I)
    for block in parts[1:]:
        f = {}
        for line in block.splitlines()[1:]:
            line = line.replace("\\", "")
            if re.match(r"\s*\[\d{1,2}:\d{2}\]|\s*\[edited|\s*===|\s*###|\s*—\s*\d", line):
                break                                     # следующее сообщение чата
            m = re.match(r"\s*([А-Яа-яЁё]+)\s*:\s*(.+)", line)
            if m and m[1].lower() in SALE_FIELDS and SALE_FIELDS[m[1].lower()] not in f:
                f[SALE_FIELDS[m[1].lower()]] = _clean_field(m[2])
        m = re.search(r"№\s*(\d+)(?:\s+от\s+(\d{1,2}\.\d{1,2}\.\d{2,4}))?", f.get("purchase", ""))
        if not m or not f.get("amount") or m[1] in seen:
            continue
        seen.add(m[1])
        partner = re.sub(r"@\S+\s*", "", f.get("partner", "")).strip()
        email = f.get("email", "")
        out.append({"date": m[2] or "", "payer": f.get("payer", ""),
                    "email": "" if email in ("—", "-") else email, "product": f.get("product", ""),
                    "amount": _num(f["amount"]), "number": m[1], "partner": "" if partner in ("—", "-") else partner})
    return out


def parse_sale_message(text: str) -> dict | None:
    """Одно пересланное уведомление → строка для «Кассы вручную»."""
    if "новая продажа" not in (text or "").lower():
        return None
    sales = parse_sale_messages(text)
    return sales[0] if sales else None


def sales_to_cash(sales: list[dict], directory, today: date) -> list[Cash]:
    out = []
    for x in sales:
        day = _day(x["date"], today)
        if not day or not x["amount"]:
            continue
        partner = directory.resolve(x["partner"])[0] if x["partner"] and directory is not None else x["partner"]
        out.append(Cash(day, x["payer"] or x["email"], x["email"].lower(), x["product"], x["amount"], x["amount"], 0,
                        "оплачена", x["number"], "" if partner.startswith("Без партнёра") else partner,
                        "уведомления о продажах", product=x["product"]))
    return out


def sale_row(sale: dict) -> list:
    return [sale["date"], sale["payer"], sale["email"], sale["product"], sale["amount"], "", sale["number"],
            sale["partner"], "из уведомления «Новая продажа»"]


def normalize_products(cash: list[Cash], products) -> None:
    """Названия из админки и уведомлений → продукты справочника: «Пакет партнёра» → «Пакет ментора».
    Совпадение по началу названия: «Создание книги… с Киром» тоже книга."""
    for c in cash:
        if (c.product or "").strip():
            c.product = products.canonical(c.product)
