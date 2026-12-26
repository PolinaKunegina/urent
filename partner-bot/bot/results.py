"""Результаты месяца для блока «Мой месяц» на вкладке партнёра: касания из истории, продажи из кассы.

Смена статуса клиента (оплатил 95, купил книгу) тоже запоминается, но в блок идёт, только если
таблица «Деньги» не подключена: план по продажам закрывает оплата, а не отметка.

В первый раз бот только запоминает статусы (то, что было до запуска, не засчитывается).
Цель и план сведены в обе стороны. Есть планы недель: цель месяца это их сумма. Партнёр вписал
свою цель месяца: бот делит её остаток на оставшиеся недели, это план недели, пока своего нет.
Первого числа цели прошлого месяца уходят в архив бота.
"""
from __future__ import annotations

import json
import logging
from datetime import date, timedelta

from .store import Store
from .funnel import month_goals, step_of, week_plan_from_goal
from .funnel import STEP_TITLES
from .workbook import (BIG_CAT, MONTHS_NOM, RESULT_CATS, SALE_CATS, PartnerTab, col_letter, month_cats,
                       month_result_row, new_leads_in_month, result_cats)

log = logging.getLogger(__name__)


def track(store: Store, book: str, tabs: list[PartnerTab], today: date) -> list[tuple]:
    """Находит новые результаты. Возвращает [(вкладка, клиент, категория, день)]."""
    prev = store.seen_statuses(book)
    first_run = not prev
    seen, new = {}, []
    for t in tabs:
        for c in t.clients:
            key = (t.name, c.name)
            seen[key] = c.status or ""
            if first_run or key not in prev:
                continue          # статус на момент запуска или нового клиента — не результат
            for cat in sorted(result_cats(c.status) - result_cats(prev[key])):
                new.append((t.name, c.name, cat, today.isoformat()))
    # новый клиент, сразу записанный с оплатой, — тоже результат (кроме самого первого запуска)
    if not first_run:
        for t in tabs:
            for c in t.clients:
                if (t.name, c.name) not in prev:
                    new += [(t.name, c.name, cat, today.isoformat()) for cat in sorted(result_cats(c.status))]
    # Один раз в месяц на таблицу: оплаты, которые уже стояли в статусах, засчитываем в текущий
    # месяц, если у клиента есть касание в этом месяце (значит, оплата случилась в нём).
    flag = f"results_backfill:{book}:{today:%Y-%m}"
    if not store.get_setting(flag):
        month = today.strftime("%Y-%m")
        for t in tabs:
            for c in t.clients:
                if not any(x.when and x.when.strftime("%Y-%m") == month and x.when <= today for x in c.touches):
                    continue
                for cat in sorted(result_cats(c.status)):
                    item = (t.name, c.name, cat, today.isoformat())
                    if item not in new and not store.has_result(book, t.name, c.name, cat, month):
                        new.append(item)
        store.set_setting(flag, "done")
    store.add_results(book, new)
    store.save_statuses(book, seen)
    return new


def cash_counts(money_items: list[list], tabs: list[PartnerTab], today: date) -> dict[tuple[str, str], int]:
    """Продажи месяца по шагам воронки: {(вкладка, шаг): штук}. Только оплаты из кассы."""
    from .partner_tree import _aggregate_sales
    out: dict[tuple[str, str], int] = {}
    for t in tabs:
        lines, _, _ = _aggregate_sales(money_items[1:], {t.name.lower()}, today.replace(day=1), today)
        for ln in lines:
            step = step_of(ln.product, ln.unit_price)
            if step:
                out[(t.name, step)] = out.get((t.name, step), 0) + ln.count
    return out


