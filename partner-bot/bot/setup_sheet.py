"""Создание и поддержка структуры таблицы: вкладки партнёров, «Оглавление», «Сводка».

Бот вызывает ensure_structure раз в час: новый партнёр, добавленный строкой на лист
«Партнёры», через час получает свою вкладку и ссылку в оглавлении. Существующие
вкладки бот не трогает — их заполняют партнёры.

Можно запустить вручную:  python -m bot.setup_sheet SHEET_ID [--prefill-from "Воронка лидов"]
"""
from __future__ import annotations

import logging
import re
import time as _time
from datetime import date
from datetime import timedelta as _timedelta
from urllib.parse import quote

from .guide import (BOT_GUIDE, BOT_GUIDE_TAB, GUIDE, GUIDE_TAB, bot_guide_requests,
                    bot_guide_values, guide_requests, guide_values)
from .modes import ARCHIVE_PREFIX
from .partners import Directory
from .workbook import (days_horizon, MONTH_COL, PLAN_COL0, PLAN_HEADERS, STATUSES, col_letter, link_cell,
                       month_block_requests, month_block_values, partner_links,
                       partner_tab_format_requests, partner_tab_values, sep_for_locale)

log = logging.getLogger(__name__)
API = "https://sheets.googleapis.com/v4/spreadsheets"
SPRINT_END = date(2026, 12, 31)
TOC, SUMMARY, PARTNERS = "Оглавление", "Сводка", "Партнёры"


def service_email() -> str:
    """Email сервисного аккаунта бота — из ключа (для защиты заголовков)."""
    import json
    import os
    try:
        path = os.environ.get("GOOGLE_SERVICE_ACCOUNT_FILE", "secrets/service-account.json")
        return json.load(open(path))["client_email"]
    except Exception:
        return ""


class _Retrying:
    """Обёртка над сессией: при 429 (лимит Google 60 запросов в минуту) ждёт и повторяет."""
    def __init__(self, session):
        self._s = session

    def __getattr__(self, method):
        fn = getattr(self._s, method)

        def call(*a, **kw):
            for attempt in range(6):
                r = fn(*a, **kw)
                if getattr(r, "status_code", 200) != 429:
                    return r
                _time.sleep(min(60, 10 * (attempt + 1)))
            return r
        return call


class Sheet:
    def __init__(self, session, spreadsheet_id: str):
        self.s, self.id = _Retrying(session), spreadsheet_id

    def sep(self) -> str:
        if not hasattr(self, "_sep"):
            r = self.s.get(f"{API}/{self.id}", params={"fields": "properties.locale"}, timeout=30)
            r.raise_for_status()
            self._sep = sep_for_locale(r.json()["properties"].get("locale", ""))
        return self._sep

    def tabs(self) -> dict[str, int]:
        r = self.s.get(f"{API}/{self.id}", params={"fields": "sheets.properties(sheetId,title,index)"},
                       timeout=30)
        r.raise_for_status()
        return {sh["properties"]["title"]: sh["properties"]["sheetId"] for sh in r.json()["sheets"]}

    def batch(self, requests: list[dict]) -> dict:
        if not requests:
            return {}
        r = self.s.post(f"{API}/{self.id}:batchUpdate", json={"requests": requests}, timeout=60)
        r.raise_for_status()
        return r.json()

    def put(self, rng: str, values: list[list], raw: bool = False) -> None:
        r = self.s.put(f"{API}/{self.id}/values/{quote(rng)}",
                       params={"valueInputOption": "RAW" if raw else "USER_ENTERED"},
                       json={"range": rng, "values": values}, timeout=60)
        r.raise_for_status()

    def append(self, rng: str, values: list[list]) -> None:
        r = self.s.post(f"{API}/{self.id}/values/{quote(rng)}:append",
                        params={"valueInputOption": "USER_ENTERED", "insertDataOption": "INSERT_ROWS"},
                        json={"values": values}, timeout=30)
        r.raise_for_status()

    def get_values(self, rng: str) -> list[list]:
        r = self.s.get(f"{API}/{self.id}/values/{quote(rng)}", timeout=30)
        r.raise_for_status()
        return r.json().get("values", [])

    def clear(self, rng: str) -> None:
        r = self.s.post(f"{API}/{self.id}/values/{quote(rng)}:clear", json={}, timeout=30)
        r.raise_for_status()

    def add_tab(self, title: str, index: int | None = None, rows: int = 300, cols: int = 26) -> int:
        props = {"title": title, "gridProperties": {"rowCount": rows, "columnCount": cols}}
        if index is not None:
            props["index"] = index
        res = self.batch([{"addSheet": {"properties": props}}])
        return res["replies"][0]["addSheet"]["properties"]["sheetId"]


def create_partner_tab(sh: Sheet, name: str, start: date, clients: list[dict] | None = None,
                       days: dict | None = None, tab_title: str | None = None) -> int:
    title = tab_title or name
    tabs = sh.tabs()
    nav = {"toc": tabs.get(TOC), "guide": tabs.get(GUIDE_TAB)}
    sid = sh.add_tab(title, cols=PLAN_COL0 + len(PLAN_HEADERS) + 1)
    end = max(SPRINT_END, days_horizon(start))      # дни блока часов: до конца следующего месяца
    sh.put(f"'{title}'!A1", partner_tab_values(name, start, end, clients, sh.sep(), sid, days))
    sh.batch(partner_tab_format_requests(sid, sh.sep(), service_email())
             + month_block_requests(sid) + partner_links(sid, PLAN_COL0, nav["toc"], nav["guide"]))
    log.info("Создана вкладка партнёра «%s» (%d клиентов)", name, len(clients or []))
    return sid


def ensure_toc_tab(sh: Sheet, tabs: dict[str, int]) -> None:
    if TOC not in tabs:
        tabs[TOC] = sh.add_tab(TOC, index=0, rows=200, cols=6)
        sh.batch([{"updateSheetProperties": {"properties": {"sheetId": tabs[TOC], "gridProperties": {
            "frozenRowCount": 6}}, "fields": "gridProperties.frozenRowCount"}},
            {"updateDimensionProperties": {"range": {"sheetId": tabs[TOC], "dimension": "COLUMNS",
                                                     "startIndex": 0, "endIndex": 1},
                                           "properties": {"pixelSize": 230}, "fields": "pixelSize"}},
            {"repeatCell": {"range": {"sheetId": tabs[TOC], "startRowIndex": 0, "endRowIndex": 1},
                            "cell": {"userEnteredFormat": {"textFormat": {"bold": True, "fontSize": 14}}},
                            "fields": "userEnteredFormat.textFormat"}}])


def write_toc(sh: Sheet, directory: Directory, tabs: dict[str, int], sandbox: bool = False) -> None:
    ensure_toc_tab(sh, tabs)
    title = "Песочница новых партнёров" if sandbox else "Партнёрская сеть — CRM и планирование"
    rows = [
        [title],
        ["Найдите себя в списке и нажмите «Открыть →» — это ваша личная CRM."],
        [f"Впервые здесь? Начните с листа «{GUIDE_TAB}» — 5 минут чтения."],
        ["Каждый вечер до 19:00: у каждого клиента следующий шаг, факт за сегодня, план на завтра."],
        [f"Общая статистика — на листе «{SUMMARY}»."],
        ["Партнёр", "Вкладка", "Telegram"],
    ]
    shown = [p for p in directory.partners if not p.archived]
    for p in shown:
        gid = tabs.get(p.name)
        link = "Открыть →" if gid is not None else "вкладка появится в течение часа"
        rows.append([p.name, link, "@" + p.telegram.strip().lstrip("@") if p.username else ""])
    sh.clear(f"'{TOC}'!A1:C300")
    sh.put(f"'{TOC}'!A1", rows)
    links = [link_cell(tabs[TOC], 6 + i, 1, [("Открыть →", f"#gid={tabs[p.name]}")])
             for i, p in enumerate(shown) if tabs.get(p.name) is not None]
    if tabs.get(GUIDE_TAB) is not None:
        links.append(link_cell(tabs[TOC], 2, 1, [("📖 Открыть инструкцию", f"#gid={tabs[GUIDE_TAB]}")]))
    sh.batch(links)


def ensure_structure(session, spreadsheet_id: str, directory: Directory, today: date,
                     prefill: dict[str, list[dict]] | None = None, sandbox: bool = False,
                     force_toc: bool = False) -> list[str]:
    """Создаёт недостающие вкладки партнёров, обновляет оглавление. Возвращает созданные."""
    sh = Sheet(session, spreadsheet_id)
    sh.batch([{"updateSpreadsheetProperties": {"properties": {"timeZone": "Europe/Moscow"},
                                               "fields": "timeZone"}}])  # «сегодня» по Москве
    tabs = sh.tabs()
    if PARTNERS not in tabs:   # новая таблица (например, песочница) — заводим справочник
        from .sheets import PARTNERS_HEADER
        tabs[PARTNERS] = sh.add_tab(PARTNERS, rows=200, cols=4)
        sh.put(f"'{PARTNERS}'!A1", [PARTNERS_HEADER], raw=True)
    ensure_toc_tab(sh, tabs)               # оглавление и инструкция — до вкладок партнёров,
    if GUIDE_TAB not in tabs:              # чтобы в них сразу были ссылки на эти листы
        gid = sh.add_tab(GUIDE_TAB, index=1, rows=len(GUIDE) + 5, cols=2)
        sh.put(f"'{GUIDE_TAB}'!A1", guide_values(sandbox), raw=True)
        sh.batch(guide_requests(gid))
        tabs[GUIDE_TAB] = gid
        sh.batch([link_cell(gid, 0, 1, [("← Оглавление", f"#gid={tabs[TOC]}")])])
    created = []
    for p in directory.partners:
        if p.name in tabs or p.archived or ARCHIVE_PREFIX + p.name in tabs:
            continue
        tabs[p.name] = create_partner_tab(sh, p.name, today, (prefill or {}).get(p.name))
        created.append(p.name)
    if created or force_toc or TOC not in tabs:
        write_toc(sh, directory, tabs, sandbox)
    return created


