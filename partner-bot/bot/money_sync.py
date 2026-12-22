"""Каждые 30 минут: таблица «Деньги» — касса из админки и трекера, сделки из воронки, сверка,
лиды, посещения, свод по месяцам. Дашборд — формулы, его бот не трогает."""
from __future__ import annotations

import logging
from datetime import date

from .money import (MANUAL_CASH_HEAD, MANUAL_CASH_TAB, NETWORK_HEAD, NETWORK_TAB, PARTNERS_HEAD, merge_cash,
                    parse_manual_cash, CASH_HEAD, DEALS_HEAD, LEADS_HEAD, Products, attendance_grid, calc_values,
                    cash_values, deals_values, funnel_deals, funnel_leads, keep_manual_visits,
                    keep_partner_marks, mark_later, money_rows, month_values, network_chain_values,
                    network_tab_format_requests, parse_tracker_money, reconcile, visits_values, _txt,
                    TRANSFERS_HEAD, TRANSFERS_TAB, TRANSFERS_TOP, transfer_rows, transfers_sheet_values)
from .modes import ARCHIVE, REPORTING
from .products import PRODUCTS_TAB, parse_products
from .setup_sheet import API, Sheet

log = logging.getLogger(__name__)
DATA_TABS = {"Сделки": 14, "Касса": 14, "Лиды": 7, "Посещения": 7, "Посещаемость": 12, "По месяцам": 9}


def transfers_tab_format_requests(gid: int) -> list[dict]:
    """Первичное оформление листа «Переводы и перезачёты»: шапка на 4-й строке, ширины, рубли."""
    head = TRANSFERS_TOP - 1
    reqs = [
        {"updateSheetProperties": {"properties": {"sheetId": gid, "gridProperties": {"frozenRowCount": TRANSFERS_TOP}},
                                   "fields": "gridProperties.frozenRowCount"}},
        {"repeatCell": {"range": {"sheetId": gid, "startRowIndex": head, "endRowIndex": head + 1,
                                  "startColumnIndex": 0, "endColumnIndex": len(TRANSFERS_HEAD)},
                        "cell": {"userEnteredFormat": {"backgroundColor": {"red": 0.93, "green": 0.95, "blue": 0.97},
                                                       "textFormat": {"bold": True}}},
                        "fields": "userEnteredFormat(backgroundColor,textFormat)"}},
        {"repeatCell": {"range": {"sheetId": gid, "startRowIndex": 1, "endRowIndex": 2},
                        "cell": {"userEnteredFormat": {"textFormat": {"bold": True}}},
                        "fields": "userEnteredFormat.textFormat.bold"}},
        {"repeatCell": {"range": {"sheetId": gid, "startRowIndex": TRANSFERS_TOP, "endRowIndex": 5000,
                                  "startColumnIndex": 4, "endColumnIndex": 5},
                        "cell": {"userEnteredFormat": {"numberFormat": {"type": "NUMBER", "pattern": '#,##0" ₽"'}}},
                        "fields": "userEnteredFormat.numberFormat"}},
    ]
    for idx, px in enumerate([95, 170, 200, 260, 100, 280, 90, 130]):
        reqs.append({"updateDimensionProperties": {
            "range": {"sheetId": gid, "dimension": "COLUMNS", "startIndex": idx, "endIndex": idx + 1},
            "properties": {"pixelSize": px}, "fields": "pixelSize"}})
    return reqs


def _checkbox(gid, col: int, rows: int) -> dict:
    """Флажки «Ключевой» и «Был»: значения бот переписывает, а флажок должен остаться флажком."""
    return {"setDataValidation": {"range": {"sheetId": gid, "startRowIndex": 1, "endRowIndex": max(rows, 2) + 20,
                                            "startColumnIndex": col, "endColumnIndex": col + 1},
                                  "rule": {"condition": {"type": "BOOLEAN"}}}}


def _cell(x, sep: str):
    """Ссылка на вкладку партнёра — короткой ссылкой «открыть →», а не длинным адресом."""
    if isinstance(x, str) and x.startswith("https://docs.google.com/"):
        return f'=HYPERLINK("{x}"{sep}"открыть →")'
    return _txt(x)


