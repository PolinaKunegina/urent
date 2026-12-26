"""Отчётная неделя Сб-Пт, первые/повторные касания, кликабельные ссылки на ячейки,
дерево сети партнёров (по колонке «Наставник») и сводки по обороту.
"""
from __future__ import annotations

import html
import re
from collections import defaultdict, deque
from dataclasses import dataclass, field
from datetime import date, timedelta

from .funnel import is_fee
from .funnel import (BIG, FIRST, KLU, LICENSE, PROF, REPEAT, STEP_TITLES, TOTAL, percent, sales_by_step,
                     title_of)
from .money import MATCHED, WAITING, WHY_NO_PAYMENT, Cash, _day, _num
from .network import HORIZON, PartnerStats, _hours_line, _next_touch, h
from .workbook import (CLOSED_RE, COL_NEXT_DATE, EXCLUDED_RE, PROCESSES, RESULT_CATS, STAGE_MATCH, PartnerTab,
                       col_letter)


def _e(s: str) -> str:
    return html.escape(str(s or ""), quote=False)


def fmt_rub(amount: float) -> str:
    n = round(amount or 0)
    return f"{n:,}".replace(",", " ") + " ₽"


# ---------- неделя с субботы по пятницу ----------

def sat_fri_week(d: date) -> tuple[date, date]:
    """Отчётная неделя Сб-Пт, в которую попадает дата d."""
    days_since_sat = (d.weekday() - 5) % 7
    start = d - timedelta(days=days_since_sat)
    return start, start + timedelta(days=6)


def prev_sat_fri_week(d: date) -> tuple[date, date]:
    """Прошлая отчётная неделя Сб-Пт перед неделей, в которой находится d."""
    start, _ = sat_fri_week(d)
    prev_end = start - timedelta(days=1)
    return prev_end - timedelta(days=6), prev_end


def next_sat_fri_week(d: date) -> tuple[date, date]:
    """Следующая отчётная неделя Сб-Пт после недели, в которой находится d."""
    _, end = sat_fri_week(d)
    nxt_start = end + timedelta(days=1)
    return nxt_start, nxt_start + timedelta(days=6)


def period_hours(tab: PartnerTab | None, start: date, end: date) -> dict[str, float]:
    """Сумма факта часов по процессам ровно за [start, end] из блока «Мои часы по дням»."""
    if not tab or not tab.days:
        return {}
    acc: dict[str, float] = {}
    for d, dp in tab.days.items():
        if start <= d <= end and dp.fact:
            for k, v in dp.fact.items():
                acc[k] = acc.get(k, 0.0) + v
    return acc


def week_label(start: date, end: date) -> str:
    return f"Сб {start:%d.%m} - Пт {end:%d.%m}"


# ---------- касания: первые, повторные, запланированные ----------

def count_touches(tab: PartnerTab, start: date, end: date) -> tuple[int, int]:
    """(первые касания с новыми лидами, повторные касания) за период [start, end].

    Первое касание = самая ранняя дата в истории касаний клиента.
    Все остальные записи в истории клиента (2-е и далее) = повторные касания.
    """
    ex = re.compile(EXCLUDED_RE, re.I)
    first_n, repeat_n = 0, 0
    for c in tab.clients:
        if c.status and ex.search(c.status):
            continue
        dated = sorted((t.when for t in c.touches if t.when))
        if not dated:
            continue
        first_day = dated[0]
        if start <= first_day <= end:
            first_n += 1
        for when in dated[1:]:
            if start <= when <= end:
                repeat_n += 1
    return first_n, repeat_n


def planned_repeat_touches(tab: PartnerTab, start: date, end: date) -> int:
    """Сколько повторных касаний запланировано на период [start, end] по датам следующих шагов."""
    ex, cl = re.compile(EXCLUDED_RE, re.I), re.compile(CLOSED_RE, re.I)
    n = 0
    for c in tab.clients:
        if c.status and (ex.search(c.status) or cl.search(c.status)):
            continue
        nt = _next_touch(c, start)
        if nt and start <= nt <= end:
            n += 1
    return n


# ---------- кликабельные ссылки на конкретные ячейки ----------

def cell_url(sheet_id: str, gid: int | None, col_idx: int, row: int) -> str:
    if not sheet_id or gid is None or row <= 0:
        return ""
    return f"https://docs.google.com/spreadsheets/d/{sheet_id}/edit#gid={gid}&range={col_letter(col_idx)}{row}"


def no_touch_links(tab: PartnerTab | None, leads: list, sheet_id: str, gid: int | None) -> list[tuple[str, str]]:
    col = tab.next_date_col if (tab and tab.next_date_col is not None) else COL_NEXT_DATE
    return [(l.name, cell_url(sheet_id, gid, col, l.row)) for l in leads]


# ---------- дерево сети по колонке «Наставник» ----------

def parse_mentors(partners_rows: list[list]) -> dict[str, str]:
    """Читает связки {партнёр: наставник} из листа «Партнёры» таблицы «Деньги»."""
    if not partners_rows:
        return {}
    head = [str(c or "").strip().lower() for c in partners_rows[0]]
    mentor_col = next((i for i, h in enumerate(head) if "наставник" in h), 7)
    out: dict[str, str] = {}
    for r in partners_rows[1:]:
        if not r or not str(r[0] or "").strip():
            continue
        name = str(r[0]).strip()
        mentor = str(r[mentor_col]).strip() if mentor_col < len(r) and r[mentor_col] is not None else ""
        if mentor and mentor.lower() != name.lower():
            out[name] = mentor
    return out


class PartnerTree:
    def __init__(self, mentors: dict[str, str] | None = None):
        self.mentors = dict(mentors or {})
        self._children: dict[str, list[str]] = defaultdict(list)
        self._canon: dict[str, str] = {}
        for partner, mentor in self.mentors.items():
            self._canon[partner.lower()] = partner
            self._canon.setdefault(mentor.lower(), mentor)
            self._children[mentor.lower()].append(partner)

    @classmethod
    def from_sheet_rows(cls, rows: list[list]) -> "PartnerTree":
        return cls(parse_mentors(rows))

    def downline(self, partner: str) -> list[str]:
        """Все партнёры ниже в сетке (все линии, защита от циклов)."""
        root = (partner or "").strip().lower()
        if not root:
            return []
        seen = {root}
        q = deque([root])
        result: list[str] = []
        while q:
            cur = q.popleft()
            for child in self._children.get(cur, []):
                ck = child.lower()
                if ck not in seen:
                    seen.add(ck)
                    result.append(child)
                    q.append(ck)
        return sorted(result)

    def has_network(self, partner: str) -> bool:
        return bool(self.downline(partner))


# ---------- оборот: личный и по сетке ----------

@dataclass
class SaleLine:
    product: str
    count: int
    unit_price: float
    total: float


@dataclass
class TurnoverSummary:
    partner: str
    personal_lines: list[SaleLine] = field(default_factory=list)
    personal_count: int = 0
    personal_total: float = 0.0
    has_network: bool = False
    network_lines: list[SaleLine] = field(default_factory=list)
    network_count: int = 0
    network_total: float = 0.0
    unmarked_cash: list[Cash] = field(default_factory=list)   # оплаты из кассы, не отмеченные в таблице
    waiting: list[Cash] = field(default_factory=list)         # отменённые записи: деньги ещё не вернули