def planned_fact(tab: PartnerTab, plans: list[dict], today: date, money_items: list[list] | None) -> dict[str, int]:
    """Факт только за недели, на которые партнёр сдал план (по сегодня): тот же период, что у цели.
    Продажи считаются, когда касса прочитана; иначе ключей продаж в ответе нет."""
    from .partner_tree import _aggregate_sales, count_touches
    out = {"leads": 0, "rep": 0}
    if money_items:
        out.update({k: 0 for k in SALE_CATS})
    for p in plans:
        a, b = date.fromisoformat(p["week_start"]), min(date.fromisoformat(p["week_end"]), today)
        if a > b:
            continue
        first, rep = count_touches(tab, a, b)
        out["leads"] += first
        out["rep"] += rep
        if money_items:
            for ln in _aggregate_sales(money_items[1:], {tab.name.lower()}, a, b)[0]:
                step = step_of(ln.product, ln.unit_price)
                if step:
                    out[step] += ln.count
    return out


def week_plans(store: Store, books: list, start: date, end: date, money_items: list[list] | None) -> dict[str, dict]:
    """Планы недели всех партнёров: сданный через /plan главный; у кого его нет, но в блоке «Мой месяц»
    стоит своя цель, план недели считается из неё: остаток цели на оставшиеся недели месяца.
    books: [(id таблицы, вкладки)]. Неделя относится к месяцу, в котором началась."""
    from .partner_tree import _aggregate_sales, count_touches
    plans = {p["partner"]: p for p in store.get_weekly_plans(start.isoformat())}
    first = start.replace(day=1)
    weeks_left = sum(1 for i in range(0, 35, 7) if (start + timedelta(days=i)).month == start.month)
    for book, tabs in books:
        manual_all = json.loads(store.get_setting(f"manual_goals:{book}:{start:%Y-%m}") or "{}")
        for t in tabs:
            goals = manual_all.get(t.name)
            if t.name in plans or not goals:
                continue
            done: dict[str, int] = {}
            if start > first:
                done["leads"], done["rep"] = count_touches(t, first, start - timedelta(days=1))
                for ln in _aggregate_sales((money_items or [])[1:], {t.name.lower()}, first,
                                           start - timedelta(days=1))[0]:
                    step = step_of(ln.product, ln.unit_price)
                    if step:
                        done[step] = done.get(step, 0) + ln.count
            plans[t.name] = {**week_plan_from_goal(goals, done, weeks_left), "partner": t.name,
                             "week_start": start.isoformat(), "week_end": end.isoformat(), "updated_at": ""}
    return plans