SUMMARY_HEADER = [
    "Партнёр", "Активность, %", "Клиентов в работе", "Без касания 7 дней", "% клиентов с касанием",
    "Дней с фактом (из 7)", "Привлечение 7 дн, ч", "Прогрев 7 дн, ч", "Закрытие 7 дн, ч",
    "Привлечение 7 дн, людей", "Прогрев 7 дн, людей", "Закрытие 7 дн, людей",
    "Привлечение с 1-го числа, ч", "Прогрев с 1-го числа, ч", "Закрытие с 1-го числа, ч",
    "Новые контакты: факт / цель", "Партнёры 95: факт / цель", "Партнёры 280: факт / цель",
    "Маленький продукт: факт / цель",
]


def write_summary(session, spreadsheet_id: str, rows: list[list], updated: str,
                  tab: str = None, title: str = "Сводка по партнёрам (обновляет бот)") -> None:
    SUMMARY = tab or globals()["SUMMARY"]
    sh = Sheet(session, spreadsheet_id)
    tabs = sh.tabs()
    if SUMMARY not in tabs:
        sid = sh.add_tab(SUMMARY, index=1, rows=300, cols=len(SUMMARY_HEADER) + 1)
        sh.batch([
            {"updateSheetProperties": {"properties": {"sheetId": sid, "gridProperties": {
                "frozenRowCount": 3, "frozenColumnCount": 1}},
                "fields": "gridProperties.frozenRowCount,gridProperties.frozenColumnCount"}},
            {"repeatCell": {"range": {"sheetId": sid, "startRowIndex": 2, "endRowIndex": 3},
                            "cell": {"userEnteredFormat": {"textFormat": {"bold": True},
                                                           "wrapStrategy": "WRAP"}},
                            "fields": "userEnteredFormat.textFormat,userEnteredFormat.wrapStrategy"}},
            {"updateDimensionProperties": {"range": {"sheetId": sid, "dimension": "COLUMNS",
                                                     "startIndex": 0, "endIndex": 1},
                                           "properties": {"pixelSize": 200}, "fields": "pixelSize"}},
        ])
    sh.clear(f"'{SUMMARY}'!A1:{col_letter(len(SUMMARY_HEADER))}400")
    sh.put(f"'{SUMMARY}'!A1", [[title, f"обновлено {updated}"], [],
                                SUMMARY_HEADER, *rows], raw=True)
    tabs = sh.tabs()
    nav = [(t, f"#gid={tabs[k]}") for t, k in (("← Оглавление", TOC), ("📖 Инструкция", GUIDE_TAB)) if k in tabs]
    sh.batch([link_cell(tabs[SUMMARY], 0, 2 + i, [x]) for i, x in enumerate(nav)])


def week_sheet_format_requests(sid: int, columns: list[tuple[str, list[str]]], main: int) -> list[dict]:
    """Оформление листа «Итоги недели, новый» при создании и при смене колонок: строка 1 заголовок, 2 группы, 3 колонки,
    4 вся сеть. Колонки правее main (активность, часы, цели месяца) серые. ▲ зелёная, ▼ красная."""
    width = sum(len(cols) for _, cols in columns)
    grey, head_bg = {"red": 0.45, "green": 0.45, "blue": 0.45}, {"red": 0.93, "green": 0.95, "blue": 0.97}
    body = {"sheetId": sid, "startRowIndex": 3, "endRowIndex": 400, "startColumnIndex": 0, "endColumnIndex": width}

    def text_rule(kind: str, value: str, fmt: dict) -> dict:
        return {"addConditionalFormatRule": {"index": 0, "rule": {"ranges": [body], "booleanRule": {
            "condition": {"type": kind, "values": [{"userEnteredValue": value}]}, "format": fmt}}}}

    reqs = [
        {"updateSheetProperties": {"properties": {"sheetId": sid, "gridProperties": {
            "frozenRowCount": 3, "frozenColumnCount": 1}},
            "fields": "gridProperties.frozenRowCount,gridProperties.frozenColumnCount"}},
        {"repeatCell": {"range": {"sheetId": sid, "startRowIndex": 0, "endRowIndex": 1},
                        "cell": {"userEnteredFormat": {"textFormat": {"bold": True, "fontSize": 11}}},
                        "fields": "userEnteredFormat.textFormat"}},
        {"repeatCell": {"range": {"sheetId": sid, "startRowIndex": 1, "endRowIndex": 3,
                                  "startColumnIndex": 0, "endColumnIndex": width},
                        "cell": {"userEnteredFormat": {"textFormat": {"bold": True}, "wrapStrategy": "WRAP",
                                                       "horizontalAlignment": "CENTER", "verticalAlignment": "BOTTOM",
                                                       "backgroundColor": head_bg}},
                        "fields": "userEnteredFormat(textFormat,wrapStrategy,horizontalAlignment,"
                                  "verticalAlignment,backgroundColor)"}},
        {"repeatCell": {"range": {"sheetId": sid, "startRowIndex": 3, "endRowIndex": 4,
                                  "startColumnIndex": 0, "endColumnIndex": width},
                        "cell": {"userEnteredFormat": {"textFormat": {"bold": True}}},
                        "fields": "userEnteredFormat.textFormat.bold"}},
        {"repeatCell": {"range": {"sheetId": sid, "startRowIndex": 1, "endRowIndex": 400,
                                  "startColumnIndex": main, "endColumnIndex": width},
                        "cell": {"userEnteredFormat": {"textFormat": {"foregroundColor": grey}}},
                        "fields": "userEnteredFormat.textFormat.foregroundColor"}},
        {"repeatCell": {"range": {**body, "startColumnIndex": 1},
                        "cell": {"userEnteredFormat": {"horizontalAlignment": "RIGHT"}},
                        "fields": "userEnteredFormat.horizontalAlignment"}},
        text_rule("TEXT_EQ", "нет", {"textFormat": {"italic": True, "foregroundColor": grey}}),
        text_rule("TEXT_STARTS_WITH", "▼", {"textFormat": {"foregroundColor": {"red": 0.8, "green": 0.1, "blue": 0.1}}}),
        text_rule("TEXT_STARTS_WITH", "▲", {"textFormat": {"foregroundColor": {"red": 0.1, "green": 0.55, "blue": 0.2}}}),
        {"updateDimensionProperties": {"range": {"sheetId": sid, "dimension": "COLUMNS", "startIndex": 0, "endIndex": 1},
                                       "properties": {"pixelSize": 250}, "fields": "pixelSize"}},
        {"updateDimensionProperties": {"range": {"sheetId": sid, "dimension": "COLUMNS", "startIndex": 1,
                                                 "endIndex": width},
                                       "properties": {"pixelSize": 88}, "fields": "pixelSize"}},
    ]
    col = 0
    for title, cols in columns:                      # подпись группы тянется над своими колонками
        if title and len(cols) > 1:
            reqs.append({"mergeCells": {"mergeType": "MERGE_ALL", "range": {
                "sheetId": sid, "startRowIndex": 1, "endRowIndex": 2,
                "startColumnIndex": col, "endColumnIndex": col + len(cols)}}})
        col += len(cols)
    return reqs


def week_sheet_relayout_requests(sh: Sheet, sid: int, columns: list[tuple[str, list[str]]], main: int) -> list[dict]:
    """Готовый лист под новый набор колонок: старые объединения, правила цвета и серый текст снимаются,
    недостающие колонки добавляются, дальше оформление как у нового листа. Всё одним пакетом."""
    r = sh.s.get(f"{API}/{sh.id}", params={"fields": "sheets(properties(sheetId,gridProperties),conditionalFormats)"},
                 timeout=30)
    r.raise_for_status()
    info = next(x for x in r.json()["sheets"] if x["properties"]["sheetId"] == sid)
    width = sum(len(cols) for _, cols in columns)
    have = info["properties"]["gridProperties"]["columnCount"]
    whole = {"sheetId": sid, "startRowIndex": 0, "startColumnIndex": 0, "endColumnIndex": max(have, width)}
    reqs = [{"appendDimension": {"sheetId": sid, "dimension": "COLUMNS", "length": width - have}}] if have < width else []
    reqs += [{"unmergeCells": {"range": whole}},
             {"repeatCell": {"range": whole, "cell": {}, "fields": "userEnteredFormat"}}]
    reqs += [{"deleteConditionalFormatRule": {"sheetId": sid, "index": 0}} for _ in info.get("conditionalFormats", [])]
    return reqs + week_sheet_format_requests(sid, columns, main)