def _aggregate_sales(rows: list[list], partners_set: set[str], start: date, end: date) -> tuple[list[SaleLine], int, float]:
    """rows: строки вида [date, partner, product, amount, ...] (без заголовка).
    Продукты воронки собираются под единым названием, как бы они ни звались в кассе."""
    by_prod: dict[str, list[float]] = defaultdict(list)
    total_amount = 0.0
    total_count = 0
    for r in rows:
        if len(r) < 4:
            continue
        day, partner, prod, amount = r[0], str(r[1] or "").strip(), str(r[2] or "").strip(), float(r[3] or 0)
        if not isinstance(day, date) or not (start <= day <= end):
            continue
        if partner.lower() not in partners_set:
            continue
        if is_fee(prod):
            continue
        by_prod[title_of(prod, amount) or "Без названия"].append(amount)
        total_count += 1
        total_amount += amount
    lines = []
    for prod, amounts in sorted(by_prod.items(), key=lambda kv: (-sum(kv[1]), kv[0])):
        cnt = len(amounts)
        tot = sum(amounts)
        lines.append(SaleLine(prod, cnt, tot / cnt if cnt else 0.0, tot))
    return lines, total_count, total_amount


def compute_turnover(partner: str, start: date, end: date, money_items: list[list],
                     tree: PartnerTree | None = None,
                     unmatched_cash: list[Cash] | None = None) -> TurnoverSummary:
    """Считает личный оборот и оборот сетки партнёра за [start, end].
    money_items: строки с заголовком из money_rows() (или из листа «_расчёт» / «Сделки»+«Касса»).
    """
    data = money_items[1:] if money_items and isinstance(money_items[0][0], str) else money_items
    p_lines, p_cnt, p_tot = _aggregate_sales(data, {partner.lower()}, start, end)
    down = tree.downline(partner) if tree else []
    n_lines, n_cnt, n_tot = _aggregate_sales(data, {x.lower() for x in down}, start, end) if down else ([], 0, 0.0)
    unmarked = [
        c for c in (unmatched_cash or [])
        if c.partner and c.partner.lower() == partner.lower()
        and start <= c.day <= end
        and c.check != MATCHED and not c.waiting
        and not is_fee(c.product or "") and not is_fee(c.item or "")
    ]
    return TurnoverSummary(
        partner=partner,
        personal_lines=p_lines,
        personal_count=p_cnt,
        personal_total=p_tot,
        has_network=bool(down),
        network_lines=n_lines,
        network_count=n_cnt,
        network_total=n_tot,
        unmarked_cash=unmarked,
        waiting=[c for c in unmatched_cash or [] if c.waiting and c.partner.lower() == partner.lower()],
    )


def waiting_line(c: Cash) -> str:
    """«Мария: Трек КЛУ, ждёт возврата 5 000 ₽»."""
    return f"{c.payer}: {title_of(c.product or c.item)}, {c.status}"


def _waiting_lines(turnover: TurnoverSummary | None) -> list[str]:
    if not turnover or not turnover.waiting:
        return []
    return ["", "Отмены, в продажи не входят:", *[f"  - {_e(waiting_line(c))}" for c in turnover.waiting[:5]]]


def parse_money_sheet_snapshot(sh, today: date) -> tuple[list[list], list[Cash], PartnerTree, list]:
    """Читает готовый срез из таблицы «Деньги»:
    - _расчёт!L1:R5000 (объединённый money_rows: дата, партнёр, продукт, сумма, ступень, ...)
    - Касса!A1:M5000 (для подсказки о неотмеченных оплатах в кассе)
    - Партнёры!A1:H400 (для дерева сети по колонке «Наставник»)
    - Продукты!A1:H200 (для списка продуктов в /plan)
    """
    from .products import PRODUCTS_TAB, parse_products
    raw_money = sh.get_values("'_расчёт'!L1:R5000")
    money_items: list[list] = [["Дата", "Партнёр", "Продукт", "Пришло, ₽", "Ступень"]]
    for r in raw_money[1:]:
        if len(r) < 4:
            continue
        d = _day(r[0], today)
        if not d:
            continue
        money_items.append([d, str(r[1] or "").strip(), str(r[2] or "").strip(), _num(r[3]) or 0.0,
                            str(r[4] or "").strip() if len(r) > 4 else ""])

    raw_cash = sh.get_values("'Касса'!A1:M5000")
    unmatched: list[Cash] = []
    for r in raw_cash[1:]:
        if len(r) < 12:
            continue
        d = _day(r[0], today)
        check = str(r[11] or "").strip()
        status = str(r[7] or "").strip()
        if not d or (check == MATCHED and not status.startswith(WAITING)):
            continue
        prod = str(r[12] or r[3] or "").strip() if len(r) > 12 else str(r[3] or "").strip()
        unmatched.append(Cash(
            day=d,
            payer=str(r[1] or "").strip(),
            email=str(r[2] or "").strip(),
            item=str(r[3] or "").strip(),
            amount=_num(r[4]) or 0.0,
            status=status,
            partner=str(r[9] or "").strip(),
            source=str(r[10] or "").strip(),
            check=check,
            product=prod,
        ))

    partners_rows = sh.get_values("'Партнёры'!A1:H400")
    tree = PartnerTree.from_sheet_rows(partners_rows)
    products = parse_products(sh.get_values(f"'{PRODUCTS_TAB}'!A1:H200"))
    return money_items, unmatched, tree, products


# ---------- форматирование отчётов ----------

def _format_sales_lines(lines: list[SaleLine]) -> list[str]:
    out = []
    for s in lines:
        price_part = f" по {fmt_rub(s.unit_price)}" if s.count > 1 else ""
        out.append(f"  - {_e(s.product)}: {s.count} шт{price_part} ({fmt_rub(s.total)})")
    return out


def _plan_vs_fact(fact: int | float, planned: int | float | None, rub: bool = False) -> str:
    """«8 (план: 10, выполнено 80%)»; без плана только факт, при нулевом плане без процента."""
    f_str = fmt_rub(fact) if rub else str(int(fact))
    if planned is None:
        return f_str
    p_str = fmt_rub(planned) if rub else str(int(planned))
    pc = percent(fact, planned)
    return f"{f_str} (план: {p_str}" + (f", выполнено {pc})" if pc else ")")


