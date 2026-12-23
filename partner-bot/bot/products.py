"""Покупки в воронке партнёра: колонки «Продукт» и «Покупки (пишет бот)», справочник продуктов,
выпадающий список «Откуда пришёл» (мероприятия + частые источники).

Справочник продуктов живёт в закрытой таблице «Деньги» (лист «Продукты»): одна строка на продукт,
текущая цена, базовая цена, при каком статусе подставлять продукт сам. Партнёрам в список уходят
только названия — без цен.

Статус меняется, а покупки копятся: бот помнит каждую пару «клиент — продукт» с датой, когда увидел
её впервые, и пишет их подряд в колонку «Покупки»: «Книга · 03.12 → Пакет ментора · 15.12».
"""
from __future__ import annotations

import copy
import logging
import re
from collections import Counter
from dataclasses import dataclass
from datetime import date, timedelta

from .events import LISTS_TAB, _list_rule, _rng, _width
from .setup_sheet import API, GUIDE_TAB, TOC, Sheet, _text_row, month_repair_requests, service_email
from .workbook import (CLIENT_ROWS, FIRST_ROW, HEADER_ROW, NEXT_BG, PLAN_HEADERS, col_letter, fx,
                       partner_links)

log = logging.getLogger(__name__)

PRODUCT_COLS = ["Продукт", "Покупки (пишет бот)"]
PRODUCTS_TAB = "Продукты"
PRODUCTS_HEAD = ["Продукт", "Цена сейчас, ₽", "Базовая цена, ₽", "Подставлять сам при статусе",
                 "Показывать партнёрам", "Ступень", "Комментарий", "Как называется в админке (через ;)"]
PURCHASE_RE = r"купил|оплатил"               # статусы, при которых нужен продукт
LIST_PRODUCTS, LIST_SOURCES = "G", "H"       # колонки на скрытом листе «_списки»
SOURCE_DAYS = 30                             # мероприятия за последние 30 дней — в «Откуда пришёл»


@dataclass
class Product:
    name: str
    price: float | None = None
    base: float | None = None
    status: str = ""          # «Оплатил 95» — при таком статусе продукт подставляется сам
    visible: bool = True
    stage: str = ""           # ступень: вход / пакет / оргвзнос / подписка (для конверсии)
    aliases: list = None      # как продукт называется в админке и уведомлениях («Пакет партнёра»)


def _money(x) -> float | None:
    s = re.sub(r"[^\d,.\-]", "", str(x or "")).replace(",", ".")
    try:
        return float(s) if s else None
    except ValueError:
        return None


def parse_products(values: list[list]) -> list[Product]:
    """Лист «Продукты»: первая строка с «Продукт» — заголовок."""
    head_i = next((i for i, r in enumerate(values[:5]) if r and str(r[0]).strip().lower() == "продукт"), None)
    if head_i is None:
        return []
    out = []
    for r in values[head_i + 1:]:
        get = lambda i: str(r[i]).strip() if i < len(r) and r[i] is not None else ""
        if not get(0):
            continue
        vis = get(4).lower()
        out.append(Product(get(0), _money(get(1)), _money(get(2)), get(3),
                           visible=vis not in ("false", "нет", "0", "ложь"), stage=get(5).lower(),
                           aliases=[a.strip() for a in get(7).split(";") if a.strip()]))
    return out


# ---------- колонки на вкладке партнёра ----------

def needs_product_cols(tab) -> bool:
    return tab.product_col is None and tab.status_col is not None and tab.plan_col is not None