def write_month(sheet, store: Store, book: str, tabs: list[PartnerTab], today: date,
                money_items: list[list] | None = None, cash: list | None = None) -> None:
    """Переносит счётчики в блок «Мой месяц»; в новом месяце архивирует и очищает цели.

    money_items: строки кассы с заголовком. None: «Деньги» не подключены, продажи берём из статусов.
    Пустой список: касса сейчас не прочиталась, цифры продаж на вкладках остаются прежними.
    cash: строки кассы, из них справа от блока пишем отмены, по которым деньги ещё не вернули."""
    month = today.strftime("%Y-%m")
    last = store.get_setting(f"goals_month:{book}")
    rollover = last is not None and last != month
    if rollover:
        store.archive_goals(book, last, [(t.name, k, t.goals.get(k, 0), t.results.get(k, 0))
                                         for t in tabs for k, _, _ in RESULT_CATS])
    from .partner_tree import count_touches, waiting_line
    if money_items is None:
        counts = store.month_results(book, month)
    elif money_items:
        counts = cash_counts(money_items, tabs, today)
    else:
        counts = {} if rollover else {(t.name, k): t.results.get(k, 0) for t in tabs for k in SALE_CATS}
    for t in tabs:
        counts[(t.name, "leads")] = new_leads_in_month(t, today)
        counts[(t.name, "rep")] = count_touches(t, today.replace(day=1), today)[1]
    by_tab: dict[str, list[dict]] = {}
    for p in store.month_plans(month):
        by_tab.setdefault(p["partner"], []).append(p)
    auto_all = json.loads(store.get_setting(f"auto_goals:{book}:{month}") or "{}")
    manual_all = json.loads(store.get_setting(f"manual_goals:{book}:{month}") or "{}")
    data = []
    shown: dict[str, dict] = {}
    notes = json.loads(store.get_setting(f"waiting_notes:{book}") or "{}")     # вкладка → ячейка с нашей пометкой
    sep = sheet.sep()
    for t in tabs:
        if t.month_col is None or not t.month_ok:     # блок ещё не собран под новые подписи: это сделает sync
            continue
        c0 = t.month_col
        n = len(month_cats(t.month_big))
        weekly = {k: v for k, v in month_goals(by_tab.get(t.name, [])).items() if v}
        on_sheet = {} if rollover else {k: int(v) for k, v in t.goals.items() if v}
        # своя цель: в ячейке не то, что бот писал сам, и не сумма планов недель
        manual = {k: v for k, v in on_sheet.items() if v != auto_all.get(t.name, {}).get(k) and v != weekly.get(k)}
        goals = {**weekly, **manual}
        auto_all[t.name] = {k: v for k, v in weekly.items() if k not in manual}
        manual_all[t.name] = manual
        whole = {k: counts.get((t.name, k), 0) for k, _, _ in RESULT_CATS}
        fact = dict(whole)
        if t.name in by_tab:         # цель из планов недель: факт за те же недели; своя цель месяца: за весь месяц
            planned = planned_fact(t, by_tab[t.name], today, money_items)
            fact.update({k: v for k, v in planned.items() if k not in manual})
        cash_ok = bool(money_items) or money_items is None
        shown[t.name] = fact
        data.append({"range": f"'{t.name}'!{col_letter(c0 + 1)}2:{col_letter(c0 + n)}2",
                     "values": [[goals.get(k) or "" for k, _, _ in month_cats(t.month_big)]]})
        t.goals = goals
        if (counts.get((t.name, BIG_CAT)) or goals.get(BIG_CAT)) and not t.month_big:
            # первая продажа или план пакета от 280: подпись справа от блока, по ней sync соберёт блок с новой колонкой
            data.append({"range": f"'{t.name}'!{col_letter(c0 + n + 2)}1", "values": [[STEP_TITLES[BIG_CAT]]]})
        data.append({"range": f"'{t.name}'!{col_letter(c0)}1",
                     "values": [[f"Мой месяц: {MONTHS_NOM[today.month - 1]}"]]})
        brackets = {k: v for k, v in whole.items() if cash_ok or k not in SALE_CATS}
        data.append({"range": f"'{t.name}'!{col_letter(c0 + 1)}3:{col_letter(c0 + 1 + n)}3",
                     "values": [month_result_row(fact, c0, sep, t.month_big, brackets)]})
        if money_items:              # касса прочитана: пометка появляется с отменой и уходит после возврата
            col = c0 + n + 2
            text = "; ".join(waiting_line(c) for c in cash or [] if c.waiting and c.partner == t.name)
            old = notes.pop(t.name, None)
            if old is not None and (old != col or not text) and old >= col:     # левее уже сам блок
                data.append({"range": f"'{t.name}'!{col_letter(old)}3", "values": [[""]]})
            if text:
                notes[t.name] = col
                data.append({"range": f"'{t.name}'!{col_letter(col)}3", "values": [[f"Отмена. {text}"]]})
    store.set_setting(f"waiting_notes:{book}", json.dumps(notes, ensure_ascii=False))
    store.set_setting(f"auto_goals:{book}:{month}", json.dumps(auto_all, ensure_ascii=False))
    store.set_setting(f"manual_goals:{book}:{month}", json.dumps(manual_all, ensure_ascii=False))
    if data:
        r = sheet.s.post(f"https://sheets.googleapis.com/v4/spreadsheets/{sheet.id}/values:batchUpdate",
                         json={"valueInputOption": "USER_ENTERED", "data": data}, timeout=60)
        r.raise_for_status()
    store.set_setting(f"goals_month:{book}", month)
    for t in tabs:                   # чтобы отчёты сразу видели свежие цифры
        t.results = shown.get(t.name) or {k: counts.get((t.name, k), 0) for k, _, _ in RESULT_CATS}
        if rollover and t.name not in shown:
            t.goals = {}