def render_partner_daily(s: PartnerStats, tab: PartnerTab | None, today: date,
                         turnover: TurnoverSummary | None = None,
                         sheet_id: str = "", gid: int | None = None, tab_url: str = "",
                         plan: dict | None = None, week_lines: list | None = None) -> str:
    """Ежедневный отчёт партнёру в личку (готов к пересылке в чат «План/факт» + кликабельные ссылки).
    plan и week_lines (продажи недели из кассы): рядом с фактом недели встаёт план и конверсия шага."""
    w_start, w_end = sat_fri_week(today)
    first_d, rep_d = count_touches(tab, today, today) if tab else (0, 0)
    first_w, rep_w = count_touches(tab, w_start, today) if tab else (0, 0)

    def week(fact: int, planned) -> str:
        """«14 из 20, 70%»; без плана только факт."""
        if planned is None:
            return str(fact)
        pc = percent(fact, planned)
        return f"{fact} из {int(planned)}" + (f", {pc}" if pc else "")

    out = [
        f"<b>Итоги дня · {today:%d.%m} ({_e(s.name)})</b>",
        f"Неделя: {week_label(w_start, w_end)}",
        "",
        f"1. {FIRST}: <b>{first_d}</b> (за неделю: {week(first_w, plan.get('first_touches') if plan else None)})",
        f"2. {REPEAT}: <b>{rep_d}</b> (за неделю: {week(rep_w, plan.get('repeat_touches') if plan else None)})",
    ]
    if turnover and turnover.personal_lines:
        out.append(f"3. Личные продажи за сегодня: <b>{turnover.personal_count} шт на {fmt_rub(turnover.personal_total)}</b>")
        out += _format_sales_lines(turnover.personal_lines)
    else:
        out.append("3. Личные продажи за сегодня: 0")

    if turnover and turnover.has_network:
        if turnover.network_lines:
            out.append(f"4. Продажи в сетке за сегодня: <b>{turnover.network_count} шт на {fmt_rub(turnover.network_total)}</b>")
            out += _format_sales_lines(turnover.network_lines)
        else:
            out.append("4. Продажи в сетке за сегодня: 0")

    steps, plan_cnt, fact_cnt = sales_by_step(plan.get("personal_sales") if plan else None, week_lines or [])
    if plan_cnt:                                  # продажи недели к плану: конверсия по продукту и общий план
        out += ["", "<b>План недели по продажам:</b>"]
        out += [f"  - {_e(t)}: {week(f, p)}" if p else f"  - {_e(t)}: {f} (в плане не было)" for t, p, f in steps]
        out.append(f"  {TOTAL}: <b>{percent(fact_cnt, plan_cnt)}</b> ({fact_cnt} из {plan_cnt} продаж)")
    elif plan is None:
        out += ["", "Плана на эту неделю нет: сдай его командой /plan, и здесь появится конверсия по каждому шагу."]

    if s.today_fact and sum(s.today_fact.values()) > 0:
        out.append(f"Время за сегодня: {_hours_line(s.today_fact)} ч")

    # Служебный блок напоминания (ссылки на конкретные ячейки и неотмеченные оплаты)
    reminders: list[str] = []
    if s.no_touch:
        reminders.append(f"Контакты, которые ждут следующего шага ({len(s.no_touch)}):")
        for name, url in no_touch_links(tab, s.no_touch[:15], sheet_id, gid):
            reminders.append(f'  - <a href="{url}">{_e(name)}</a>' if url else f"  - {_e(name)}")
        if len(s.no_touch) > 15:
            reminders.append(f"  ... и ещё {len(s.no_touch) - 15}")
    if turnover and turnover.unmarked_cash:
        reminders.append("Прошли оплаты в кассе, стоит отметить их у себя на вкладке:")
        for c in turnover.unmarked_cash[:5]:
            reminders.append(f"  - {_e(c.payer)}: {_e(c.product or c.item)}, {fmt_rub(c.amount or 0)} ({c.day:%d.%m})")
    out += _waiting_lines(turnover)
    if reminders:
        out += ["", "<b>На что обратить внимание в таблице:</b>", *reminders]
    if tab_url:
        out += ["", f'<a href="{tab_url}">Открыть свою вкладку</a>']
    return "\n".join(out)


def render_partner_weekly(s: PartnerStats, tab: PartnerTab | None, start: date, end: date,
                          turnover: TurnoverSummary | None = None, plan: dict | None = None,
                          tab_url: str = "") -> str:
    """Итоговый отчёт партнёру за неделю Сб-Пт (готовый текст для пересылки в чат «План/факт»)."""
    first_w, rep_w = count_touches(tab, start, end) if tab else (0, 0)
    p_first = plan.get("first_touches") if plan else None
    p_rep = plan.get("repeat_touches") if plan else None
    p_pers_tot = plan.get("personal_total") if plan else None
    p_net_tot = plan.get("network_total") if plan else None

    out = [
        f"<b>Недельный отчёт ({week_label(start, end)})</b>",
        f"Партнёр: {_e(s.name)}",
        "",
        f"1. {FIRST}: <b>{_plan_vs_fact(first_w, p_first)}</b>",
        f"2. {REPEAT}: <b>{_plan_vs_fact(rep_w, p_rep)}</b>",
    ]
    steps, plan_cnt, fact_cnt = sales_by_step(plan.get("personal_sales") if plan else None,
                                              turnover.personal_lines if turnover else [])
    if turnover and turnover.personal_lines:
        out.append(f"3. Личные продажи: <b>{turnover.personal_count} шт</b>")
        out += _format_sales_lines(turnover.personal_lines)
        out.append(f"   Общая сумма личных продаж: <b>{_plan_vs_fact(turnover.personal_total, p_pers_tot, rub=True)}</b>")
    else:
        out.append(f"3. Личные продажи: <b>{_plan_vs_fact(0, p_pers_tot, rub=True) if p_pers_tot else '0'}</b>")
    if plan_cnt:                                  # конверсия по каждому продукту и общий план по оплатам
        out.append("   План по продуктам:")
        out += [f"  - {_e(t)}: {_plan_vs_fact(f, p)}" if p else f"  - {_e(t)}: {f} (в плане не было)"
                for t, p, f in steps]
        out.append(f"   {TOTAL}: <b>{percent(fact_cnt, plan_cnt)}</b> ({fact_cnt} из {plan_cnt} продаж)")

    if turnover and turnover.has_network:
        if turnover.network_lines:
            out.append(f"4. Продажи в сетке: <b>{turnover.network_count} шт</b>")
            out += _format_sales_lines(turnover.network_lines)
            out.append(f"   Общая сумма в сетке: <b>{_plan_vs_fact(turnover.network_total, p_net_tot, rub=True)}</b>")
        else:
            out.append(f"4. Продажи в сетке: <b>{_plan_vs_fact(0, p_net_tot, rub=True) if p_net_tot else '0'}</b>")

    month = []
    for k, title, _ in RESULT_CATS:               # цель и факт месяца из блока «Мой месяц» на вкладке
        g, f = int(s.goals.get(k) or 0), int(s.results.get(k) or 0)
        if g or f:
            month.append(f"  - {_e(title)}: {_plan_vs_fact(f, g) if g else f}")
    if month:
        out += ["", "<b>Месяц (цель и факт):</b>", *month]

    hours = period_hours(tab, start, end) if (tab and tab.days) else s.week
    if hours and sum(hours.values()) > 0:
        out.append(f"Время за неделю: {_hours_line(hours)} ч")

    if turnover and turnover.unmarked_cash:
        out += ["", "Оплаты в кассе, которых пока нет на твоей вкладке:"]
        for c in turnover.unmarked_cash[:5]:
            out.append(f"  - {_e(c.payer)}: {_e(c.product or c.item)}, {fmt_rub(c.amount or 0)} ({c.day:%d.%m})")
    out += _waiting_lines(turnover)
    if tab_url:
        out += ["", f'<a href="{tab_url}">Открыть таблицу</a>']
    return "\n".join(out)


def render_friday_reminder(name: str, start: date, end: date, tab_url: str = "") -> str:
    out = [
        f"<b>{_e(name)}, сегодня завершаем неделю ({week_label(start, end)})</b>",
        "",
        "До 18:00 МСК занеси в таблицу актуальные касания и продажи за неделю. "
        "В 18:00 я пришлю готовый недельный отчёт, который можно сразу переслать в чат «План/факт», "
        "и открою настройку плана на новую неделю.",
    ]
    if tab_url:
        out += ["", f'<a href="{tab_url}">Открыть свою вкладку</a>']
    return "\n".join(out)


def _arrow(cur: float, prev: float) -> str:
    """« 📈», « 📉» или « =» к прошлой неделе; пусто, когда сравнивать нечего (ноль и ноль).
    В сообщениях бота цвет текста задать нельзя, поэтому стрелка цветным значком."""
    if not cur and not prev:
        return ""
    return " 📈" if cur > prev else " 📉" if cur < prev else " ="


def _was(cur: float, prev: float, rub: bool = False) -> str:
    """Стрелка и прошлое значение для строк итога: « 📈 было 13»."""
    if not cur and not prev:
        return ""
    if cur == prev:
        return " ="
    return f"{_arrow(cur, prev)} было {fmt_rub(prev) if rub else int(prev)}"