def product_cols_upgrade_requests(tab, gid: int, today: date, sep: str, protected: list[dict],
                                  toc_gid=None, guide_gid=None, email: str = "") -> list[dict]:
    """Одним batchUpdate: «Продукт» и «Покупки» сразу после «Текущего статуса»; «Мой месяц»
    собирается заново (вставка проходит через его строки 1–3); «Откуда пришёл» получает список."""
    at = tab.status_col + 1
    rows = (FIRST_ROW - 1, HEADER_ROW + CLIENT_ROWS)
    st, pr = col_letter(tab.status_col), col_letter(at)
    reqs = [{"insertDimension": {"range": {"sheetId": gid, "dimension": "COLUMNS",
                                           "startIndex": at, "endIndex": at + 2}, "inheritFromBefore": True}},
            _text_row(gid, HEADER_ROW - 1, at, PRODUCT_COLS),
            {"setDataValidation": {"range": _rng(gid, *rows, at + 1, at + 2)}},       # колонку пишет бот
            _list_rule(gid, *rows, at, f"='{LISTS_TAB}'!{LIST_PRODUCTS}2:{LIST_PRODUCTS}100", strict=False,
                       msg="Что купил клиент — из списка. Цену бот возьмёт из справочника."),
            {"repeatCell": {"range": _rng(gid, *rows, at + 1, at + 2),
                            "cell": {"userEnteredFormat": {"wrapStrategy": "WRAP", "textFormat": {
                                "italic": True, "foregroundColor": {"red": 0.35, "green": 0.35, "blue": 0.35}}}},
                            "fields": "userEnteredFormat.wrapStrategy,userEnteredFormat.textFormat"}},
            {"addConditionalFormatRule": {"index": 0, "rule": {
                "ranges": [_rng(gid, *rows, at, at + 1)],
                "booleanRule": {"condition": {"type": "CUSTOM_FORMULA", "values": [{"userEnteredValue": fx(
                    f'=AND(REGEXMATCH(LOWER(${st}{FIRST_ROW}),"{PURCHASE_RE}"),${pr}{FIRST_ROW}="")', sep)}]},
                    "format": {"backgroundColor": NEXT_BG}}}}}]
    if email:
        reqs.append({"addProtectedRange": {"protectedRange": {
            "range": _rng(gid, *rows, at + 1, at + 2), "description": "bot:покупки", "warningOnly": False,
            "editors": {"users": [email]}}}})
    if tab.source_col is not None:
        reqs.append(_list_rule(gid, *rows, tab.source_col, f"='{LISTS_TAB}'!{LIST_SOURCES}2:{LIST_SOURCES}200",
                               strict=False, msg="Мероприятие из списка или свой вариант"))
    plan = tab.plan_col + 2
    if tab.month_col is not None:
        shifted = copy.copy(tab)
        if tab.month_col < at <= max(tab.month_end, tab.month_col + 1):
            shifted.month_end = tab.month_end + 2
        reqs += [r for r in month_repair_requests(shifted, gid, today, sep, protected, plan + len(PLAN_HEADERS))
                 if "updateDimensionProperties" not in r]
    reqs += partner_links(gid, plan, toc_gid, guide_gid)
    reqs += [_width(gid, at, 170), _width(gid, at + 1, 220)]
    return reqs


def upgrade_product_cols(sh: Sheet, tab, gid: int, today: date) -> bool:
    if not needs_product_cols(tab):
        return False
    r = sh.s.get(f"{API}/{sh.id}", params={"fields": "sheets(properties.sheetId,protectedRanges)"}, timeout=30)
    r.raise_for_status()
    protected = next((x.get("protectedRanges", []) for x in r.json().get("sheets", [])
                      if x["properties"]["sheetId"] == gid), [])
    tabs = sh.tabs()
    sh.batch(product_cols_upgrade_requests(tab, gid, today, sh.sep(), protected, tabs.get(TOC),
                                           tabs.get(GUIDE_TAB), service_email()))
    log.info("Вкладка «%s»: добавлены колонки «Продукт» и «Покупки»", tab.name)
    return True


# ---------- продукт сам, журнал покупок ----------

def autofill_updates(tab, products: list[Product]) -> list[dict]:
    """Пустой «Продукт» при статусе, у которого в справочнике есть свой продукт (Оплатил 95 → пакет)."""
    if tab.product_col is None:
        return []
    rules = [(p.status.strip().lower(), p.name) for p in products if p.status.strip()]
    out = []
    for c in tab.clients:
        st = (c.status or "").strip().lower()
        if c.product or not st:
            continue
        name = next((n for s, n in rules if s == st), None)
        if name:
            c.product = name
            out.append({"range": f"'{tab.name}'!{col_letter(tab.product_col)}{c.row}", "values": [[name]]})
    return out


def update_purchases(seen: list[tuple], book: str, tabs: list, today: date) -> list[tuple]:
    """seen: [(book, tab, client, product, day)]. Новые пары «клиент — продукт» с сегодняшней датой."""
    have = {(b, t, c, p) for b, t, c, p, _ in seen}
    new = []
    for t in tabs:
        for c in t.clients:
            prod = (c.product or "").strip()
            if prod and re.search(PURCHASE_RE, c.status or "", re.I) and (book, t.name, c.name, prod) not in have:
                new.append((book, t.name, c.name, prod, today.isoformat()))
    return new