def write_week_sheet(session, spreadsheet_id: str, tab: str, title: list[str], columns: list[tuple[str, list[str]]],
                     rows: list[list], main: int, after: str = "") -> None:
    """Пишет лист плана и факта недели. Создаёт его, если нет (рядом с листом after); чужие листы не трогает.
    title: ячейки первой строки, [неделя, пояснение]."""
    sh = Sheet(session, spreadsheet_id)
    tabs = sh.tabs()
    head = [c for _, cols in columns for c in cols]
    if tab not in tabs:
        names = list(tabs)
        sid = sh.add_tab(tab, index=names.index(after) + 1 if after in names else 1, rows=400, cols=len(head))
        try:
            sh.batch(week_sheet_format_requests(sid, columns, main))
        except Exception:                           # без оформления лист всё равно полезен: цифры важнее
            log.exception("Не удалось оформить лист «%s»", tab)
    else:
        have = next(iter(sh.get_values(f"'{tab}'!A3:BZ3")), [])
        if have != head:                            # состав колонок поменялся: оформление переезжает на новые места
            sh.batch(week_sheet_relayout_requests(sh, tabs[tab], columns, main))
    groups = [title_ if i == 0 else "" for title_, cols in columns for i in range(len(cols))]
    sh.clear(f"'{tab}'!A1:{col_letter(len(head) - 1)}400")
    sh.put(f"'{tab}'!A1", [title, groups, head, *rows], raw=True)


def add_nav_links(sh: Sheet, partner_tabs: list) -> int:
    """Переставляет переходы на существующих вкладках (partner_tabs — PartnerTab с plan_col)."""
    tabs = sh.tabs()
    reqs, clear = [], []
    for t in partner_tabs:
        if t.name in tabs and t.plan_col is not None:
            reqs += partner_links(tabs[t.name], t.plan_col, tabs.get(TOC), tabs.get(GUIDE_TAB))
            clear.append(f"'{t.name}'!A3")
    if GUIDE_TAB in tabs and TOC in tabs:
        reqs.append(link_cell(tabs[GUIDE_TAB], 0, 1, [("← Оглавление", f"#gid={tabs[TOC]}")]))
    for rng in clear:
        sh.clear(rng)
    sh.batch(reqs)
    return len(reqs)


def main() -> None:
    import argparse
    import os
    from .sheets import fetch_xlsx, google_session, parse_funnel, parse_partners

    logging.basicConfig(level=logging.INFO)
    ap = argparse.ArgumentParser()
    ap.add_argument("sheet_id")
    ap.add_argument("--prefill-from", help="лист со старой воронкой, клиенты разложатся по партнёрам")
    ap.add_argument("--sandbox", action="store_true")
    args = ap.parse_args()
    sa = os.environ.get("GOOGLE_SERVICE_ACCOUNT_FILE", "secrets/service-account.json")
    session = google_session(sa)
    data, _ = fetch_xlsx(args.sheet_id, sa, session)
    directory = Directory.from_records(parse_partners(data) or [])
    prefill = {}
    if args.prefill_from:
        f = parse_funnel(data, args.prefill_from)
        for l in f.leads:
            name, known = directory.resolve(l.source)
            if not known:
                continue
            prefill.setdefault(name, []).append({
                "name": l.name, "source": "мероприятие 29.10",
                "status": l.status, "description": l.description,
                "touches": [{"n": t.n, "date": t.when.isoformat() if t.when else t.raw, "fmt": t.fmt}
                            for t in l.touches]})
    created = ensure_structure(session, args.sheet_id, directory, date.today(), prefill, args.sandbox)
    print("Созданы вкладки:", ", ".join(created) or "нет новых")


if __name__ == "__main__":
    main()


def rebuild_partner_tabs(session, spreadsheet_id: str, today: date, only: list[str] | None = None) -> list[str]:
    """Пересобирает вкладки партнёров по новому макету, сохраняя клиентов, историю и часы."""
    from .sheets import fetch_xlsx
    from .workbook import parse_partner_tabs
    import os
    sa = os.environ.get("GOOGLE_SERVICE_ACCOUNT_FILE", "secrets/service-account.json")
    sh = Sheet(session, spreadsheet_id)
    data, _ = fetch_xlsx(spreadsheet_id, sa, session)
    tabs = sh.tabs()
    done = []
    for t in parse_partner_tabs(data):
        if only and t.name not in only:
            continue
        clients = []
        for l in t.clients:     # история касаний переносится целиком, как есть
            clients.append({
                "name": l.name, "source": l.source, "status": l.status, "description": l.description,
                "next_date": l.next_date.isoformat() if l.next_date else "", "next_what": l.next_what,
                "touches": [{"n": x.n, "date": x.when.isoformat() if x.when else x.raw, "fmt": x.fmt,
                             "minutes": x.minutes} for x in l.touches]})
        start = min(t.days) if t.days else today
        tmp = f"_новая {t.name}"
        new_id = create_partner_tab(sh, t.name, start, clients, t.days, tab_title=tmp)
        # новая вкладка готова — только теперь убираем старую и переименовываем
        sh.batch([{"deleteSheet": {"sheetId": tabs[t.name]}},
                  {"updateSheetProperties": {"properties": {"sheetId": new_id, "title": t.name},
                                             "fields": "title"}}])
        done.append(t.name)
    return done


HISTORY_ADD = 5   # сколько касаний добавлять за раз


def expand_history(sh: Sheet, tab, gid: int, add: int = HISTORY_ADD) -> None:
    """Добавляет касания («Дата / Формат (этап) / Мин») после последнего; блок часов сдвигается вправо.

    Вставка идёт прямо перед разделителем, поэтому диапазоны формул факта расширяются сами."""
    from .workbook import HEADER_ROW, COL_NEXT_DATE, touch_headers
    last = tab.touch_cols[-1]
    triple = len(last) > 3 and last[3] is not None
    step = 3 if triple else 2
    ins = (last[3] if triple else last[2]) + 1
    heads = []
    for k in range(add):
        heads += touch_headers(last[0] + k + 1)[:step] if triple else [f"Дата {last[0] + k + 1}-го касания", "Формат"]
    reqs = [{"insertDimension": {"range": {"sheetId": gid, "dimension": "COLUMNS",
                                           "startIndex": ins, "endIndex": ins + step * add},
                                 "inheritFromBefore": True}},
            _text_row(gid, HEADER_ROW - 1, ins, heads)]
    # новые колонки наследуют проверку соседней «Мин» — каждой колонке ставим свою заново
    new_touch = [(last[0] + k + 1, ins + step * k, ins + step * k + 1, ins + step * k + 2 if triple else None)
                 for k in range(add)]
    reqs += touch_column_requests(gid, new_touch, tab.client_end)
    if tab.plan_col is not None:   # ссылка «→ к моим часам» должна вести на новый адрес
        new_plan = tab.plan_col + step * add
        reqs.append(link_cell(gid, 0, COL_NEXT_DATE,
                              [("→ к моим часам", f"#gid={gid}&range={col_letter(new_plan)}{HEADER_ROW}")],
                              size=12, bold=True))
    sh.batch(reqs)
    log.info("Вкладка «%s»: добавлено %d касаний", tab.name, add)


def new_day_rows(tab, today: date) -> list[tuple[int, date]]:
    """Каких дней не хватает в блоке часов: [(строка, дата)] от дня после последнего до конца следующего месяца."""
    if tab.plan_col is None or not tab.touch_cols or not tab.days:
        return []
    last = max(tab.days)
    row = max(d.row for d in tab.days.values())
    if not row:
        return []
    n = (days_horizon(today) - last).days
    return [(row + k, last + _timedelta(days=k)) for k in range(1, n + 1)]


def day_rows_requests(tab, gid: int, rows: list[tuple[int, date]], sheet: dict) -> list[dict]:
    """Оформление новых строк дней по образцу последней: формат, подсветка «сегодня/завтра», проверки;
    защита бота в блоке часов дотягивается до последнего дня. sheet: элемент sheets из ответа API."""
    from .workbook import FIRST_ROW
    first, end = rows[0][0], rows[-1][0]
    width = len(PLAN_HEADERS)
    reqs = []
    have = sheet.get("properties", {}).get("gridProperties", {}).get("rowCount")
    if have and end > have:
        reqs.append({"appendDimension": {"sheetId": gid, "dimension": "ROWS", "length": end - have}})
    src = {"sheetId": gid, "startRowIndex": first - 2, "endRowIndex": first - 1,
           "startColumnIndex": tab.plan_col, "endColumnIndex": tab.plan_col + width}
    dst = {**src, "startRowIndex": first - 1, "endRowIndex": end}
    reqs += [{"copyPaste": {"source": src, "destination": dst, "pasteType": "PASTE_FORMAT"}},
             {"copyPaste": {"source": src, "destination": dst, "pasteType": "PASTE_DATA_VALIDATION"}}]
    for pr in sheet.get("protectedRanges", []):
        rg = pr.get("range", {})
        if (pr.get("description") or "").startswith("bot:") and rg.get("startRowIndex") == FIRST_ROW - 1 \
                and rg.get("endRowIndex", end) < end and rg.get("startColumnIndex", 0) >= tab.plan_col:
            reqs.append({"updateProtectedRange": {"protectedRange": {
                "protectedRangeId": pr["protectedRangeId"], "range": {**rg, "endRowIndex": end}},
                "fields": "range"}})
    return reqs