def _aggregate_network_products(money_items: list[list], partners_set: set[str],
                                start: date, end: date) -> tuple[list[SaleLine], int, float]:
    data = money_items[1:] if money_items and isinstance(money_items[0][0], str) else money_items
    return _aggregate_sales(data, partners_set, start, end)


def _short_name(full_name: str) -> str:
    """«Петрова Анна» -> «Петрова А.» для компактных списков в 1 строку."""
    clean = re.sub(r"^🌱\s*", "", full_name).strip()
    parts = clean.split()
    return f"{parts[0]} {parts[1][0]}." if len(parts) >= 2 else clean


def _who(s: PartnerStats, urls: dict[str, str] | None, short: bool = False) -> str:
    """ФИО партнёра ссылкой на его вкладку (если ссылка известна). Уже экранировано."""
    return _link(_e(_short_name(s.label) if short else s.label), (urls or {}).get(s.name, ""))


def _money_link(money_url: str) -> list[str]:
    return [f'<a href="{html.escape(money_url)}">Открыть таблицу «Деньги»</a>'] if money_url else []


def cash_summary(money_items: list[list], start: date, end: date) -> dict:
    """Вся касса за период, с планом партнёр или без: сколько пришло и из чего это сложилось.
    {"total", "sales": (шт, ₽), "subs": (шт, ₽), "fees": (шт, ₽)}"""
    data = (money_items[1:] if money_items and isinstance(money_items[0][0], str) else money_items) or []
    out = {"sales": [0, 0.0], "subs": [0, 0.0], "fees": [0, 0.0]}
    for r in data:
        if len(r) < 4 or not isinstance(r[0], date) or not (start <= r[0] <= end):
            continue
        prod, amount = str(r[2] or ""), float(r[3] or 0)
        kind = "fees" if is_fee(prod) else "subs" if "подписк" in prod.lower() else "sales"
        out[kind][0] += 1
        out[kind][1] += amount
    return {"total": sum(v[1] for v in out.values()), **{k: tuple(v) for k, v in out.items()}}


def render_managers_morning(stats: list[PartnerStats], tabs_by_name: dict[str, PartnerTab],
                            today: date, money_items: list[list],
                            sheet_url: str = "", errors: list[str] | None = None,
                            tab_urls: dict[str, str] | None = None, money_url: str = "",
                            plans_by_partner: dict[str, dict] | None = None) -> str:
    """Утренняя сводка руководителям за вчера: сначала деньги, потом план недели и кто его сдал,
    потом люди. Стрелки сравнивают неделю с теми же днями прошлой недели."""
    y = today - timedelta(days=1)
    w_start, w_end = sat_fri_week(y)
    p_start, p_y = w_start - timedelta(days=7), y - timedelta(days=7)
    data = (money_items[1:] if money_items and isinstance(money_items[0][0], str) else money_items) or []
    plans = {s.name: plans_by_partner[s.name] for s in stats if s.name in (plans_by_partner or {})}

    worked, silent = [], []
    tot = {FIRST: [0, 0, 0], REPEAT: [0, 0, 0]}              # план, факт, факт тех же дней прошлой недели
    sold, by_prod = [0, 0, 0], {}
    for s in stats:
        tab = tabs_by_name.get(s.name)
        fy, ry = count_touches(tab, y, y) if tab else (0, 0)
        t_y = compute_turnover(s.name, y, y, money_items)
        if fy or ry or t_y.personal_count:
            worked.append((s, fy, ry, t_y))
        else:
            silent.append(("" if s.active or s.closed else "○ ") + _who(s, tab_urls, short=True))
        pl = plans.get(s.name)
        if not pl:
            continue
        fw, rw = count_touches(tab, w_start, y) if tab else (0, 0)
        pf, pr = count_touches(tab, p_start, p_y) if tab else (0, 0)
        for key, p, f, was in ((FIRST, pl.get("first_touches"), fw, pf), (REPEAT, pl.get("repeat_touches"), rw, pr)):
            tot[key][0] += int(p or 0)
            tot[key][1] += f
            tot[key][2] += was
        steps, p_all, f_all = sales_by_step(pl.get("personal_sales"), _aggregate_sales(data, {s.name.lower()}, w_start, y)[0])
        _, _, was_all = sales_by_step(pl.get("personal_sales"), _aggregate_sales(data, {s.name.lower()}, p_start, p_y)[0])
        for title, p, f in steps:
            cur = by_prod.setdefault(title, [0, 0])
            cur[0], cur[1] = cur[0] + p, cur[1] + f
        sold = [sold[0] + p_all, sold[1] + f_all, sold[2] + was_all]

    def products(a: date, b: date) -> str:
        """«Трек КЛУ 5 (25 000 ₽) · Подписка 1 (8 500 ₽)»: что оплатили, без оргвзносов, по всей кассе."""
        got: dict[str, list] = {}
        for r in data:
            if len(r) >= 4 and isinstance(r[0], date) and a <= r[0] <= b and not is_fee(str(r[2] or "")):
                cur = got.setdefault(title_of(str(r[2] or ""), float(r[3] or 0)) or "Без названия", [0, 0.0])
                cur[0], cur[1] = cur[0] + 1, cur[1] + float(r[3] or 0)
        return " · ".join(f"{_e(k)} {n} ({fmt_rub(v)})" for k, (n, v) in sorted(got.items(), key=lambda x: -x[1][1]))

    c_y, c_w, c_p = cash_summary(money_items, y, y), cash_summary(money_items, w_start, y), \
        cash_summary(money_items, p_start, p_y)
    out = [f"🗓 <b>Сводка за {y:%d.%m}</b> · {week_label(w_start, w_end)}, день {(y - w_start).days + 1} из 7", "",
           f"💳 Касса вчера: <b>{fmt_rub(c_y['total'])}</b>" + (f" · {products(y, y)}" if products(y, y) else ""),
           f"💳 Касса за неделю: <b>{fmt_rub(c_w['total'])}</b>{_was(c_w['total'], c_p['total'], rub=True)}"]
    if c_y["fees"][0] or c_w["fees"][0]:
        out.append(f"🎟 Регистрации на встречи (оргвзносы): вчера <b>{c_y['fees'][0]}</b> на {fmt_rub(c_y['fees'][1])}, "
                   f"за неделю {c_w['fees'][0]} на {fmt_rub(c_w['fees'][1])}")

    own = [s for s in stats if s.name in plans and plans[s.name].get("source") != "month"]
    from_goal = [s for s in stats if s.name in plans and plans[s.name].get("source") == "month"]
    none = [s for s in stats if s.name not in plans]
    names = lambda xs: ", ".join(_who(s, tab_urls, short=True) for s in xs)
    out += ["", "🎯 <b>План недели и факт</b>"]
    if plans:
        inside = ", ".join(f"{_e(t)} {f} из {p}" for t, (p, f) in by_prod.items() if p or f)
        pc = percent(sold[1], sold[0])
        out.append(f"  Продажи: <b>{sold[1]} из {sold[0]}</b>" + (f" · {pc}" if pc else "") + _was(sold[1], sold[2])
                   + (f" ({inside})" if inside else ""))
        for key in (FIRST, REPEAT):
            p, f, was = tot[key]
            pc = percent(f, p)
            out.append(f"  {key}: <b>{f} из {p}</b>" + (f" · {pc}" if pc else "") + _was(f, was))
    out.append(f"Сдали, {len(own)}: {names(own)}" if own else "План пока никто не сдал")
    if from_goal:
        out.append(f"Из цели месяца, {len(from_goal)}: {names(from_goal)}")
    if none:
        out.append(f"Не сдали, {len(none)}: {names(none)}")

    out += ["", f"👥 <b>Вчера работали, {len(worked)} из {len(stats)}</b>"]
    for s, fy, ry, t_y in sorted(worked, key=lambda x: (-x[3].personal_total, -(x[1] + x[2]), x[0].name)):
        parts = ([f"оплат {t_y.personal_count}, {fmt_rub(t_y.personal_total)}"] if t_y.personal_count else []) \
            + ([f"первых контактов {fy}"] if fy else []) + ([f"повторных {ry}"] if ry else [])
        out.append(f"  {_who(s, tab_urls, short=True)}: " + ", ".join(parts))
    if silent:
        out.append(f"Без действий, {len(silent)}: {', '.join(silent)}")
        if any(x.startswith("○") for x in silent):
            out.append("○ вкладка пустая")

    active_tot = sum(len(s.active) for s in stats)
    no_touch_tot = sum(len(s.no_touch) for s in stats)
    by_nt = sorted((s for s in stats if s.no_touch), key=lambda s: -len(s.no_touch))
    out.append("")
    if by_nt:
        top = ", ".join(f"{_who(s, tab_urls, short=True)} {len(s.no_touch)}" for s in by_nt[:3])
        out.append(f"⏳ Просрочен шаг у <b>{no_touch_tot}</b> клиентов из {active_tot}: {top}"
                   + (f", ещё {len(by_nt) - 3} партн." if len(by_nt) > 3 else ""))
    else:
        out.append("Просроченных шагов нет: у всех клиентов шаг в сроке")
    by_far = sorted((s for s in stats if s.far_touch), key=lambda s: -len(s.far_touch))
    if by_far:
        out.append(f"Отодвинуты дальше 14 дней, {sum(len(s.far_touch) for s in stats)}: "
                   + ", ".join(f"{_who(s, tab_urls, short=True)} {len(s.far_touch)}" for s in by_far[:3]))

    for err in errors or []:
        out += ["", f"Ошибка: {_e(err)}"]
    links = ([f'<a href="{sheet_url}">Воронка</a>'] if sheet_url else []) \
        + ([f'<a href="{html.escape(money_url)}">Деньги</a>'] if money_url else [])
    if links:
        out += ["", "🔗 " + " · ".join(links)]
    return "\n".join(out)