def purchases_text(items: list[tuple[str, str]]) -> str:
    """[(продукт, 'YYYY-MM-DD')] → «Книга · 03.12 → Пакет ментора · 15.12»."""
    parts = []
    for prod, day in sorted(items, key=lambda x: x[1]):
        d = date.fromisoformat(day)
        parts.append(f"{prod} · {d:%d.%m}")
    return " → ".join(parts)


def purchases_updates(tab, seen: list[tuple], book: str) -> list[dict]:
    if tab.purchases_col is None:
        return []
    by_client: dict[str, list] = {}
    for b, t, c, p, d in seen:
        if b == book and t == tab.name:
            by_client.setdefault(c, []).append((p, d))
    out = []
    for c in tab.clients:
        text = purchases_text(by_client.get(c.name, []))
        if text != (c.purchases or ""):
            out.append({"range": f"'{tab.name}'!{col_letter(tab.purchases_col)}{c.row}", "values": [[text]]})
    return out


# ---------- «Откуда пришёл» ----------

def source_options(events: list, tabs: list, today: date, top: int = 15) -> list[str]:
    """Мероприятия за последние 30 дней (свежие сверху, до завтрашних) + частые источники партнёров."""
    recent = sorted((e for e in events if today - timedelta(days=SOURCE_DAYS) <= e.day <= today + timedelta(days=1)),
                    key=lambda e: e.day, reverse=True)
    keys = [e.key for e in recent]
    counts, spelled = Counter(), {}
    for t in tabs:                                   # «Личка в ТГ» и «личка в тг» — один вариант
        for c in t.clients:
            s = re.sub(r"\s+", " ", (c.source or "").strip())
            if s:
                counts[s.lower()] += 1
                spelled.setdefault(s.lower(), Counter())[s] += 1
    taken = {k.lower() for k in keys}
    common = [spelled[k].most_common(1)[0][0] for k, n in counts.most_common()
              if n >= 2 and k not in taken and not re.match(r"^\d\d\.\d\d · ", k)]
    return keys + common[:top]


# ---------- прогон (каждые 5 минут, вместе с мероприятиями) ----------

LIST_ROWS = 300
LIST_COLS = 8          # «_списки» создавались с шестью колонками (A–F), продуктам и источникам нужны G и H


def list_columns_request(gid: int, have: int) -> list[dict]:
    if have >= LIST_COLS:
        return []
    return [{"appendDimension": {"sheetId": gid, "dimension": "COLUMNS", "length": LIST_COLS - have}}]


def mirror_lists(main: Sheet, sand: Sheet) -> bool:
    """«_списки» в песочнице: копия значений из основной таблицы. Список в ячейке может ссылаться только
    на лист своей таблицы, без него Google отклоняет колонки мероприятий и покупок (ошибка 400).
    Переносим только то, из чего выбирают на вкладке: мероприятия, продукты, источники."""
    ensure_list_columns(main)
    rows = main.get_values(f"'{LISTS_TAB}'!A1:H{LIST_ROWS}")
    if LISTS_TAB not in sand.tabs():
        gid = sand.add_tab(LISTS_TAB, rows=LIST_ROWS, cols=LIST_COLS)
        sand.batch([{"updateSheetProperties": {"properties": {"sheetId": gid, "hidden": True}, "fields": "hidden"}}])
    want = _mirror_rows(rows)
    if _mirror_rows(sand.get_values(f"'{LISTS_TAB}'!A1:H{LIST_ROWS}")) == want:
        return False
    sand.put(f"'{LISTS_TAB}'!A1", want, raw=True)       # пустые строки затирают то, что из списка ушло
    return True


def _mirror_rows(rows: list[list]) -> list[list]:
    cell = lambda r, i: str(rows[r][i]) if r < len(rows) and i < len(rows[r]) and rows[r][i] is not None else ""
    return [[cell(r, i) if i in (0, 6, 7) else "" for i in range(LIST_COLS)] for r in range(LIST_ROWS)]