def day_rows_values(tab, rows: list[tuple[int, date]], sep: str) -> list[dict]:
    """Значения новых строк дней: дата, формулы факта и «% плана». План и заметки не трогаем."""
    from .workbook import P_FACT, P_PCT, fact_formulas, pct_formula
    hist0 = min(t[1] for t in tab.touch_cols)
    cell = lambda off, r: f"'{tab.name}'!{col_letter(tab.plan_col + off)}{r}"
    data = []
    for r, d in rows:
        data += [{"range": cell(0, r), "values": [[d.isoformat()]]},
                 {"range": f"{cell(P_FACT, r)}:{col_letter(tab.plan_col + P_FACT + 5)}{r}",
                  "values": [fact_formulas(r, tab.plan_col, hist0, sep, tab.client_end)]},
                 {"range": cell(P_PCT, r), "values": [[pct_formula(r, tab.plan_col, sep)]]}]
    return data


def extend_days(sh: Sheet, tab, gid: int, today: date) -> int:
    """В блоке часов всегда есть строки дней до конца следующего месяца. Возвращает число добавленных дней."""
    rows = new_day_rows(tab, today)
    if not rows:
        return 0
    r = sh.s.get(f"{API}/{sh.id}", params={
        "fields": "sheets(properties(sheetId,gridProperties.rowCount),"
                  "protectedRanges(protectedRangeId,description,range))"}, timeout=30)
    r.raise_for_status()
    sheet = next((x for x in r.json().get("sheets", []) if x["properties"]["sheetId"] == gid), {})
    sh.batch(day_rows_requests(tab, gid, rows, sheet))
    r = sh.s.post(f"{API}/{sh.id}/values:batchUpdate",
                  json={"valueInputOption": "USER_ENTERED", "data": day_rows_values(tab, rows, sh.sep())}, timeout=60)
    r.raise_for_status()
    log.info("Вкладка «%s»: добавлены дни %s по %s (строки %d-%d)", tab.name,
             rows[0][1].isoformat(), rows[-1][1].isoformat(), rows[0][0], rows[-1][0])
    return len(rows)


def client_rows_requests(tab, gid: int, add: int) -> list[dict]:
    """Новые строки под клиентов сразу за последней: формат, подсветка и списки, как у неё, плюс номера.
    Копируем только блок клиентов (до разделителя перед часами): формулы факта остаются в своих строках.
    Клиенты, вписанные ниже оформленных строк, остаются на месте: их строки оформляются, новые встают после них."""
    from .workbook import HEADER_ROW
    end = tab.client_end                      # последняя оформленная строка (с 1) = индекс первой следующей (с 0)
    over = clients_below_area(tab)
    width = (tab.plan_col - 1) if tab.plan_col is not None else len(tab.touch_cols) * 3 + 16
    src = {"sheetId": gid, "startRowIndex": end - 1, "endRowIndex": end,
           "startColumnIndex": 0, "endColumnIndex": width}
    dst = {**src, "startRowIndex": end, "endRowIndex": end + over + add}
    return [{"insertDimension": {"range": {"sheetId": gid, "dimension": "ROWS",
                                           "startIndex": end + over, "endIndex": end + over + add},
                                 "inheritFromBefore": True}},
            {"copyPaste": {"source": src, "destination": dst, "pasteType": "PASTE_FORMAT"}},
            {"copyPaste": {"source": src, "destination": dst, "pasteType": "PASTE_DATA_VALIDATION"}},
            {"updateCells": {"start": {"sheetId": gid, "rowIndex": end, "columnIndex": 0},
                             "fields": "userEnteredValue",
                             "rows": [{"values": [{"userEnteredValue": {"numberValue": end + k + 1 - HEADER_ROW}}]}
                                      for k in range(over + add)]}}]


def clients_below_area(tab) -> int:
    """На сколько строк клиенты вышли за оформленное место (вписаны ниже последней строки с номером)."""
    return max(0, max((c.row for c in tab.clients), default=0) - tab.client_end)


def client_area_requests(tab, sheet: dict, end: int) -> list[dict]:
    """Защита бота и режимы фильтрации, которые кончаются раньше последней строки клиентов, до неё дотягиваются.
    sheet: элемент sheets из ответа API с protectedRanges и filterViews. Блок часов справа не трогаем."""
    from .workbook import FIRST_ROW, HEADER_ROW
    reqs = []
    for pr in sheet.get("protectedRanges", []):
        rg = pr.get("range", {})
        if (pr.get("description") or "").startswith("bot:") and rg.get("startRowIndex") == FIRST_ROW - 1 \
                and rg.get("endRowIndex", end) < end \
                and (tab.plan_col is None or rg.get("startColumnIndex", 0) < tab.plan_col - 1):
            reqs.append({"updateProtectedRange": {"protectedRange": {
                "protectedRangeId": pr["protectedRangeId"], "range": {**rg, "endRowIndex": end}},
                "fields": "range"}})
    for v in sheet.get("filterViews", []):
        rg = v.get("range", {})
        if rg.get("startRowIndex") == HEADER_ROW - 1 and rg.get("endRowIndex", end) < end:
            reqs.append({"updateFilterView": {"filter": {
                "filterViewId": v["filterViewId"], "range": {**rg, "endRowIndex": end}}, "fields": "range"}})
    return reqs


_RANGE_END = re.compile(r"(:\$[A-Z]+\$)(\d+)")


def fact_range_updates(tab, formulas: list[list], end: int) -> list[dict]:
    """Формулы факта, которые смотрят на клиентов не до последней строки: конец диапазонов меняется на неё.
    formulas: блок факта (6 колонок) с FORMULA-рендером, с FIRST_ROW."""
    from .workbook import FIRST_ROW, P_FACT
    out = []
    for i, row in enumerate(formulas):
        for j, v in enumerate(row):
            if not (isinstance(v, str) and v.startswith("=")):
                continue
            new = _RANGE_END.sub(lambda m: m.group(1) + (str(end) if int(m.group(2)) < end else m.group(2)), v)
            if new != v:
                out.append({"range": f"'{tab.name}'!{col_letter(tab.plan_col + P_FACT + j)}{FIRST_ROW + i}",
                            "values": [[new]]})
    return out


def align_client_area(sh: Sheet, tab, gid: int, end: int | None = None) -> int:
    """Всё, что завязано на число строк клиентов, приводится к их настоящему концу: формулы факта,
    защита, режимы фильтрации. Нужно после добавления строк, ботом или руками. Возвращает число правок."""
    from .workbook import FIRST_ROW, P_FACT
    end = end or tab.client_end
    r = sh.s.get(f"{API}/{sh.id}", params={
        "fields": "sheets(properties.sheetId,protectedRanges(protectedRangeId,description,range),"
                  "filterViews(filterViewId,range))"}, timeout=30)
    r.raise_for_status()
    sheet = next((x for x in r.json().get("sheets", []) if x["properties"]["sheetId"] == gid), {})
    reqs = client_area_requests(tab, sheet, end)
    sh.batch(reqs)
    data = []
    if tab.plan_col is not None:
        c0, c1 = col_letter(tab.plan_col + P_FACT), col_letter(tab.plan_col + P_FACT + 5)
        rng = f"'{tab.name}'!{c0}{FIRST_ROW}:{c1}"
        r = sh.s.get(f"{API}/{sh.id}/values/{quote(rng)}", params={"valueRenderOption": "FORMULA"}, timeout=30)
        r.raise_for_status()
        data = fact_range_updates(tab, r.json().get("values", []), end)
        if data:
            r = sh.s.post(f"{API}/{sh.id}/values:batchUpdate",
                          json={"valueInputOption": "USER_ENTERED", "data": data}, timeout=60)
            r.raise_for_status()
    if reqs or data:
        log.info("Вкладка «%s»: место под клиентов до строки %d (защита и фильтры: %d, формулы факта: %d)",
                 tab.name, end, len(reqs), len(data))
    return len(reqs) + len(data)


def expand_clients(sh: Sheet, tab, gid: int, add: int | None = None) -> int:
    """Строки под клиентов заканчиваются: добавляет новые в конец и дотягивает до них формулы и защиту.
    Возвращает новую последнюю строку клиентов."""
    from .workbook import CLIENT_ROWS_ADD
    add = add or CLIENT_ROWS_ADD
    sh.batch(client_rows_requests(tab, gid, add))
    end = tab.client_end + clients_below_area(tab) + add
    log.info("Вкладка «%s»: добавлено %d строк под клиентов, теперь до строки %d", tab.name, add, end)
    align_client_area(sh, tab, gid, end)
    tab.client_end = end
    return end