def render_managers_weekly(stats: list[PartnerStats], tabs_by_name: dict[str, PartnerTab],
                           start: date, end: date,
                           turnovers: dict[str, TurnoverSummary],
                           plans_by_partner: dict[str, dict] | None = None,
                           next_plans_by_partner: dict[str, dict] | None = None,
                           sheet_url: str = "",
                           money_items: list[list] | None = None,
                           today: date | None = None,
                           transfers: list[list] | None = None,
                           tab_urls: dict[str, str] | None = None, money_url: str = "") -> str:
    """Компактная недельная сводка руководителям за неделю Сб-Пт.

    Рядом с фактом стрелка к прошлой неделе: в пятницу неделя к неделе, раньше (команда /week)
    к тем же дням прошлой недели. transfers: строки parse_transfers(), в продажи они не входят."""
    plans_by_partner = plans_by_partner or {}
    next_plans_by_partner = next_plans_by_partner or {}
    upto = min(end, today) if today else end
    p_start = start - timedelta(days=7)
    p_upto = p_start + (upto - start)
    money = (money_items[1:] if money_items and isinstance(money_items[0][0], str) else money_items) or []

    tot_first = tot_rep = tot_sales_cnt = 0
    tot_sales_sum = 0.0
    prev = {"first": 0, "rep": 0, "cnt": 0, "sum": 0.0}
    was: dict[str, tuple] = {}                  # партнёр -> (первые, повторные, сумма продаж) за прошлую неделю
    active_rows = []
    not_filled_table = []
    not_filled_plan = []

    for s in stats:
        tab = tabs_by_name.get(s.name)
        f_n, r_n = count_touches(tab, start, upto) if tab else (0, 0)       # шаги на будущие дни ещё не факт
        pf_n, pr_n = count_touches(tab, p_start, p_upto) if tab else (0, 0)
        _, pc_n, pc_sum = _aggregate_sales(money, {s.name.lower()}, p_start, p_upto)
        was[s.name] = (pf_n, pr_n, pc_sum)
        prev["first"] += pf_n
        prev["rep"] += pr_n
        prev["cnt"] += pc_n
        prev["sum"] += pc_sum
        t = turnovers.get(s.name)
        p_cnt = t.personal_count if t else 0
        p_sum = t.personal_total if t else 0.0
        tot_first += f_n
        tot_rep += r_n
        tot_sales_cnt += p_cnt
        tot_sales_sum += p_sum
        if s.name not in next_plans_by_partner:
            not_filled_plan.append(_who(s, tab_urls, short=True))
        if f_n == 0 and r_n == 0 and p_cnt == 0 and not (t and t.network_total > 0):
            not_filled_table.append(_who(s, tab_urls, short=True))
        else:
            active_rows.append((s, f_n, r_n, t, plans_by_partner.get(s.name)))

    out = [
        f"<b>Итоги недели по сети ({week_label(start, end)})</b>",
        f"Партнёров в контуре: <b>{len(stats)}</b> | Активны за неделю: <b>{len(active_rows)}</b> из {len(stats)}",
        f"Первых касаний: <b>{tot_first}</b>{_was(tot_first, prev['first'])} | "
        f"Повторных касаний: <b>{tot_rep}</b>{_was(tot_rep, prev['rep'])}",
        f"Продаж по сети: <b>{tot_sales_cnt} шт</b>{_was(tot_sales_cnt, prev['cnt']) if money else ''} "
        f"на <b>{fmt_rub(tot_sales_sum)}</b>{_was(tot_sales_sum, prev['sum'], rub=True) if money else ''}",
    ]
    moved = [r for r in transfers or [] if start <= r[0] <= upto and r[1] in {s.name for s in stats}]
    if moved:
        why = {"без оплаты в кассе": sum(1 for r in moved if r[5] == WHY_NO_PAYMENT),
               "баллами": sum(1 for r in moved if "баллами" in r[5])}
        why["на 0 ₽ и возвраты"] = len(moved) - sum(why.values())
        out.append(f"Переводы и перезачёты: <b>{len(moved)}</b> на {fmt_rub(sum(r[4] for r in moved))}, "
                   "в продажи и сумму не входят (" + ", ".join(f"{k} {v}" for k, v in why.items() if v) + ")")

    if money_items:
        prod_lines, _, _ = _aggregate_network_products(money_items, {s.name.lower() for s in stats}, start, end)
        if prod_lines:
            out += ["", "<b>По продуктам за неделю:</b>"]
            out += _format_sales_lines(prod_lines)

    out += ["", "<b>Результаты партнёров (факт / план):</b>"]
    if active_rows:
        for s, f_n, r_n, t, pl in sorted(active_rows, key=lambda x: (-(x[3].personal_total if x[3] else 0), -(x[1] + x[2]), x[0].name)):
            f_str = f"{f_n}/{pl['first_touches']}" if pl else str(f_n)
            r_str = f"{r_n}/{pl['repeat_touches']}" if pl else str(r_n)
            pf_n, pr_n, pc_sum = was[s.name]
            parts = [f"1-е: {f_str}{_arrow(f_n, pf_n)}", f"повт: {r_str}{_arrow(r_n, pr_n)}"]
            sold = _arrow(t.personal_total if t else 0, pc_sum) if money else ""
            if t and t.personal_count:
                p_txt = f"{t.personal_count} ({fmt_rub(t.personal_total)})"
                if pl and pl.get("personal_total"):
                    p_txt += f" из {fmt_rub(pl['personal_total'])}"
                parts.append(f"продаж: {p_txt}{sold}")
            else:
                parts.append(f"продаж: 0{sold}")
            if t and t.has_network:
                parts.append(f"сетка: {fmt_rub(t.network_total)}")
            if s.week and sum(s.week.values()) > 0:
                parts.append(f"время: {_hours_line(s.week)} ч")
            out.append(f"  - <b>{_who(s, tab_urls)}</b>: " + " | ".join(parts))
    else:
        out.append("  за неделю касаний и продаж ещё не вносили")

    out += ["", "<b>Кому нужна поддержка к понедельнику:</b>"]
    out.append(f"Пока без обновлений в таблице ({len(not_filled_table)}): " +
               (", ".join(not_filled_table) if not_filled_table else "все обновили"))
    out.append(f"Ожидают постановки плана на новую неделю ({len(not_filled_plan)}): " +
               (", ".join(not_filled_plan) if not_filled_plan else "все сдали"))
    far_tot = sum(len(s.far_touch) for s in stats)
    by_far = sorted((s for s in stats if s.far_touch), key=lambda s: -len(s.far_touch))
    if by_far:
        top_far = [f"{_who(s, tab_urls, short=True)} ({len(s.far_touch)})" for s in by_far[:5]]
        rest_far = by_far[5:]
        if rest_far:
            top_far.append(f"ещё {len(rest_far)} партн. ({sum(len(s.far_touch) for s in rest_far)})")
        out.append(f"Отодвинуты >14 дн. (фиолетовые, {far_tot}): " + ", ".join(top_far))
    if sheet_url:
        out += ["", f'<a href="{sheet_url}">Открыть таблицу «Воронка»</a>']
    out += _money_link(money_url)
    return "\n".join(out)