def list_rules_requests(gid: int, header: list) -> list[dict]:
    """Списки на вкладке заново, по её заголовкам: после переноса в другую таблицу ссылка на «_списки» теряется."""
    rows = (FIRST_ROW - 1, HEADER_ROW + CLIENT_ROWS)
    names = [str(h or "").strip() for h in header]
    rules = [("Мероприятие", f"='{LISTS_TAB}'!A2:A300", "Мероприятие из списка: текущая неделя и будущие"),
             (PRODUCT_COLS[0], f"='{LISTS_TAB}'!{LIST_PRODUCTS}2:{LIST_PRODUCTS}100",
              "Что купил клиент — из списка. Цену бот возьмёт из справочника.")]
    out = [_list_rule(gid, *rows, names.index(n), src, strict=False, msg=msg) for n, src, msg in rules if n in names]
    src_col = next((i for i, n in enumerate(names) if n.startswith("Откуда приш")), None)
    if src_col is not None and PRODUCT_COLS[0] in names:
        out.append(_list_rule(gid, *rows, src_col, f"='{LISTS_TAB}'!{LIST_SOURCES}2:{LIST_SOURCES}200",
                              strict=False, msg="Мероприятие из списка или свой вариант"))
    return out


def ensure_list_columns(sh: Sheet) -> None:
    r = sh.s.get(f"{API}/{sh.id}", params={"fields": "sheets.properties(sheetId,title,gridProperties.columnCount)"},
                 timeout=30)
    r.raise_for_status()
    p = next((x["properties"] for x in r.json().get("sheets", []) if x["properties"]["title"] == LISTS_TAB), None)
    if p:
        sh.batch(list_columns_request(p["sheetId"], p.get("gridProperties", {}).get("columnCount", 0)))

def run(session, store, books, today: date, events: list, money_id: str = "", skip=frozenset()) -> list[str]:
    """Колонки покупок на вкладках, списки продуктов и источников, продукт сам, журнал покупок.
    skip: (таблица, вкладка), где в этом прогоне уже вставлены колонки: их номера устарели, ждём следующего."""
    warnings = []
    main = next((b for b in books if not b.sandbox), None)
    if main is None:
        return warnings
    products = []
    if money_id:
        try:
            products = parse_products(Sheet(session, money_id).get_values(f"'{PRODUCTS_TAB}'!A1:H200"))
        except Exception as exc:
            warnings.append(f"Справочник продуктов не прочитан ({exc.__class__.__name__}): дайте боту доступ к таблице «Деньги»")
    sh = Sheet(session, main.sheet_id)
    names = [p.name for p in products if p.visible] or [""]
    sources = source_options(events, [t for b in books for t in b.tabs], today) or [""]
    ensure_list_columns(sh)
    sh.clear(f"'{LISTS_TAB}'!{LIST_PRODUCTS}1:{LIST_SOURCES}300")
    sh.put(f"'{LISTS_TAB}'!{LIST_PRODUCTS}1", [["Продукты (сами)", "Откуда пришёл (сами)"]]
           + [[names[i] if i < len(names) else "", sources[i] if i < len(sources) else ""]
              for i in range(max(len(names), len(sources)))], raw=True)
    seen = store.purchases()
    archived = {p.name for b in books for p in b.directory.partners if p.archived}
    for b in books:
        bsh = sh if b is main else Sheet(session, b.sheet_id)
        data = []
        for t in b.tabs:
            if t.name not in b.gids or t.name in archived:      # архивные вкладки не трогаем
                continue
            if (b.sheet_id, t.name) in skip:
                continue
            try:
                if upgrade_product_cols(bsh, t, b.gids[t.name], today):
                    continue                  # номера колонок сдвинулись — остальное в следующий прогон
            except Exception as exc:
                log.exception("Колонки покупок: %s", t.name)
                warnings.append(f"{t.name}: колонки покупок не добавились ({exc.__class__.__name__})")
                continue
            data += autofill_updates(t, products)
        new = update_purchases(seen, b.sheet_id, b.tabs, today)
        if new:
            store.add_purchases(new)
            seen = seen + new
            log.info("Новые покупки: %s", new)
        for t in b.tabs:
            data += purchases_updates(t, seen, b.sheet_id)
        if data:
            r = bsh.s.post(f"{API}/{bsh.id}/values:batchUpdate", json={"valueInputOption": "RAW", "data": data},
                           timeout=60)
            r.raise_for_status()
    return warnings