def touch_column_requests(gid: int, touch_cols: list, last: int | None = None) -> list[dict]:
    """Колонки истории: дата — календарь, «Формат (этап)» — свободный текст без проверки,
    «Мин» — число. Так текст «вебинар, прогрев» никогда не упрётся в проверку «только число»."""
    from .workbook import CLIENT_ROWS, FIRST_ROW, HEADER_ROW
    last = last or HEADER_ROW + CLIENT_ROWS

    def rng(c):
        return {"sheetId": gid, "startRowIndex": FIRST_ROW - 1, "endRowIndex": last,
                "startColumnIndex": c, "endColumnIndex": c + 1}

    def width(c, px):
        return {"updateDimensionProperties": {"range": {"sheetId": gid, "dimension": "COLUMNS",
                                                        "startIndex": c, "endIndex": c + 1},
                                              "properties": {"pixelSize": px}, "fields": "pixelSize"}}
    reqs = []
    for t in touch_cols:
        d, f = t[1], t[2]
        m = t[3] if len(t) > 3 else None
        reqs += [
            {"repeatCell": {"range": rng(d), "cell": {"userEnteredFormat": {
                "numberFormat": {"type": "DATE", "pattern": "dd.mm.yyyy"}}}, "fields": "userEnteredFormat.numberFormat"}},
            {"setDataValidation": {"range": rng(d), "rule": {"condition": {"type": "DATE_IS_VALID"},
                                   "inputMessage": "Дата касания (календарь — двойной клик)", "strict": True}}},
            width(d, 100),
        ]
        if f is not None:
            reqs += [{"setDataValidation": {"range": rng(f)}},
                     {"repeatCell": {"range": rng(f), "cell": {"userEnteredFormat": {
                         "numberFormat": {"type": "TEXT"}}}, "fields": "userEnteredFormat.numberFormat"}},
                     width(f, 150)]
        if m is not None:
            reqs += [{"setDataValidation": {"range": rng(m), "rule": {"condition": {
                "type": "NUMBER_GREATER_THAN_EQ", "values": [{"userEnteredValue": "0"}]},
                "inputMessage": "Минуты этого касания", "strict": True}}},
                     {"repeatCell": {"range": rng(m), "cell": {"userEnteredFormat": {
                         "numberFormat": {"type": "NUMBER", "pattern": "0"}}}, "fields": "userEnteredFormat.numberFormat"}},
                     width(m, 50)]
    return reqs


def event_status_requests(tab, gid: int, sep: str) -> list[dict]:
    """Статус «Событие (не клиент)» на существующей вкладке: новый список статусов и правило
    подсветки поверх красного — строка-событие не краснеет (первое правило важнее)."""
    from .workbook import CLIENT_ROWS, FIRST_ROW, HEADER_ROW, STATUSES, fx
    if tab.status_col is None or tab.next_date_col is None:
        return []
    st = col_letter(tab.status_col)

    def rng(c):
        return {"sheetId": gid, "startRowIndex": FIRST_ROW - 1, "endRowIndex": tab.client_end,
                "startColumnIndex": c, "endColumnIndex": c + 1}
    return [
        {"setDataValidation": {"range": rng(tab.status_col), "rule": {
            "condition": {"type": "ONE_OF_LIST", "values": [{"userEnteredValue": s} for s in STATUSES]},
            "showCustomUi": True, "strict": False}}},
        {"addConditionalFormatRule": {"index": 0, "rule": {
            "ranges": [rng(1), rng(tab.next_date_col)],
            "booleanRule": {"condition": {"type": "CUSTOM_FORMULA", "values": [
                {"userEnteredValue": fx(f'=REGEXMATCH(LOWER(${st}{FIRST_ROW}),"событие")', sep)}]},
                "format": {"backgroundColor": {"red": 0.93, "green": 0.95, "blue": 1.0},
                           "textFormat": {"bold": False, "foregroundColor": {"red": 0.2, "green": 0.2, "blue": 0.2}}}}}}},
    ]


def pause_status_requests(tab, gid: int, sep: str) -> list[dict]:
    """«Лид на паузе» на существующей вкладке: новый список статусов и серое правило поверх
    красного — пока дата следующего шага (когда вернуться) не прошла."""
    from .workbook import CLIENT_ROWS, FIRST_ROW, HEADER_ROW, PAUSE_RE, STATUSES, fx
    if tab.status_col is None or tab.next_date_col is None:
        return []
    st, nd = col_letter(tab.status_col), col_letter(tab.next_date_col)

    def rng(c):
        return {"sheetId": gid, "startRowIndex": FIRST_ROW - 1, "endRowIndex": tab.client_end,
                "startColumnIndex": c, "endColumnIndex": c + 1}
    return [
        {"setDataValidation": {"range": rng(tab.status_col), "rule": {
            "condition": {"type": "ONE_OF_LIST", "values": [{"userEnteredValue": s} for s in STATUSES]},
            "showCustomUi": True, "strict": False}}},
        {"addConditionalFormatRule": {"index": 0, "rule": {
            "ranges": [rng(1), rng(tab.next_date_col)],
            "booleanRule": {"condition": {"type": "CUSTOM_FORMULA", "values": [{"userEnteredValue": fx(
                f'=AND(REGEXMATCH(LOWER(${st}{FIRST_ROW}),"{PAUSE_RE}"),${nd}{FIRST_ROW}>=TODAY())', sep)}]},
                "format": {"backgroundColor": {"red": 0.93, "green": 0.93, "blue": 0.93},
                           "textFormat": {"bold": False, "foregroundColor": {"red": 0.4, "green": 0.4, "blue": 0.4}}}}}}},
    ]


def migrate_statuses(sh: Sheet, tabs: list) -> int:
    """Старые статусы в клиентских строках → новые («Оплатил 240» → «Оплатил 280»)."""
    from .workbook import STATUS_MIGRATION
    data = []
    for t in tabs:
        if t.status_col is None:
            continue
        for c in t.clients:
            new = STATUS_MIGRATION.get((c.status or "").strip().lower())
            if new and new != c.status:
                data.append({"range": f"'{t.name}'!{col_letter(t.status_col)}{c.row}", "values": [[new]]})
                c.status = new
    if data:
        r = sh.s.post(f"{API}/{sh.id}/values:batchUpdate", json={"valueInputOption": "RAW", "data": data}, timeout=60)
        r.raise_for_status()
    return len(data)


COLUMN_NOTES = {   # подсказки при наведении на заголовок вкладки партнёра
    "имя клиента": "Фамилия и имя. Одна строка — один человек.",
    "контакт": "По желанию: @ник, телефон или почта. Пригодится при переносе в Советник.",
    "откуда пришёл": "Выберите мероприятие из списка или впишите свой вариант (рекомендация, соцсети). "
                     "Отсюда считаются лиды с мероприятий.",
    "следующий шаг: дата": "Когда следующий шаг. Двойной клик — календарь. Шаг сам уйдёт в историю касаний.",
    "следующий шаг: что": "Что именно сделаете: «созвон», «пригласить на встречу 10.12».",
    "время, мин": "Сколько минут займёт шаг: 15, 30, 60. Из минут считаются ваши часы.",
    "этап": "Привлечение, прогрев или закрытие — из списка. Без этапа часы не посчитаются.",
    "текущий статус": "Что сейчас с человеком — из списка. «Лид на паузе» + дата шага = строка не краснеет.",
    "продукт": "Что купил — из списка. Сумму вписывать не нужно. При «Оплатил 95/280/650» и «Купил Книгу ЛУ» "
               "подставится сам.",
    "покупки (пишет бот)": "Все покупки человека с датами — бот пишет сам, править не нужно.",
    "что происходит": "Пара слов: что волнует, о чём договорились.",
    "мероприятие": "На какое мероприятие пригласили — из списка.",
    "был": "Галочка — пришёл на это мероприятие.",
    "в советнике": "Галочка — зарегистрировался в Советнике.",
}


def header_note_requests(tab, gid: int) -> list[dict]:
    from .workbook import HEADER_ROW
    reqs = []
    cols = {"имя клиента": 1, "контакт": tab.contact_col, "откуда пришёл": tab.source_col,
            "следующий шаг: дата": tab.next_date_col, "следующий шаг: что": tab.next_what_col,
            "время, мин": tab.time_col, "текущий статус": tab.status_col, "продукт": tab.product_col,
            "покупки (пишет бот)": tab.purchases_col, "что происходит": tab.desc_col, "мероприятие": tab.event_col}
    if tab.event_col is not None:
        cols["был"], cols["в советнике"] = tab.event_col + 1, tab.event_col + 2
    if tab.next_what_col is not None and tab.time_col is not None:
        cols["этап"] = tab.time_col + 1
    for k, c in cols.items():
        if c is not None:
            reqs.append({"updateCells": {"rows": [{"values": [{"note": COLUMN_NOTES[k]}]}], "fields": "note",
                                         "start": {"sheetId": gid, "rowIndex": HEADER_ROW - 1, "columnIndex": c}}})
    reqs.append({"updateCells": {"rows": [{"values": [{"userEnteredValue": {"stringValue": HINT_TEXT()}}]}],
                                 "fields": "userEnteredValue", "start": {"sheetId": gid, "rowIndex": 1, "columnIndex": 0}}})
    return reqs


def HINT_TEXT() -> str:
    from .workbook import HINT_CLIENTS
    return HINT_CLIENTS