# ---------- /plan_all: все планы недели и сверка с фактом для руководителей ----------

_WD_FULL = ["понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье"]
PACE_GREEN, PACE_YELLOW = 0.8, 0.4     # доля от темпа, который нужен к этому дню недели


def _sales_count(items: list[dict] | None) -> int:
    return sum(int(x.get("count") or 0) for x in items or [])


def _plan_products(items: list[dict] | None) -> str:
    return ", ".join(f"{_e(title_of(str(x.get('product') or ''), x.get('price')))} {int(x.get('count') or 0)}"
                     for x in items or [] if int(x.get("count") or 0) > 0)


def _num_rub(x: float) -> str:
    return f"{int(round(x)):,}".replace(",", " ")


def _pct(fact: float, plan: float) -> int | None:
    return round(100 * fact / plan) if plan else None


def _link(text: str, url: str = "") -> str:
    """Текст (уже экранированный) со ссылкой, если она есть."""
    return f'<a href="{html.escape(url)}">{text}</a>' if url else text


def _pace_light(done: float | None, pace: float) -> str:
    """Светофор: выполнение плана (0..1) к темпу, нужному на этот день недели."""
    if done is None:
        return "·"
    ratio = done / pace if pace else done
    return "✓" if ratio >= PACE_GREEN else "→" if ratio >= PACE_YELLOW else "↓"