def _write(sh: Sheet, tab: str, rows: list[list], width: int, start: str = "A1") -> None:
    sep = sh.sep()
    rows = [[_cell(x, sep) for x in r] for r in rows]
    from .workbook import col_letter
    import re as _re
    m = _re.match(r"([A-Z]+)(\d+)", start)
    c0 = sum((ord(ch) - 64) * 26 ** i for i, ch in enumerate(reversed(m[1]))) - 1
    sh.clear(f"'{tab}'!{start}:{col_letter(c0 + width - 1)}5000")
    if rows:
        sh.put(f"'{tab}'!{start}", rows)


def read_doc_text(session, doc_id: str) -> str:
    """Google Doc целиком текстом (выгрузка чатов Telegram)."""
    r = session.get(f"https://www.googleapis.com/drive/v3/files/{doc_id}/export",
                    params={"mimeType": "text/plain"}, timeout=120)
    r.raise_for_status()
    r.encoding = "utf-8"
    return r.text


def run(session, store, net, money_id: str, tracker_id: str = "", admin=None, skip_tabs: set | None = None,
        plan_id: str = "", sales_docs: list | None = None) -> list[str]:
    warnings = []
    main = next((b for b in net.books if not b.sandbox), None)
    if main is None or not money_id:
        return warnings
    today = net.today
    sh = Sheet(session, money_id)
    products = Products(parse_products(sh.get_values(f"'{PRODUCTS_TAB}'!A1:H200")))
    d = main.directory
    modes = {p.name: p.mode for p in d.partners}
    links = {n: f"https://docs.google.com/spreadsheets/d/{main.sheet_id}/edit#gid={g}" for n, g in main.gids.items()}
    tabs = [t for b in net.books for t in b.tabs if modes.get(t.name) != ARCHIVE and t.name not in (skip_tabs or set())]

    from .events_sync import EVENTS_TAB, parse_event_rows
    events = parse_event_rows(Sheet(session, main.sheet_id).get_values(f"'{EVENTS_TAB}'!A5:F500"))

    visits, cash = [], []
    if tracker_id:
        try:
            from .events_sync import read_tracker
            visits, cash = parse_tracker_money(read_tracker(session, tracker_id), d, today, events)
        except Exception as exc:
            warnings.append(f"Трекер не прочитан для «Денег» ({exc.__class__.__name__})")
    if admin is not None:
        try:
            from .admin_api import admin_cash
            got = admin_cash(admin, d)
            numbers = {c.number for c in got if c.number}
            cash = got + [c for c in cash if c.number not in numbers]     # оргвзнос из трекера, если в админке его нет
        except Exception as exc:
            # без админки касса неполная и без партнёров: цифры были бы неверными, поэтому оставляем прошлые
            log.exception("Админка: оплаты не получены")
            warnings.append("Админка не ответила, показаны данные прошлого обновления")
            sh.put("'_расчёт'!T4", [["; ".join(warnings)]], raw=True)
            log.warning("«Деньги» не переписаны: %s", exc)
            return warnings

    tabs_ids = sh.tabs()
    if MANUAL_CASH_TAB not in tabs_ids:
        gid = sh.add_tab(MANUAL_CASH_TAB, index=3, rows=500, cols=len(MANUAL_CASH_HEAD))
        sh.put(f"'{MANUAL_CASH_TAB}'!A1", [MANUAL_CASH_HEAD], raw=True)
        sh.batch([{"updateSheetProperties": {"properties": {"sheetId": gid, "gridProperties": {"frozenRowCount": 1}},
                                             "fields": "gridProperties.frozenRowCount"}},
                  {"repeatCell": {"range": {"sheetId": gid, "startRowIndex": 0, "endRowIndex": 1},
                                  "cell": {"userEnteredFormat": {"textFormat": {"bold": True}}},
                                  "fields": "userEnteredFormat.textFormat.bold"}}])
        tabs_ids[MANUAL_CASH_TAB] = gid
    manual = parse_manual_cash(sh.get_values(f"'{MANUAL_CASH_TAB}'!A1:I2000"), d, today)
    notified = []
    for doc in sales_docs or []:                    # уведомления «Новая продажа» из выгрузок Telegram
        try:
            from .money import parse_sale_messages, sales_to_cash
            notified += sales_to_cash(parse_sale_messages(read_doc_text(session, doc)), d, today)
        except Exception as exc:
            warnings.append(f"Выгрузка чата с продажами не прочитана ({exc.__class__.__name__}): дайте боту доступ")
    admin_part = [c for c in cash if c.source == "админка"]
    cash = merge_cash(admin_part, manual, notified, [c for c in cash if c.source != "админка"])
    from .money import normalize_products
    normalize_products(cash, products)

    deals = funnel_deals(tabs, modes, products, today, store.purchases())
    mark_later(deals)
    reconcile(deals, cash)
    leads = funnel_leads(tabs, modes, events, today)
    visits = keep_manual_visits(sh.get_values("'Посещения'!A1:G3000"), visits, today)
    rep = [p for p in d.partners if p.mode in REPORTING] or [p for p in d.partners if p.mode != ARCHIVE]
    active = [p for p in d.partners if p.mode != ARCHIVE]

    _write(sh, "Сделки", deals_values(deals, modes, links), len(DEALS_HEAD))
    _write(sh, "Касса", cash_values(cash), len(CASH_HEAD))
    sep = sh.sep()
    if TRANSFERS_TAB not in tabs_ids:               # переводы и перезачёты: рядом с «Кассой», в суммы не идут
        names = list(tabs_ids)
        idx = names.index("Касса") + 1 if "Касса" in names else None
        gid = sh.add_tab(TRANSFERS_TAB, index=idx, rows=1000, cols=len(TRANSFERS_HEAD))
        try:
            sh.batch(transfers_tab_format_requests(gid))
        except Exception:                           # оформление не должно останавливать пересчёт денег
            log.exception("Не удалось оформить лист «%s»", TRANSFERS_TAB)
        tabs_ids[TRANSFERS_TAB] = gid
    _write(sh, TRANSFERS_TAB, transfers_sheet_values(transfer_rows(deals, cash), sep), len(TRANSFERS_HEAD))
    _write(sh, "Лиды", [LEADS_HEAD] + leads, len(LEADS_HEAD))
    _write(sh, "Посещения", visits_values(visits), 7)
    grid = attendance_grid(visits, [p.name for p in rep])
    _write(sh, "Посещаемость", grid, max(len(grid[0]), 12), start="A3")
    plan_names = []
    if plan_id:
        try:
            from .modes import parse_plan_names
            plan_names = parse_plan_names(Sheet(session, plan_id).get_values("A1:Z300"))
        except Exception as exc:
            warnings.append(f"Таблица планирования не прочитана для «Денег» ({exc.__class__.__name__})")
    partners_old = sh.get_values("'Партнёры'!A1:H400")
    prow = keep_partner_marks(partners_old, d.partners, modes, links, plan_names, cash)
    _write(sh, "Партнёры", prow, len(PARTNERS_HEAD))
    if NETWORK_TAB not in tabs_ids:
        names = list(tabs_ids)
        idx = names.index("Партнёры") + 1 if "Партнёры" in names else None
        gid = sh.add_tab(NETWORK_TAB, index=idx, rows=500, cols=len(NETWORK_HEAD))
        sh.batch(network_tab_format_requests(gid))
        tabs_ids[NETWORK_TAB] = gid
    _write(sh, NETWORK_TAB, network_chain_values(prow, sep), len(NETWORK_HEAD))
    marks = {r[0]: r[2] for r in prow[1:]}
    _write(sh, "По месяцам", month_values(deals, leads, visits, [(p.name, p.mode, "★" if marks.get(p.name) else "")
                                                               for p in rep], money_rows(deals, cash, products)), 9)
    sh.batch([_checkbox(tabs_ids[t], c, n) for t, c, n in (("Партнёры", 2, len(prow)), ("Посещения", 4, len(visits) + 1))
              if t in tabs_ids])
    _write(sh, "_расчёт", calc_values(rep, sep), 10)
    _write(sh, "_расчёт", money_rows(deals, cash, products), 7, start="L1")
    from datetime import datetime, timedelta, timezone
    stamp = datetime.now(timezone(timedelta(hours=3))).strftime("%d.%m %H:%M")
    _write(sh, "_расчёт", [["Обновлено"], [stamp], ["Замечания"], ["; ".join(warnings) or "нет"]], 1, start="T1")
    log.info("«Деньги»: сделок %d, оплат %d, переводов %d, лидов %d, посещений %d", len(deals), len(cash),
             len(transfer_rows(deals, cash)), len(leads), len(visits))
    return warnings