def refresh_status_lists(sh: Sheet, tabs: list, gids: dict) -> int:
    """Список «Текущего статуса» на всех вкладках — как в коде (новые статусы появляются у всех)."""
    from .workbook import CLIENT_ROWS, FIRST_ROW, HEADER_ROW, STATUSES
    reqs = []
    for t in tabs:
        gid = gids.get(t.name)
        if gid is None or t.status_col is None:
            continue
        reqs.append({"setDataValidation": {"range": {
            "sheetId": gid, "startRowIndex": FIRST_ROW - 1, "endRowIndex": t.client_end,
            "startColumnIndex": t.status_col, "endColumnIndex": t.status_col + 1}, "rule": {
            "condition": {"type": "ONE_OF_LIST", "values": [{"userEnteredValue": x} for x in STATUSES]},
            "showCustomUi": True, "strict": False}}})
    sh.batch(reqs)
    return len(reqs)


def far_step_color_requests(tab, gid: int, existing_rules: list[dict], sep: str) -> list[dict]:
    """Переводит правило красной подсветки с >7 дней на просрочку/пусто и добавляет фиолетовую для >14 дней."""
    from .workbook import (CLIENT_ROWS, COL_NAME, FIRST_ROW, HEADER_ROW, PURPLE_BG, PURPLE_TEXT,
                           RED_BG, RED_TEXT, purple_rule_formula, red_rule_formula)
    if tab.status_col is None or tab.next_date_col is None:
        return []
    nd, st = col_letter(tab.next_date_col), col_letter(tab.status_col)

    def rng(c):
        return {"sheetId": gid, "startRowIndex": FIRST_ROW - 1, "endRowIndex": tab.client_end,
                "startColumnIndex": c, "endColumnIndex": c + 1}

    ranges = [rng(COL_NAME), rng(tab.next_date_col)]
    reqs: list[dict] = []
    has_purple = False
    for idx, rule in enumerate(existing_rules or []):
        vals = rule.get("booleanRule", {}).get("condition", {}).get("values") or []
        formula = str(vals[0].get("userEnteredValue", "")) if vals else ""
        low = formula.lower()
        if "today()+14" in low:
            has_purple = True
        elif "today()+7" in low:
            reqs.append({"updateConditionalFormatRule": {
                "sheetId": gid,
                "index": idx,
                "rule": {
                    "ranges": ranges,
                    "booleanRule": {
                        "condition": {"type": "CUSTOM_FORMULA",
                                      "values": [{"userEnteredValue": red_rule_formula(nd, st, sep)}]},
                        "format": {"backgroundColor": RED_BG,
                                   "textFormat": {"foregroundColor": RED_TEXT, "bold": True}},
                    },
                },
            }})
    if not has_purple:
        reqs.append({"addConditionalFormatRule": {"index": 0, "rule": {
            "ranges": ranges,
            "booleanRule": {
                "condition": {"type": "CUSTOM_FORMULA",
                              "values": [{"userEnteredValue": purple_rule_formula(nd, st, sep)}]},
                "format": {"backgroundColor": PURPLE_BG,
                           "textFormat": {"foregroundColor": PURPLE_TEXT, "bold": True}},
            },
        }}})
    return reqs


def ensure_far_step_color(sh: Sheet, tabs: list, gids: dict) -> int:
    """Один раз на вкладку: красная подсветка только за просрочку/пусто, фиолетовая — за шаг дальше 14 дней."""
    r = sh.s.get(f"{API}/{sh.id}", params={"fields": "sheets(properties.sheetId,conditionalFormats)"}, timeout=30)
    r.raise_for_status()
    rules_by_gid = {x["properties"]["sheetId"]: x.get("conditionalFormats", [])
                    for x in r.json().get("sheets", [])}
    reqs: list[dict] = []
    updated = 0
    sep = sh.sep()
    for t in tabs:
        gid = gids.get(t.name)
        if gid is None:
            continue
        tab_reqs = far_step_color_requests(t, gid, rules_by_gid.get(gid, []), sep)
        if tab_reqs:
            reqs += tab_reqs
            updated += 1
    if reqs:
        sh.batch(reqs)
    return updated


def ensure_pause_status(sh: Sheet, tabs: list, gids: dict) -> int:
    """Один раз на вкладку: статус «Лид на паузе», если его правила ещё нет."""
    r = sh.s.get(f"{API}/{sh.id}", params={"fields": "sheets(properties.sheetId,conditionalFormats.booleanRule.condition)"},
                 timeout=30)
    r.raise_for_status()
    has = {x["properties"]["sheetId"] for x in r.json().get("sheets", [])
           if "пауз" in str(x.get("conditionalFormats", "")).lower()}
    reqs = []
    for t in tabs:
        gid = gids.get(t.name)
        if gid is not None and gid not in has:
            reqs += pause_status_requests(t, gid, sh.sep())
    sh.batch(reqs)
    return len(reqs) // 2


def ensure_event_status(sh: Sheet, tabs: list, gids: dict) -> int:
    """Один раз на вкладку: добавляет статус «Событие (не клиент)», если его правила ещё нет."""
    r = sh.s.get(f"{API}/{sh.id}", params={"fields": "sheets(properties.sheetId,conditionalFormats.booleanRule.condition)"},
                 timeout=30)
    r.raise_for_status()
    has = {x["properties"]["sheetId"] for x in r.json().get("sheets", [])
           if "событие" in str(x.get("conditionalFormats", "")).lower()}
    reqs = []
    for t in tabs:
        gid = gids.get(t.name)
        if gid is not None and gid not in has:
            reqs += event_status_requests(t, gid, sh.sep())
    sh.batch(reqs)
    return len(reqs) // 2


FILTER_VIEW = "Без отказов"
WORK_VIEW = "В работе"        # без отказов и без тех, у кого в истории ещё нет ни одного касания


def _work_formula(tab, first: int, sep: str) -> str:
    """Строка видна, если она пустая (туда вписывают нового клиента) или в ней есть 1-е касание."""
    from .workbook import COL_NAME, FIRST_ROW, col_letter
    b, p = col_letter(COL_NAME), col_letter(first)
    return f'=OR(${b}{FIRST_ROW}=""{sep}${p}{FIRST_ROW}<>"")'


def filter_view_request(tab, gid: int, title: str = FILTER_VIEW, sep: str = ",") -> dict | None:
    """Готовые режимы фильтрации. «Без отказов» скрывает клиентов со статусом «Отказ…»;
    «В работе» — ещё и тех, с кем не было ни одного касания (пустая «Дата 1-го касания»),
    но пустые строки оставляет: в них вписывают новых клиентов, не выходя из режима.
    Обычный фильтр партнёр поставить не может — заголовки защищены; режим фильтрации
    видит только тот, кто его включил, и чужой взгляд на вкладку не меняет."""
    from .workbook import CLIENT_ROWS, HEADER_ROW
    if tab.status_col is None:
        return None
    specs = [{"columnIndex": tab.status_col, "filterCriteria": {"condition": {
        "type": "TEXT_NOT_CONTAINS", "values": [{"userEnteredValue": "отказ"}]}}}]
    last = max(c for c in (tab.status_col, tab.desc_col, tab.purchases_col) if c is not None)
    if title == WORK_VIEW:
        first = min(tab.touch_cols, key=lambda t: t[0])[1] if tab.touch_cols else None
        if first is None:
            return None
        specs.append({"columnIndex": first, "filterCriteria": {"condition": {
            "type": "CUSTOM_FORMULA", "values": [{"userEnteredValue": _work_formula(tab, first, sep)}]}}})
        last = max(last, first)
    return {"addFilterView": {"filter": {
        "title": title,
        "range": {"sheetId": gid, "startRowIndex": HEADER_ROW - 1, "endRowIndex": tab.client_end,
                  "startColumnIndex": 0, "endColumnIndex": last + 1},
        "filterSpecs": specs}}}


def filter_view_upgrades(tab, gid: int, views: list[dict], sep: str) -> list[dict]:
    """Старый «В работе» (NOT_BLANK по 1-му касанию) прятал и пустые строки — меняем условие на новое."""
    want = filter_view_request(tab, gid, WORK_VIEW, sep)
    if not want:
        return []
    specs = want["addFilterView"]["filter"]["filterSpecs"]
    out = []
    for v in views:
        if v.get("title") != WORK_VIEW:
            continue
        types = [(s.get("filterCriteria") or {}).get("condition", {}).get("type") for s in v.get("filterSpecs", [])]
        if "CUSTOM_FORMULA" not in types:
            out.append({"updateFilterView": {"filter": {"filterViewId": v["filterViewId"], "filterSpecs": specs},
                                             "fields": "filterSpecs"}})
    return out


def ensure_filter_views(sh: Sheet, tabs: list, gids: dict) -> int:
    """На каждой вкладке партнёра есть режимы «Без отказов» и «В работе» (и у новых вкладок тоже)."""
    r = sh.s.get(f"{API}/{sh.id}", params={
        "fields": "sheets(properties.sheetId,filterViews(filterViewId,title,filterSpecs))"}, timeout=30)
    r.raise_for_status()
    views = {x["properties"]["sheetId"]: x.get("filterViews", []) for x in r.json().get("sheets", [])}
    sep = sh.sep()
    reqs = []
    for t in tabs:
        gid = gids.get(t.name)
        if gid is None:
            continue
        have = {v.get("title") for v in views.get(gid, [])}
        reqs += [q for title in (FILTER_VIEW, WORK_VIEW)
                 if title not in have and (q := filter_view_request(t, gid, title, sep))]
        reqs += filter_view_upgrades(t, gid, views.get(gid, []), sep)
    sh.batch(reqs)
    return len(reqs)