def render_plans_all(stats: list[PartnerStats], tabs_by_name: dict[str, PartnerTab],
                     start: date, end: date, today: date,
                     plans_by_partner: dict[str, dict] | None = None,
                     turnovers: dict[str, TurnoverSummary] | None = None,
                     tab_urls: dict[str, str] | None = None, report_url: str = "", money_url: str = "",
                     cash: dict | None = None) -> str:
    """Планы всех партнёров на неделю Сб-Пт одним сообщением.

    Неделя ещё не началась: только планы. Текущая: сверка плана с фактом на сегодня, цвет с поправкой
    на день недели (в среду ждём 5/7 плана). Прошедшая: сверка за всю неделю.
    В строках партнёров цифры идут как план/факт. Заголовок ведёт на лист «Сводка» (report_url),
    каждое ФИО на вкладку партнёра (tab_urls)."""
    plans_by_partner = plans_by_partner or {}
    turnovers = turnovers or {}
    tab_urls = tab_urls or {}

    def who(s: PartnerStats, short: bool = False) -> str:
        return _link(_e(_short_name(s.label) if short else s.label), tab_urls.get(s.name, ""))

    def origin(pl: dict) -> str:                 # план разобран из сообщения в чате, а не сдан через /plan
        return {"chat": " · план из чата", "month": " · план из цели месяца"}.get(pl.get("source"), "")
    future = start > today
    current = start <= today <= end
    fact_end = min(end, today)
    day_n = (today - start).days + 1
    pace = day_n / 7 if current else 1.0

    rows, no_plan = [], []
    for s in stats:
        tab = tabs_by_name.get(s.name)
        f_n, r_n = (0, 0) if future or not tab else count_touches(tab, start, fact_end)
        t = turnovers.get(s.name)
        pl = plans_by_partner.get(s.name)
        steps, _, sold = sales_by_step(pl.get("personal_sales") if pl else None, t.personal_lines if t else [])
        fact = {"first": f_n, "rep": r_n, "cnt": sold, "steps": steps,
                "sum": t.personal_total if t else 0.0,
                "ncnt": t.network_count if t else 0, "nsum": t.network_total if t else 0.0}
        if pl is None:
            no_plan.append((s, fact))
            continue
        plan = {"first": int(pl.get("first_touches") or 0), "rep": int(pl.get("repeat_touches") or 0),
                "cnt": _sales_count(pl.get("personal_sales")), "sum": float(pl.get("personal_total") or 0),
                "ncnt": _sales_count(pl.get("network_sales")), "nsum": float(pl.get("network_total") or 0)}
        done = fact["cnt"] / plan["cnt"] if plan["cnt"] else None      # только продажи: касания план не закрывают
        rows.append((s, fact, plan, done, pl))

    tot_f = {k: sum(r[1][k] for r in rows) for k in ("first", "rep", "cnt", "sum")}
    tot_p = {k: sum(r[2][k] for r in rows) for k in ("first", "rep", "cnt", "sum")}

    if future:
        out = [f"<b>{_link('Планы на следующую неделю', report_url)}</b>", week_label(start, end)]
    elif current:
        title = f"План и факт на {today:%d.%m}, {_WD_FULL[today.weekday()]}"
        out = [f"<b>{_link(title, report_url)}</b>", f"{week_label(start, end)} · день {day_n} из 7"]
    else:
        out = [f"<b>{_link('План и факт за прошлую неделю', report_url)}</b>", week_label(start, end)]
    own = [r for r in rows if r[4].get("source") != "month"]        # сдали сами, а не посчитано из цели месяца
    handed = ", ".join(who(r[0], short=True) for r in sorted(own, key=lambda r: r[0].name))
    out += ["", f"<b>Сеть</b> · план сдали {len(own)} из {len(stats)}" + (f": {handed}" if handed else "")]
    if len(own) < len(rows):
        out.append(f"План из цели месяца: {', '.join(who(r[0], short=True) for r in rows if r not in own)}")

    if rows and future:
        out += [f"{FIRST}: <b>{tot_p['first']}</b>",
                f"{REPEAT}: <b>{tot_p['rep']}</b>",
                f"Продажи: <b>{tot_p['cnt']} шт</b> на <b>{fmt_rub(tot_p['sum'])}</b>"]
    elif rows:
        by_step: dict[str, list[int]] = {}
        for r in rows:
            for title, p, f in r[1]["steps"]:
                cur = by_step.setdefault(title, [0, 0])
                cur[0], cur[1] = cur[0] + p, cur[1] + f
        order = [t for t in STEP_TITLES.values() if t in by_step] + [t for t in by_step if t not in STEP_TITLES.values()]
        for title, p, f in [(FIRST, tot_p["first"], tot_f["first"]), (REPEAT, tot_p["rep"], tot_f["rep"]),
                            *[(t, *by_step[t]) for t in order], (TOTAL, tot_p["cnt"], tot_f["cnt"])]:
            pc = _pct(f, p)
            out.append(f"{_pace_light(f / p if p else None, pace)} {_e(title)}: <b>{f} из {p}</b>"
                       + (f" · {pc}%" if pc is not None else ""))
        pc = _pct(tot_f["sum"], tot_p["sum"])
        out.append(f"Деньги по плану: <b>{_num_rub(tot_f['sum'])} из {fmt_rub(tot_p['sum'])}</b>"
                   + (f" · {pc}%" if pc is not None else "") + " (только у кого есть план)")
    if cash and not future:              # вся касса сети, чтобы строка выше не читалась как общий приход
        parts = [f"{name} {fmt_rub(cash[k][1])} ({cash[k][0]})" for k, name in
                 (("sales", "продажи"), ("subs", "подписки"), ("fees", "оргвзносы")) if cash[k][0]]
        out.append(f"Касса за неделю, вся сеть: <b>{fmt_rub(cash['total'])}</b>"
                   + (" · " + " · ".join(parts) if parts else ""))

    def month_line(s: PartnerStats) -> list[str]:
        """Цель и факт месяца из блока «Мой месяц» на вкладке, в том же порядке цель/факт."""
        names = {"leads": "1-й контакт", "rep": "повт."}
        bits = []
        for k, title, _ in RESULT_CATS:
            g, f = int(s.goals.get(k) or 0), int(s.results.get(k) or 0)
            if g or f:
                pc = percent(f, g)
                bits.append(f"{names.get(k, _e(title))} <b>{g}/{f}</b>" + (f" ({pc})" if pc else ""))
        return [f"     Месяц: {' · '.join(bits)}"] if bits else []

    def fact_line(fact, plan) -> str:
        def bit(title, p, f) -> str:
            pc = percent(f, p)
            return f"{title} <b>{p}/{f}</b>" + (f" ({pc})" if pc else "")
        line = f"Неделя: {bit('1-й контакт', plan['first'], fact['first'])} · {bit('повт.', plan['rep'], fact['rep'])}"
        if fact["steps"]:
            line += "\n     " + " · ".join(bit(_e(t), p, f) for t, p, f in fact["steps"])
        if plan["sum"] or fact["sum"]:
            line += f"\n     {_num_rub(fact['sum'])} из {fmt_rub(plan['sum'])}"
        if plan["ncnt"] or plan["nsum"] or fact["ncnt"]:
            line += (f"\n     сетка: {plan['ncnt']}/{fact['ncnt']} шт, "
                     f"{_num_rub(fact['nsum'])} из {fmt_rub(plan['nsum'])}")
        return line

    if future:
        for s, fact, plan, done, pl in sorted(rows, key=lambda r: (-r[2]["sum"], r[0].name)):
            out += ["", f"<b>{who(s)}</b>{origin(pl)}",
                    f"Неделя: 1-й контакт <b>{plan['first']}</b> · повт. <b>{plan['rep']}</b> · продажи <b>{plan['cnt']}</b>"
                    + (f" на {fmt_rub(plan['sum'])}" if plan["sum"] else "")]
            if plan["cnt"]:
                out.append(f"     {_plan_products(pl.get('personal_sales'))}")
            if plan["ncnt"] or plan["nsum"]:
                out.append(f"     сетка: {plan['ncnt']} шт на {fmt_rub(plan['nsum'])}")
            out += month_line(s)
    else:
        groups = [("↓", "Отстают от плана"), ("→", "Идут медленнее плана"),
                  ("✓", "В графике" if current else "План выполнен"), ("·", "Продаж в плане нет")]
        by_light: dict[str, list] = defaultdict(list)
        for r in rows:
            by_light[_pace_light(r[3], pace)].append(r)
        for light, title in groups:
            items = sorted(by_light.get(light, []), key=lambda r: (r[3] or 0, r[0].name))
            if not items:
                continue
            out += ["", f"{light} <b>{title} · {len(items)}</b>"]
            for s, fact, plan, done, pl in items:
                pc = f" · {round(done * 100)}%" if done is not None else ""
                out += [f"<b>{who(s)}</b>{pc}{origin(pl)}", f"     {fact_line(fact, plan)}", *month_line(s)]

    if no_plan:
        title = "Не сдали план" if future else "Без плана"
        out += ["", f"· <b>{title} · {len(no_plan)}</b>"]
        quiet = []
        for s, fact in sorted(no_plan, key=lambda x: (-(x[1]["first"] + x[1]["rep"] + x[1]["cnt"]), x[0].name)):
            if not future and (fact["first"] or fact["rep"] or fact["cnt"]):
                line = f"{who(s, short=True)}: 1-й контакт 0/{fact['first']} · повт. 0/{fact['rep']}"
                if fact["cnt"]:
                    line += f" · продажи 0/{fact['cnt']} на {fmt_rub(fact['sum'])}"
                out.append(line)
            else:
                quiet.append(who(s, short=True))
        if quiet:
            out.append(("Без касаний и продаж: " if not future else "") + ", ".join(quiet))

    notes = []
    if current and rows:
        notes.append(f"Знак считает темп: к {day_n}-му дню недели ждём {round(pace * 100)}% плана. "
                     "✓ в графике, → медленнее, ↓ отстаёт.")
    if not future:
        notes.append("У каждого партнёра две строки: неделя и месяц. Цифры идут как план/факт, в скобках "
                     "конверсия шага. Месяц берётся из блока «Мой месяц» на вкладке. Процент рядом "
                     "с именем и знак считаются только по оплаченным продажам.")
    if notes:
        out += ["", f"<i>{' '.join(notes)}</i>"]
    if money_url:
        out += ["", *_money_link(money_url)]
    return "\n".join(out)


# ---------- лист «Итоги недели, новый»: база, люди на этапах, план и факт, стрелки к прошлой неделе ----------

# (группа, колонки): строка групп идёт над строкой заголовков
WEEK_STEPS = [KLU, PROF, LICENSE]        # пакеты от 280 в общем листе не показываем, в итог продаж они входят
WEEK_COLUMNS = [
    ("", ["Партнёр"]),
    ("Работа с базой", ["Клиентов в работе", "Без касания 7 дней", "% с касанием", "Дней с фактом"]),
    ("Людей на этапе сейчас", ["Привлечение", "Прогрев", "Закрытие", "Этап не указан"]),
    (FIRST, ["План", "Факт", "Конверсия", "К прошлой"]),
    (REPEAT, ["План", "Факт", "Конверсия", "К прошлой"]),
    *[(STEP_TITLES[k], ["План", "Факт", "Конверсия"]) for k in WEEK_STEPS],
    (f"{TOTAL}: продажи, шт", ["План", "Факт", "Выполнено", "К прошлой"]),
    ("Личные продажи, ₽", ["План", "Факт", "К прошлой"]),
    ("Продажи в сетке", ["План, шт", "Факт, шт", "План, ₽", "Факт, ₽", "К прошлой, ₽"]),
    ("Месяц", [f"{FIRST}, факт / цель"]),
    ("Активность", ["Активность, %"]),
    ("Часы за 7 дней", ["Привлечение", "Прогрев", "Закрытие"]),
    ("Часы с 1-го числа", ["Привлечение", "Прогрев", "Закрытие"]),
    ("Цели месяца, факт / цель", [t for k, t, _ in RESULT_CATS if k not in ("leads", BIG)]),
]
WEEK_MAIN_GROUPS = 12                    # группы после этой уведены вправо: активность, часы, цели месяца
WEEK_HEAD = [c for _, cols in WEEK_COLUMNS for c in cols]
WEEK_MAIN = sum(len(cols) for _, cols in WEEK_COLUMNS[:WEEK_MAIN_GROUPS])
NO_PLAN = "нет"


