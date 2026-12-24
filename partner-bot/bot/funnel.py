"""Шаги воронки: единые названия продуктов и конверсия по каждому шагу.

Один и тот же продукт в кассе, в справочнике «Продукты» и в планах зовётся по-разному. Здесь он сводится
к одному названию, чтобы план и факт сравнивались между собой, а люди видели одинаковые подписи
в боте, на своей вкладке и в листе недели.

Конверсия шага это факт к плану. Выполнение общего плана считается только по реальным продажам:
касания в него не входят, поэтому при плане 3 продажи и нуле оплат выходит 0%.
"""
from __future__ import annotations

import re

FIRST, REPEAT, TOTAL = "Первый контакт", "Повторное касание", "Выполнение общее плана"
# ключи те же, что у блока «Мой месяц» (workbook.RESULT_CATS)
KLU, PROF, LICENSE, BIG = "c5000", "c95", "c125", "c240"
STEP_TITLES = {KLU: "Трек КЛУ", PROF: "Профессия 95", LICENSE: "Лицензия 125", BIG: "Пакет 280 и выше"}
SALE_STEPS = list(STEP_TITLES)
STEP_PRICES = {KLU: 5000.0, PROF: 95000.0, LICENSE: 125000.0}


def is_fee(product: str) -> bool:
    """Оргвзнос за встречу, как бы он ни звался в кассе («… — Организационный взнос»). Продажей не считается."""
    return bool(re.search(r"оргвзнос|орг\. ?взнос|организационн\w* взнос", (product or "").lower()))


def step_of(product: str, price: float | None = 0) -> str | None:
    """К какому шагу воронки относится продукт; None, если он не из воронки (баня, подписка, оргвзнос)."""
    n = (product or "").lower().replace("ё", "е")
    if is_fee(n):
        return None
    if re.search(r"\bклу\b|книг|игра в себя", n):
        return KLU
    if "лиценз" in n:
        return LICENSE
    if re.search(r"\bпрофесси", n):
        return PROF
    if re.search(r"старш\w* ментор|ведущ\w* ментор|пакет 280", n):
        return BIG
    if re.search(r"\bментор|пакет партнера", n):      # до профессии продавали только партнёрство: это лицензия
        return LICENSE
    return None


def title_of(product: str, price: float | None = 0) -> str:
    """Единое название. Старшие пакеты и всё, что не из воронки, остаются под своим именем."""
    step = step_of(product, price)
    return STEP_TITLES[step] if step and step != BIG else product


def plan_products(visible: list[tuple[str, float]]) -> list[tuple[str, float]]:
    """Список продуктов для /plan: сначала шаги воронки, потом остальное из справочника.
    Пакеты от 280 партнёрам в план не предлагаем: их пока закрывают индивидуально."""
    klu = next((price for name, price in visible if step_of(name, price) == KLU and price), STEP_PRICES[KLU])
    steps = [(STEP_TITLES[KLU], klu), (STEP_TITLES[PROF], STEP_PRICES[PROF]),
             (STEP_TITLES[LICENSE], STEP_PRICES[LICENSE])]
    return steps + [(n, p) for n, p in visible if step_of(n, p) is None]


def month_goals(plans: list[dict]) -> dict[str, int]:
    """Цель месяца из недельных планов партнёра: шаг → сумма по неделям. План недели главный,
    цель месяца из него складывается, поэтому расходиться им негде."""
    out = {"leads": 0, "rep": 0}
    for p in plans:
        out["leads"] += int(p.get("first_touches") or 0)
        out["rep"] += int(p.get("repeat_touches") or 0)
        for step, _, n in _planned(p.get("personal_sales")):
            if step:
                out[step] = out.get(step, 0) + n
    return out


def week_plan_from_goal(goals: dict, done: dict, weeks_left: int) -> dict:
    """План недели из цели месяца, вписанной руками: остаток цели делится на оставшиеся недели, вверх.
    goals, done: шаг → число (done это факт месяца до начала недели). Формат как у плана из /plan."""
    need = lambda k: -(-max(int(goals.get(k) or 0) - int(done.get(k) or 0), 0) // max(weeks_left, 1))
    sales = [{"product": STEP_TITLES[k], "count": need(k), "price": STEP_PRICES.get(k, 0.0),
              "total": need(k) * STEP_PRICES.get(k, 0.0)} for k in SALE_STEPS if need(k)]
    return {"first_touches": need("leads"), "repeat_touches": need("rep"), "personal_sales": sales,
            "personal_total": sum(x["total"] for x in sales), "network_sales": [], "network_total": 0.0,
            "source": "month"}


def percent(fact: float, plan: float | None) -> str:
    """«80%»; пусто, когда плана нет: делить не на что."""
    return f"{round(100 * fact / plan)}%" if plan else ""


def _planned(items: list[dict] | None) -> list[tuple[str | None, str, int]]:
    out = []
    for x in items or []:
        n, price = int(x.get("count") or 0), float(x.get("price") or 0)
        if n > 0:
            name = str(x.get("product") or "")
            out.append((step_of(name, price), title_of(name, price), n))
    return out


def sales_by_step(plan_items: list[dict] | None, lines: list) -> tuple[list[tuple[str, int, int]], int, int]:
    """План и факт продаж: ([(название, план, факт)], план всего, факт всего).

    lines: SaleLine из кассы. Факт это продажи шагов воронки; прочие продукты (баня, киноразбор) идут
    в зачёт, только если партнёр сам поставил их в план. Иначе билет на встречу закрывал бы план по треку."""
    plan: dict[str, int] = {}
    fact: dict[str, int] = {}
    for step, title, n in _planned(plan_items):
        key = STEP_TITLES[step] if step else title
        plan[key] = plan.get(key, 0) + n
    for ln in lines or []:
        step = step_of(ln.product, ln.unit_price)
        key = STEP_TITLES[step] if step else ln.product
        if step or key in plan:
            fact[key] = fact.get(key, 0) + ln.count
    order = [t for t in STEP_TITLES.values() if t in plan or t in fact]
    order += [t for t in plan if t not in order]
    rows = [(t, plan.get(t, 0), fact.get(t, 0)) for t in order]
    return rows, sum(plan.values()), sum(fact.values())