def missing_step_updates(tab, today: date) -> list[dict]:
    """Страховка к скрипту истории: текущий «Следующий шаг», которого нет в истории касаний.
    Правила те же, что у скрипта: шаг с той же датой уже есть — ничего; последнее касание
    в будущем — это перенос встречи, правим его; иначе — новое касание в первую свободную тройку."""
    out = []
    slots = sorted(tab.touch_cols, key=lambda t: t[1])
    if not slots or len(slots[0]) < 4:
        return out
    for c in tab.clients:
        if not c.next_date:
            continue
        filled = sorted((t for t in c.touches if t.raw or t.fmt), key=lambda t: t.n)
        last = filled[-1] if filled else None
        if any(t.when == c.next_date for t in c.touches):
            continue
        if last and last.when and last.when > today:
            slot = next((s for s in slots if s[0] == last.n), None)
        else:
            nxt = (last.n + 1) if last else slots[0][0]
            slot = next((s for s in slots if s[0] == nxt), None)
        if slot is None or slot[3] is None:
            continue                  # колонки касаний закончились — бот добавит новые, допишем потом
        stage = (c.stage or "").strip()
        what = (c.next_what or "").strip()
        fmt = what + ((" " if what else "") + f"({stage.lower()})" if stage else "")
        rng = f"'{tab.name}'!{col_letter(slot[1])}{c.row}:{col_letter(slot[3])}{c.row}"
        out.append({"range": rng, "values": [[f"{c.next_date:%d.%m.%Y}", fmt,
                                              "" if c.minutes is None else c.minutes]]})
    return out


def backfill_history(sh: Sheet, tabs: list, today: date) -> int:
    data = [d for t in tabs for d in missing_step_updates(t, today)]
    if data:
        r = sh.s.post(f"{API}/{sh.id}/values:batchUpdate",
                      json={"valueInputOption": "USER_ENTERED", "data": data}, timeout=60)
        r.raise_for_status()
        log.info("История касаний: дописано %d шагов, которых не было", len(data))
    return len(data)


def fix_touch_columns(sh: Sheet, tab, gid: int) -> None:
    """Один раз на вкладку: проверки и формат колонок истории расставляются заново."""
    if tab.touch_cols:
        sh.batch(touch_column_requests(gid, tab.touch_cols, tab.client_end))


def _text_row(gid: int, row: int, col: int, texts: list) -> dict:
    """updateCells: строка значений; строки, начинающиеся с «=», уходят формулами
    (formulaValue разбирается в локали таблицы — для ru_RU разделитель «;»)."""
    def val(x):
        if x is None or x == "":
            return {}
        if isinstance(x, (int, float)):
            return {"userEnteredValue": {"numberValue": x}}
        if str(x).startswith("="):
            return {"userEnteredValue": {"formulaValue": x}}
        return {"userEnteredValue": {"stringValue": str(x)}}
    return {"updateCells": {"rows": [{"values": [val(x) for x in texts]}], "fields": "userEnteredValue",
                            "start": {"sheetId": gid, "rowIndex": row, "columnIndex": col}}}


def month_repair_requests(tab, gid: int, today: date, sep: str, protected: list[dict],
                          width: int) -> list[dict]:
    """Собирает «Мой месяц» обратно, если в блок попала чужая колонка: подписи, цели и результаты
    встают подряд от подписи блока, лишние ячейки справа очищаются, шапка защищается заново."""
    from .workbook import header_protection_ranges, month_cats
    c0 = tab.month_col
    big = tab.month_big
    n = len(month_cats(big))
    vals = month_block_values(today, sep, tab.goals, tab.results, c0, big)
    reqs = [_text_row(gid, r, c0, row) for r, row in enumerate(vals)]
    reqs += month_block_requests(gid, big)
    extra0, extra1 = c0 + n + 2, max(tab.month_end, c0 + n + 2)
    if extra1 > extra0:              # хвост старого блока справа — пустой и без заливки
        reqs.append({"updateCells": {"range": {"sheetId": gid, "startRowIndex": 0, "endRowIndex": 3,
                                               "startColumnIndex": extra0, "endColumnIndex": extra1},
                                     "fields": "userEnteredValue,userEnteredFormat.backgroundColor"}})
    for c in range(c0 + 1, c0 + n + 2):   # узкие колонки (минуты) под подписями блока — пошире
        reqs.append({"updateDimensionProperties": {"range": {"sheetId": gid, "dimension": "COLUMNS",
                                                             "startIndex": c, "endIndex": c + 1},
                                                   "properties": {"pixelSize": 100}, "fields": "pixelSize"}})
    editors = None
    for pr in protected:
        rg = pr.get("range", {})
        if pr.get("description") == "bot:заголовки" and rg.get("startRowIndex", 0) < 4 \
                and rg.get("endRowIndex", 99) <= 4:
            reqs.append({"deleteProtectedRange": {"protectedRangeId": pr["protectedRangeId"]}})
            editors = editors or pr.get("editors")
    if editors:
        reqs += [{"addProtectedRange": {"protectedRange": {
            "range": part, "description": "bot:заголовки", "warningOnly": False, "editors": editors}}}
            for part in header_protection_ranges(gid, width, big)]
    return reqs


def repair_month_block(sh: Sheet, tab, gid: int, today: date) -> bool:
    if tab.month_col is None or tab.month_ok:
        return False
    from .workbook import PLAN_HEADERS
    r = sh.s.get(f"{API}/{sh.id}", params={"fields": "sheets(properties.sheetId,protectedRanges)"}, timeout=30)
    r.raise_for_status()
    protected = next((x.get("protectedRanges", []) for x in r.json().get("sheets", [])
                      if x["properties"]["sheetId"] == gid), [])
    width = (tab.plan_col or 0) + len(PLAN_HEADERS)
    sh.batch(month_repair_requests(tab, gid, today, sh.sep(), protected, width))
    log.info("Вкладка «%s»: блок «Мой месяц» собран заново", tab.name)
    return True


def stage_criteria_updates(tab, formulas: list[list]) -> list[dict]:
    """Формулы факта со старым условием «(этап)» в скобках → условие по слову этапа.
    formulas — блок факта (6 колонок) с FORMULA-рендером, с FIRST_ROW."""
    from .workbook import FIRST_ROW, OLD_STAGE_CRITERIA, P_FACT
    out = []
    for i, row in enumerate(formulas):
        for j, v in enumerate(row):
            if not (isinstance(v, str) and v.startswith("=")):
                continue
            new = v
            for old, repl in OLD_STAGE_CRITERIA.items():
                new = new.replace(old, repl)
            if new != v:
                out.append({"range": f"'{tab.name}'!{col_letter(tab.plan_col + P_FACT + j)}{FIRST_ROW + i}",
                            "values": [[new]]})
    return out


def refresh_stage_criteria(sh: Sheet, tab) -> int:
    """Один раз на вкладку: переписывает условия этапа в формулах факта. Возвращает число ячеек."""
    from .workbook import CLIENT_ROWS, FIRST_ROW, HEADER_ROW, P_FACT
    if tab.plan_col is None or tab.time_col is None:
        return 0
    c0, c1 = col_letter(tab.plan_col + P_FACT), col_letter(tab.plan_col + P_FACT + 5)
    rng = f"'{tab.name}'!{c0}{FIRST_ROW}:{c1}{HEADER_ROW + CLIENT_ROWS}"
    r = sh.s.get(f"{API}/{sh.id}/values/{quote(rng)}", params={"valueRenderOption": "FORMULA"}, timeout=30)
    r.raise_for_status()
    data = stage_criteria_updates(tab, r.json().get("values", []))
    if data:
        r = sh.s.post(f"{API}/{sh.id}/values:batchUpdate",
                      json={"valueInputOption": "USER_ENTERED", "data": data}, timeout=60)
        r.raise_for_status()
        log.info("Вкладка «%s»: этап в формулах факта узнаётся по слову (%d ячеек)", tab.name, len(data))
    return len(data)


def needs_contact(tab) -> bool:
    """Вкладка с временем и этапом, но ещё без «Контакт (по желанию)» после имени."""
    return tab.time_col is not None and tab.contact_col is None and tab.next_what_col == 4 \
        and tab.plan_col is not None


def contact_upgrade_requests(tab, gid: int, toc_gid: int | None = None,
                             guide_gid: int | None = None) -> list[dict]:
    """Одним batchUpdate: колонка «Контакт (по желанию)» сразу после имени клиента.
    Всё правее (шаг, история, «Мой месяц», часы, формулы, защита, подсветка) сдвигается целиком."""
    from .workbook import COL_CONTACT, CONTACT_HEADER, HEADER_ROW, contact_requests
    reqs = [{"insertDimension": {"range": {"sheetId": gid, "dimension": "COLUMNS",
                                           "startIndex": COL_CONTACT, "endIndex": COL_CONTACT + 1},
                                 "inheritFromBefore": False}},
            _text_row(gid, HEADER_ROW - 1, COL_CONTACT, [CONTACT_HEADER])]
    reqs += contact_requests(gid)
    reqs += partner_links(gid, tab.plan_col + 1, toc_gid, guide_gid)
    return reqs