def trend(cur: float, prev: float, rub: bool = False) -> str:
    """Ячейка «К прошлой»: «▲ 3», «▼ 5 000», «=»; пусто, когда и сейчас, и тогда ноль."""
    if not cur and not prev:
        return ""
    if cur == prev:
        return "="
    diff = abs(cur - prev)
    return ("▲ " if cur > prev else "▼ ") + (_num_rub(diff) if rub else str(int(diff)))


def stage_counts(leads: list) -> dict[str, int]:
    """Клиенты в работе по колонке «Этап» на вкладке; без этапа идут в «none»."""
    out = {p: 0 for p in PROCESSES} | {"none": 0}
    for l in leads:
        st = (l.stage or "").lower()
        out[next((p for p in PROCESSES if STAGE_MATCH[p] in st), "none")] += 1
    return out


def week_sheet_rows(stats: list[PartnerStats], tabs_by_name: dict[str, PartnerTab], start: date, today: date,
                    plans_by_partner: dict[str, dict] | None = None, money_items: list[list] | None = None,
                    tree: PartnerTree | None = None) -> list[list]:
    """Строки листа: первая это вся сеть, дальше партнёры (сначала сдавшие план, по алфавиту).

    Факт считается с начала недели Сб-Пт по сегодня. Стрелка сравнивает его с теми же днями прошлой
    недели, поэтому в пятницу вечером получается неделя к неделе."""
    plans_by_partner = plans_by_partner or {}
    money = (money_items[1:] if money_items and isinstance(money_items[0][0], str) else money_items) or []
    upto = min(start + timedelta(days=6), today)
    p_start = start - timedelta(days=7)
    p_upto = p_start + (upto - start)
    days = (upto - start).days + 1
    total = {k: 0 for k in ("active", "no_touch", "f", "pf", "r", "pr", "c", "pc", "sum", "psum",
                            "p_first", "p_rep", "p_cnt", "p_sum", *PROCESSES, "none")}
    # конверсия сети считается по тем, кто сдал план: факт остальных её бы завысил
    planned = {"f": 0, "r": 0, "c": 0}
    tot_steps = {STEP_TITLES[k]: [0, 0, 0] for k in WEEK_STEPS}       # план, факт, факт у сдавших план
    rows = []
    for s in sorted(stats, key=lambda s: (s.name not in plans_by_partner, s.name.lower())):
        tab = tabs_by_name.get(s.name)
        st = stage_counts(s.active)
        f, r = count_touches(tab, start, upto) if tab else (0, 0)
        pf, pr = count_touches(tab, p_start, p_upto) if tab else (0, 0)
        lines, _, c_sum = _aggregate_sales(money, {s.name.lower()}, start, upto)
        p_lines, _, pc_sum = _aggregate_sales(money, {s.name.lower()}, p_start, p_upto)
        fact_days = sum(1 for d, dp in (tab.days.items() if tab else []) if start <= d <= upto and dp.has_fact)
        share = round(100 * (1 - len(s.no_touch) / len(s.active))) if s.active else ""
        pl = plans_by_partner.get(s.name)
        plan = (lambda k: NO_PLAN) if pl is None else (lambda k: pl[k])
        items = pl.get("personal_sales") if pl else None
        p_cnt = _sales_count(items) if pl else NO_PLAN
        steps, _, c = sales_by_step(items, lines)
        _, _, pc = sales_by_step(items, p_lines)
        by_step = {t: (p, n) for t, p, n in steps}
        step_cells = []
        for t in tot_steps:
            p, n = by_step.get(t, (0, 0))
            step_cells += [p if pl else NO_PLAN, n, percent(n, p)]
            tot_steps[t][0] += p
            tot_steps[t][1] += n
            tot_steps[t][2] += n if pl else 0
        p_sum = round(float(pl.get("personal_total") or 0)) if pl else NO_PLAN
        down = {x.lower() for x in (tree.downline(s.name) if tree else [])}
        if down:
            _, nc, n_sum = _aggregate_sales(money, down, start, upto)
            _, _, pn_sum = _aggregate_sales(money, down, p_start, p_upto)
            net = [_sales_count(pl.get("network_sales")) if pl else NO_PLAN, nc,
                   round(float(pl.get("network_total") or 0)) if pl else NO_PLAN, round(n_sum),
                   trend(n_sum, pn_sum, rub=True)]
        else:
            net = [""] * 5
        rows.append([
            s.label, len(s.active), len(s.no_touch), share, f"{fact_days} из {days}",
            *[st[p] or "" for p in PROCESSES], st["none"] or "",
            plan("first_touches"), f, percent(f, pl["first_touches"] if pl else None), trend(f, pf),
            plan("repeat_touches"), r, percent(r, pl["repeat_touches"] if pl else None), trend(r, pr),
            *step_cells,
            p_cnt, c, percent(c, p_cnt if pl else None), trend(c, pc),
            p_sum, round(c_sum), trend(c_sum, pc_sum, rub=True),
            *net,
            f"{h(s.results.get('leads', 0))} / {h(s.goals.get('leads', 0))}",
            s.activity, *[round(s.week.get(p, 0), 2) for p in PROCESSES],
            *[round(s.month.get(p, 0), 2) for p in PROCESSES],
            *[f"{h(s.results.get(k, 0))} / {h(s.goals.get(k, 0))}" for k, _, _ in RESULT_CATS if k not in ("leads", BIG)],
        ])
        for k, v in (("active", len(s.active)), ("no_touch", len(s.no_touch)), ("f", f), ("pf", pf), ("r", r),
                     ("pr", pr), ("c", c), ("pc", pc), ("sum", c_sum), ("psum", pc_sum), *st.items()):
            total[k] += v
        if pl:
            for k, v in (("p_first", pl["first_touches"]), ("p_rep", pl["repeat_touches"]), ("p_cnt", p_cnt),
                         ("p_sum", p_sum)):
                total[k] += v
            for k, v in (("f", f), ("r", r), ("c", c)):
                planned[k] += v
    share = round(100 * (1 - total["no_touch"] / total["active"])) if total["active"] else ""
    head = [f"Вся сеть, партнёров: {len(stats)}", total["active"], total["no_touch"], share, "",
            *[total[p] or "" for p in PROCESSES], total["none"] or "",
            total["p_first"], total["f"], percent(planned["f"], total["p_first"]), trend(total["f"], total["pf"]),
            total["p_rep"], total["r"], percent(planned["r"], total["p_rep"]), trend(total["r"], total["pr"]),
            *[x for p, n, own in tot_steps.values() for x in (p, n, percent(own, p))],
            total["p_cnt"], total["c"], percent(planned["c"], total["p_cnt"]), trend(total["c"], total["pc"]),
            total["p_sum"], round(total["sum"]), trend(total["sum"], total["psum"], rub=True)]
    return [head + [""] * (len(WEEK_HEAD) - len(head)), *rows]