def upgrade_contact(sh: Sheet, tab, gid: int) -> bool:
    if not needs_contact(tab):
        return False
    tabs = sh.tabs()
    sh.batch(contact_upgrade_requests(tab, gid, tabs.get(TOC), tabs.get(GUIDE_TAB)))
    log.info("Вкладка «%s»: добавлена колонка «Контакт (по желанию)»", tab.name)
    return True


def add_month_block(sh: Sheet, tab, gid: int, today: date) -> None:
    """Существующей вкладке: блок «Мой месяц», новый список статусов, цели открыты для правки."""
    from .workbook import COL_STATUS, FIRST_ROW, HEADER_ROW, CLIENT_ROWS
    sh.put(f"'{tab.name}'!{col_letter(MONTH_COL)}1", month_block_values(today, sh.sep()))
    sh.put(f"'{tab.name}'!A2", [["Следующий шаг сам попадает в историю. Красный — нет шага на 7 дней."]], raw=True)
    reqs = month_block_requests(gid) + [{"setDataValidation": {"range": {
        "sheetId": gid, "startRowIndex": FIRST_ROW - 1, "endRowIndex": HEADER_ROW + CLIENT_ROWS,
        "startColumnIndex": COL_STATUS, "endColumnIndex": COL_STATUS + 1}, "rule": {
        "condition": {"type": "ONE_OF_LIST", "values": [{"userEnteredValue": x} for x in STATUSES]},
        "showCustomUi": True, "strict": False}}}]
    from .workbook import header_protection_ranges
    r = sh.s.get(f"{API}/{sh.id}", params={"fields": "sheets(properties.sheetId,protectedRanges(protectedRangeId,description,range,editors))"},
                 timeout=30)
    r.raise_for_status()
    for x in r.json().get("sheets", []):
        if x["properties"]["sheetId"] != gid:
            continue
        for pr in x.get("protectedRanges", []):
            rg = pr["range"]
            if pr.get("description") == "bot:заголовки" and rg.get("startRowIndex", 0) == 0 \
                    and rg.get("endRowIndex") == HEADER_ROW:      # сплошная защита шапки — режем вокруг целей
                width = rg.get("endColumnIndex")
                reqs.append({"deleteProtectedRange": {"protectedRangeId": pr["protectedRangeId"]}})
                for part in header_protection_ranges(gid, width):
                    reqs.append({"addProtectedRange": {"protectedRange": {
                        "range": part, "description": "bot:заголовки", "warningOnly": False,
                        "editors": pr.get("editors", {})}}})
    sh.batch(reqs)


def guide_is_current(sh: Sheet, sandbox: bool = False) -> bool:
    """Текст «Инструкции» в таблице совпадает с текстом в коде."""
    if GUIDE_TAB not in sh.tabs():
        return False
    have = [r[0] if r else "" for r in sh.get_values(f"'{GUIDE_TAB}'!A1:A{len(GUIDE) + 5}")]
    want = [r[0] for r in guide_values(sandbox)]
    return have[:len(want)] == want and not any(have[len(want):])


def rewrite_guide(sh: Sheet, sandbox: bool = False) -> int:
    """Обновляет текст «Инструкции» на месте: лист не пересоздаётся, ссылки на него живы."""
    tabs = sh.tabs()
    if GUIDE_TAB not in tabs:
        ensure_toc_tab(sh, tabs)
        gid = sh.add_tab(GUIDE_TAB, index=1, rows=len(GUIDE) + 5, cols=2)
    else:
        gid = tabs[GUIDE_TAB]
        sh.batch([{"updateSheetProperties": {"properties": {"sheetId": gid, "gridProperties": {
            "rowCount": len(GUIDE) + 5, "columnCount": 2}}, "fields": "gridProperties(rowCount,columnCount)"}}])
        sh.clear(f"'{GUIDE_TAB}'!A1:B{len(GUIDE) + 5}")
    sh.put(f"'{GUIDE_TAB}'!A1", guide_values(sandbox), raw=True)
    reqs = guide_requests(gid)
    if TOC in sh.tabs():
        reqs.append(link_cell(gid, 0, 1, [("← Оглавление", f"#gid={sh.tabs()[TOC]}")]))
    sh.batch(reqs)
    return gid


def bot_guide_is_current(sh: Sheet) -> bool:
    """Текст «Инструкция-бот» в таблице совпадает с текстом в коде."""
    if BOT_GUIDE_TAB not in sh.tabs():
        return False
    have = [r[0] if r else "" for r in sh.get_values(f"'{BOT_GUIDE_TAB}'!A1:A{len(BOT_GUIDE) + 5}")]
    want = [r[0] for r in bot_guide_values()]
    return have[:len(want)] == want and not any(have[len(want):])


def rewrite_bot_guide(sh: Sheet) -> int:
    """Создаёт или обновляет лист «Инструкция-бот» без пересоздания существующего листа."""
    tabs = sh.tabs()
    if BOT_GUIDE_TAB not in tabs:
        ensure_toc_tab(sh, tabs)
        gid = sh.add_tab(BOT_GUIDE_TAB, index=2, rows=len(BOT_GUIDE) + 5, cols=2)
    else:
        gid = tabs[BOT_GUIDE_TAB]
        sh.batch([{"updateSheetProperties": {"properties": {"sheetId": gid, "gridProperties": {
            "rowCount": len(BOT_GUIDE) + 5, "columnCount": 2}}, "fields": "gridProperties(rowCount,columnCount)"}}])
        sh.clear(f"'{BOT_GUIDE_TAB}'!A1:B{len(BOT_GUIDE) + 5}")
    sh.put(f"'{BOT_GUIDE_TAB}'!A1", bot_guide_values(), raw=True)
    reqs = bot_guide_requests(gid)
    if TOC in sh.tabs():
        reqs.append(link_cell(gid, 0, 1, [("← Оглавление", f"#gid={sh.tabs()[TOC]}")]))
    sh.batch(reqs)
    return gid


# ---------- режимы и архив ----------

_TITLES: dict[tuple[str, str], str] = {}     # (таблица, вкладка) → заголовок, уже записанный в A1


def mode_column_requests(gid: int, col: int) -> list[dict]:
    from .modes import MODES
    return [
        _text_row(gid, 0, col, ["Режим (из таблицы планирования; «Архив» — вручную)"]),
        {"setDataValidation": {"range": {"sheetId": gid, "startRowIndex": 1, "endRowIndex": 300,
                                         "startColumnIndex": col, "endColumnIndex": col + 1},
                               "rule": {"condition": {"type": "ONE_OF_LIST",
                                                      "values": [{"userEnteredValue": m} for m in MODES]},
                                        "showCustomUi": True, "strict": False}}},
        {"updateDimensionProperties": {"range": {"sheetId": gid, "dimension": "COLUMNS",
                                                 "startIndex": col, "endIndex": col + 1},
                                       "properties": {"pixelSize": 190}, "fields": "pixelSize"}},
    ]


def sync_modes(sh: Sheet, directory: Directory, plan_values: list[list] | None, tabs: dict[str, int]) -> list[str]:
    """Режимы из таблицы планирования → колонка «Режим» листа «Партнёры» и заголовки вкладок;
    «Архив» → вкладка прячется. Возвращает, что поменялось (для журнала)."""
    from .modes import MODE_HEADER, archive_requests, mode_updates, parse_plan, tab_title
    from .workbook import col_letter
    done = []
    rows = sh.get_values(f"'{PARTNERS}'!A1:Z300")
    head = [str(c).strip().lower() for c in (rows[0] if rows else [])]
    c_mode = next((i for i, h in enumerate(head) if h.startswith(MODE_HEADER.lower())), None)
    if c_mode is None and PARTNERS in tabs and plan_values:     # колонку заводим, когда подключено планирование
        c_mode = max(len(head), 5)
        sh.batch(mode_column_requests(tabs[PARTNERS], c_mode))
        done.append("колонка «Режим» на листе «Партнёры»")
    if plan_values and c_mode is not None:
        want = mode_updates(directory.partners, parse_plan(plan_values))
        data = []
        for i, r in enumerate(rows[1:], 2):
            name = str(r[0]).strip() if r else ""
            if name in want:
                data.append({"range": f"'{PARTNERS}'!{col_letter(c_mode)}{i}", "values": [[want[name]]]})
                next(p for p in directory.partners if p.name == name).mode = want[name]
        if data:
            r = sh.s.post(f"{API}/{sh.id}/values:batchUpdate",
                          json={"valueInputOption": "RAW", "data": data}, timeout=60)
            r.raise_for_status()
            done.append(f"режимы: {', '.join(f'{k} → {v}' for k, v in want.items())}")
    reqs = archive_requests(directory.partners, tabs)
    if reqs:
        sh.batch(reqs)
        done.append(f"архив: {len(reqs)} вкладок")
        tabs.update(sh.tabs())
    titles = []
    for p in directory.partners:
        if p.archived or p.name not in tabs:
            continue
        t = tab_title(p.name, p.mode)
        if _TITLES.get((sh.id, p.name)) != t:
            titles.append({"range": f"'{p.name}'!A1", "values": [[t]]})
            _TITLES[(sh.id, p.name)] = t
    if titles:
        r = sh.s.post(f"{API}/{sh.id}/values:batchUpdate",
                      json={"valueInputOption": "RAW", "data": titles}, timeout=60)
        r.raise_for_status()
    return done
