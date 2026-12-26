"""Тесты для отчётной недели Сб-Пт, первых/повторных касаний, кликабельных ссылок,
дерева наставников, оборота по сетке и недельных планов (/plan). Имена вымышленные."""
import json
from datetime import date, datetime, timedelta, timezone

from bot.admin_api import clear_ref_cache, lookup_referrers
from bot.money import MATCHED, Cash, keep_partner_marks
from bot.network import compute_partner
from bot.partner_tree import (PartnerTree, cell_url, compute_turnover, count_touches,
                              next_sat_fri_week, no_touch_links, parse_mentors,
                              period_hours, planned_repeat_touches, prev_sat_fri_week,
                              render_managers_morning, render_managers_weekly,
                              render_partner_daily, render_partner_weekly, sat_fri_week,
                              week_label)
from bot.partners import Partner
from bot.sheets import Lead, Touch
from bot.store import Store
from bot.weekly_plan import aggregate_downline_plans, plans_sheet_rows, render_plan_message
from bot.workbook import DayPlan, PartnerTab


def test_sat_fri_week_boundaries():
    # 2026-12-12 = суббота, 2026-12-18 = пятница
    sat = date(2026, 12, 12)
    fri = date(2026, 12, 18)
    for offset in range(7):
        d = sat + timedelta(days=offset)
        assert sat_fri_week(d) == (sat, fri)
        assert next_sat_fri_week(d) == (date(2026, 12, 19), date(2026, 12, 25))
    assert week_label(sat, fri) == "Сб 12.12 - Пт 18.12"


def test_count_touches_and_planned_repeats():
    w_start, w_end = date(2026, 12, 12), date(2026, 12, 18)
    nxt_start, nxt_end = date(2026, 12, 19), date(2026, 12, 25)
    tab = PartnerTab(
        name="Петрова Анна",
        next_date_col=4,
        clients=[
            # Новый лид на этой неделе + 1 повторное касание на этой же неделе + шаг на следующую неделю
            Lead(row=5, number="1", name="Котова Вера", next_date=date(2026, 12, 20),
                 touches=[Touch(1, date(2026, 12, 13), ""), Touch(2, date(2026, 12, 15), "")]),
            # Старый лид (1-е касание до недели) + 2 повторных касания в этой неделе
            Lead(row=6, number="2", name="Лисина Ада", next_date=date(2026, 12, 22),
                 touches=[Touch(1, date(2026, 12, 1), ""), Touch(2, date(2026, 12, 14), ""),
                          Touch(3, date(2026, 12, 16), "")]),
            # Отказ — не учитывается
            Lead(row=7, number="3", name="Гусев Семён", status="Отказ", next_date=date(2026, 12, 21),
                 touches=[Touch(1, date(2026, 12, 15), "")]),
            # Закрытый клиент — не идёт в план повторных касаний
            Lead(row=8, number="4", name="Ильин Олег", status="Оплатил 280", next_date=date(2026, 12, 21),
                 touches=[Touch(1, date(2026, 12, 12), "")]),
        ],
    )
    first_n, rep_n = count_touches(tab, w_start, w_end)
    assert (first_n, rep_n) == (2, 3)
    assert planned_repeat_touches(tab, nxt_start, nxt_end) == 2


def test_clickable_cell_links():
    tab = PartnerTab(name="Петрова Анна", next_date_col=4)
    lead = Lead(row=12, number="1", name="Жуков Илья")
    url = cell_url("SHEET123", 999, 4, 12)
    assert url == "https://docs.google.com/spreadsheets/d/SHEET123/edit#gid=999&range=E12"
    assert no_touch_links(tab, [lead], "SHEET123", 999) == [("Жуков Илья", url)]


def test_partner_tree_and_mentor_column_preservation():
    old = [
        ["Партнёр", "Режим", "Ключевой", "Линия от Кира", "Вкладка", "Telegram", "Где ведётся", "Наставник"],
        ["Петрова Анна", "", True, "1", "", "", "вкладка", ""],
        ["Орлов Пётр", "", False, "2", "", "", "вкладка", "Петрова Анна"],
        ["Новикова Дарья", "", False, "3", "", "", "вкладка", "Орлов Пётр"],
    ]
    ps = [Partner("Петрова Анна"), Partner("Орлов Пётр"), Partner("Новикова Дарья")]
    kept = keep_partner_marks(old, ps, {}, {"Петрова Анна": "u1", "Орлов Пётр": "u2", "Новикова Дарья": "u3"})
    mentors = parse_mentors(kept)
    assert mentors == {"Орлов Пётр": "Петрова Анна", "Новикова Дарья": "Орлов Пётр"}

    tree = PartnerTree(mentors)
    assert tree.downline("Петрова Анна") == ["Новикова Дарья", "Орлов Пётр"]
    assert tree.has_network("Петрова Анна") is True
    assert tree.has_network("Новикова Дарья") is False

    # Защита от циклов
    cyc = PartnerTree({"А": "Б", "Б": "А"})
    assert cyc.downline("А") == ["Б"]


def test_turnover_and_reports():
    start, end = date(2026, 12, 12), date(2026, 12, 18)
    tree = PartnerTree({"Орлов Пётр": "Петрова Анна"})
    money_items = [
        ["Дата", "Партнёр", "Продукт", "Пришло, ₽", "Ступень"],
        [date(2026, 12, 14), "Петрова Анна", "Книга ЛУ", 5000, "вход"],
        [date(2026, 12, 15), "Петрова Анна", "Книга ЛУ", 5000, "вход"],
        [date(2026, 12, 16), "Петрова Анна", "Оргвзнос", 1500, "оргвзнос"],
        [date(2026, 12, 17), "Орлов Пётр", "Пакет ментора", 95000, "пакет"],
    ]
    unmatched = [
        Cash(date(2026, 12, 15), "Сидоров Иван", item="Книга ЛУ", amount=5000,
             partner="Петрова Анна", check="⚠ деньги пришли, у партнёра пусто", product="Книга ЛУ"),
        Cash(date(2026, 12, 15), "Уже Отмечен", item="Книга ЛУ", amount=5000,
             partner="Петрова Анна", check=MATCHED, product="Книга ЛУ"),
    ]
    t_anna = compute_turnover("Петрова Анна", start, end, money_items, tree, unmatched)
    assert t_anna.personal_count == 2 and t_anna.personal_total == 10000
    assert t_anna.has_network is True and t_anna.network_count == 1 and t_anna.network_total == 95000
    assert len(t_anna.unmarked_cash) == 1

    tab_anna = PartnerTab(
        name="Петрова Анна", next_date_col=4,
        clients=[Lead(row=5, number="1", name="Котова Вера",
                      touches=[Touch(1, date(2026, 12, 14), "")])],
        days={date(2026, 12, 15): DayPlan(date(2026, 12, 15), {}, {})},
    )
    st_anna = compute_partner(tab_anna, date(2026, 12, 15))
    daily = render_partner_daily(st_anna, tab_anna, date(2026, 12, 15), t_anna, "SID", 77, "https://tab")
    assert "Сб 12.12 - Пт 18.12" in daily
    assert "сдай его командой /plan" in daily       # плана недели нет: конверсию считать не от чего
    with_plan = render_partner_daily(
        st_anna, tab_anna, date(2026, 12, 15), t_anna, plan={
            "first_touches": 4, "repeat_touches": 0,
            "personal_sales": [{"product": "Книга ЛУ", "count": 4, "price": 5000, "total": 20000}]},
        week_lines=t_anna.personal_lines)
    assert "1. Первый контакт: <b>0</b> (за неделю: 1 из 4, 25%)" in with_plan
    assert "2. Повторное касание: <b>0</b> (за неделю: 0 из 0)" in with_plan
    assert "  - Трек КЛУ: 2 из 4, 50%" in with_plan and "Выполнение общее плана: <b>50%</b> (2 из 4 продаж)" in with_plan
    assert "Время за сегодня" not in daily          # 0 часов — не показываем новичкам
    assert "range=E5" in daily                      # кликабельная ссылка на ячейку
    assert "Сидоров Иван" in daily                  # подсказка про оплату в кассе

    weekly = render_partner_weekly(
        st_anna, tab_anna, start, end, t_anna,
        plan={"first_touches": 5, "repeat_touches": 10, "personal_total": 20000, "network_total": 100000},
    )
    assert "Недельный отчёт (Сб 12.12 - Пт 18.12)" in weekly
    assert "10 000 ₽ (план: 20 000 ₽, выполнено 50%)" in weekly
    assert "95 000 ₽ (план: 100 000 ₽, выполнено 95%)" in weekly

    tab_orlov = PartnerTab(name="Орлов Пётр", clients=[])
    st_orlov = compute_partner(tab_orlov, end)
    mgr = render_managers_weekly(
        [st_anna, st_orlov],
        {"Петрова Анна": tab_anna, "Орлов Пётр": tab_orlov},
        start, end,
        {"Петрова Анна": t_anna, "Орлов Пётр": compute_turnover("Орлов Пётр", start, end, money_items, tree)},
        next_plans_by_partner={"Петрова Анна": {"partner": "Петрова Анна"}},
        money_items=money_items,
    )
    linked = render_managers_weekly(
        [st_anna, st_orlov], {"Петрова Анна": tab_anna, "Орлов Пётр": tab_orlov}, start, end,
        {"Петрова Анна": t_anna}, tab_urls={"Петрова Анна": "https://x/anna", "Орлов Пётр": "https://x/orlov"},
        money_url="https://x/money")
    assert '<b><a href="https://x/anna">Петрова Анна</a></b>' in linked            # каждое ФИО ведёт на вкладку
    assert '<a href="https://x/orlov">Орлов П.</a>' in linked
    assert linked.endswith('<a href="https://x/money">Открыть таблицу «Деньги»</a>')
    st_anna.goals, st_anna.results = {"leads": 10, "c5000": 4}, {"leads": 8, "rep": 3}
    both = render_partner_weekly(st_anna, tab_anna, start, end, t_anna)
    assert "<b>Месяц (цель и факт):</b>" in both and "  - Первый контакт: 8 (план: 10, выполнено 80%)" in both
    assert "  - Повторное касание: 3" in both and "  - Трек КЛУ: 0 (план: 4, выполнено 0%)" in both
    st_anna.goals, st_anna.results = {}, {}
    assert "По продуктам за неделю:" in mgr
    assert "Трек КЛУ" in mgr and "Книга ЛУ" not in mgr      # одно название, как бы продукт ни звался в кассе
    assert "Ожидают постановки плана на новую неделю (1): Орлов П." in mgr
    assert "105 000 ₽" in mgr


def test_compact_morning_report_no_client_name_wall():
    today = date(2026, 12, 15)   # вторник, вчера = пн 14.12, неделя = Сб 12.12 - Пт 18.12
    clients_yulia = [Lead(row=5 + i, number=str(i + 1), name=f"Клиент {i}",
                          touches=[Touch(1, date(2026, 12, 1), "")])
                     for i in range(30)]
    clients_yulia.append(Lead(row=40, number="31", name="Отложенный Лид",
                              status="Новый контакт", next_date=today + timedelta(days=20)))
    tab_yulia = PartnerTab(name="Петрова Анна", clients=clients_yulia)
    tab_sergey = PartnerTab(
        name="Орлов Пётр",
        clients=[Lead(row=5, number="1", name="Активный Лид", next_date=date(2026, 12, 18),
                      touches=[Touch(1, date(2026, 12, 14), "привлечение", 40)])],
        days={date(2026, 12, 14): DayPlan(date(2026, 12, 14), {}, {"attract": 0.7})},
    )
    tab_lena = PartnerTab(name="Новикова Дарья", clients=[])
    tabs = [tab_yulia, tab_sergey, tab_lena]
    st_list = [compute_partner(t, today) for t in tabs]
    tabs_by_name = {t.name: t for t in tabs}
    money_items = [
        ["Дата", "Партнёр", "Продукт", "Пришло, ₽", "Ступень"],
        [date(2026, 12, 13), "Орлов Пётр", "Книга ЛУ", 5000, "вход"],
        [date(2026, 12, 14), "Орлов Пётр", "Пакет ментора", 95000, "пакет"],
    ]
    money_items.append([date(2026, 12, 14), "", "Встреча года: Организационный взнос", 1500, ""])
    money_items.append([date(2026, 12, 7), "Орлов Пётр", "Книга ЛУ", 5000, "вход"])       # те же дни прошлой недели
    plan = {"first_touches": 4, "repeat_touches": 2, "source": "bot",
            "personal_sales": [{"product": "Книга ЛУ", "count": 2, "price": 5000, "total": 10000}]}
    text = render_managers_morning(st_list, tabs_by_name, today, money_items, "https://sheet",
                                   tab_urls={"Орлов Пётр": "https://x/orlov"}, money_url="https://x/money",
                                   plans_by_partner={"Орлов Пётр": plan, "Новикова Дарья": {"source": "month"}})
    assert "🗓 <b>Сводка за 14.12</b> · Сб 12.12 - Пт 18.12, день 3 из 7" in text
    # сначала деньги: вся касса, оргвзнос отдельно как регистрация, лицензия под единым названием
    assert "💳 Касса вчера: <b>96 500 ₽</b> · Лицензия 125 1 (95 000 ₽)" in text
    assert "💳 Касса за неделю: <b>101 500 ₽</b> 📈 было 5 000 ₽" in text
    assert "🎟 Регистрации на встречи (оргвзносы): вчера <b>1</b> на 1 500 ₽, за неделю 1 на 1 500 ₽" in text
    # план недели: продажи первыми, стрелка к тем же дням прошлой недели, потом кто сдал и кто нет
    assert "  Продажи: <b>2 из 2</b> · 100% 📈 было 1 (Трек КЛУ 1 из 2, Лицензия 125 1 из 0)" in text
    assert "  Первый контакт: <b>1 из 4</b> · 25% 📈 было 0" in text
    assert 'Сдали, 1: <a href="https://x/orlov">Орлов П.</a>' in text
    assert "Из цели месяца, 1: Новикова Д." in text and "Не сдали, 1: Петрова А." in text
    assert "👥 <b>Вчера работали, 1 из 3</b>" in text and "оплат 1, 95 000 ₽, первых контактов 1" in text
    assert "Без действий, 2: Петрова А., ○ Новикова Д." in text and "○ вкладка пустая" in text
    assert "⏳ Просрочен шаг у <b>30</b> клиентов из 32: Петрова А. 30" in text
    assert "Отодвинуты дальше 14 дней, 1: Петрова А. 1" in text
    assert text.endswith('🔗 <a href="https://sheet">Воронка</a> · <a href="https://x/money">Деньги</a>')
    assert "Клиент 0" not in text and "Отложенный Лид" not in text and "—" not in text
    assert len(text) < 1700


def test_weekly_plans_store_and_downline_aggregation(tmp_path):
    store = Store(str(tmp_path / "bot.db"))
    plan_child = {
        "week_start": "2026-12-19",
        "week_end": "2026-12-25",
        "partner": "Орлов Пётр",
        "first_touches": 8,
        "repeat_touches": 12,
        "personal_sales": [{"product": "Книга ЛУ", "count": 3, "price": 5000, "total": 15000}],
        "personal_total": 15000,
        "network_sales": [],
        "network_total": 0,
        "updated_at": "18.12.2026 18:05",
    }
    store.save_weekly_plan(plan_child)
    loaded = store.get_weekly_plan("2026-12-19", "Орлов Пётр")
    assert loaded["first_touches"] == 8 and loaded["personal_total"] == 15000

    down_items, down_tot = aggregate_downline_plans(store.get_weekly_plans("2026-12-19"), ["Орлов Пётр"])
    assert down_tot == 15000 and down_items[0]["count"] == 3

    msg = render_plan_message(loaded)
    assert "План на неделю (Сб 19.12 - Пт 25.12)" in msg
    assert "15 000 ₽" in msg

    rows = plans_sheet_rows(store.get_weekly_plans("2026-12-19"))
    assert rows[0][0] == "Неделя (Сб-Пт)" and rows[1][1] == "Орлов Пётр" and rows[1][5] == 15000


def test_admin_fresh_ref_lookup_picks_up_manual_transfer():
    clear_ref_cache()

    class FakeAdmin:
        def __init__(self):
            self.calls = 0

        def referrer(self, email: str):
            self.calls += 1
            return {"name": "Наставник 1" if self.calls == 1 else "Наставник 2", "email": "m@ex.com"}

    adm = FakeAdmin()
    now = datetime(2026, 12, 15, 10, 0, tzinfo=timezone(timedelta(hours=3)))
    r1 = lookup_referrers(adm, {"buyer@ex.com"}, now=now, fresh=False)
    r2 = lookup_referrers(adm, {"buyer@ex.com"}, now=now + timedelta(minutes=5), fresh=False)
    r3 = lookup_referrers(adm, {"buyer@ex.com"}, now=now + timedelta(minutes=5), fresh=True)
    assert r1["buyer@ex.com"]["name"] == "Наставник 1"
    assert r2["buyer@ex.com"]["name"] == "Наставник 1"     # из кэша
    assert r3["buyer@ex.com"]["name"] == "Наставник 2"     # fresh=True подхватил ручной перенос


def test_far_step_color_migration_updates_old_red_and_adds_purple():
    import json
    from bot.setup_sheet import far_step_color_requests

    tab = PartnerTab(name="Петрова Анна", status_col=8, next_date_col=4)
    old_rules = [
        {
            "booleanRule": {
                "condition": {
                    "type": "CUSTOM_FORMULA",
                    "values": [{"userEnteredValue": '=AND($B5<>"";$E5>TODAY()+7)'}],
                }
            }
        }
    ]
    reqs = far_step_color_requests(tab, 42, old_rules, ";")
    raw = json.dumps(reqs, ensure_ascii=False)
    assert '"updateConditionalFormatRule"' in raw
    assert 'OR($E5=\\"\\";$E5<TODAY())' in raw
    assert '"addConditionalFormatRule"' in raw
    assert '$E5>TODAY()+14' in raw

    # Повторный прогон при уже обновлённых правилах не делает лишних запросов
    migrated_rules = [
        {"booleanRule": {"condition": {"values": [{"userEnteredValue": '=AND($B5<>"";OR($E5="";$E5<TODAY()))'}]}}},
        {"booleanRule": {"condition": {"values": [{"userEnteredValue": '=AND($B5<>"";$E5>TODAY()+14)'}]}}},
    ]
    assert far_step_color_requests(tab, 42, migrated_rules, ";") == []


def test_plan_handler_callbacks_are_callable_coroutines():
    import inspect
    from bot.weekly_plan import build_plan_handler

    conv = build_plan_handler(lambda *a: None, lambda *a: None)
    handlers = list(conv.entry_points) + [h for hs in conv.states.values() for h in hs] + list(conv.fallbacks)
    assert handlers
    for h in handlers:
        assert callable(h.callback), f"Handler callback is not callable: {h}"
        assert inspect.iscoroutinefunction(h.callback), f"Handler callback is not async function: {h}"


def test_target_product_without_payment_status_not_counted_as_deal_or_purchase():
    from bot.money import Products, funnel_deals
    from bot.products import Product, update_purchases

    tab = PartnerTab(
        name="Петрова Анна",
        clients=[
            Lead(row=5, number="1", name="Целевой Клиент", status="Новый контакт", product="Пакет ментора",
                 touches=[Touch(1, date(2026, 12, 14), "")]),
            Lead(row=6, number="2", name="Купивший Клиент", status="Купил Книгу ЛУ", product="Книга ЛУ",
                 touches=[Touch(1, date(2026, 12, 14), "")]),
        ],
    )
    prods = Products([Product("Пакет ментора", 125000.0, stage="пакет"), Product("Книга ЛУ", 5000.0, stage="вход")])
    deals = funnel_deals([tab], {}, prods, date(2026, 12, 15))
    assert [(d.client, d.product) for d in deals] == [("Купивший Клиент", "Книга ЛУ")]
    purchases = update_purchases([], "B", [tab], date(2026, 12, 15))
    assert [(c, p) for _, _, c, p, _ in purchases] == [("Купивший Клиент", "Книга ЛУ")]


def test_bot_guide_tab_content_and_formatting():
    from bot.guide import BOT_GUIDE, BOT_GUIDE_TAB, bot_guide_requests, bot_guide_values
    from bot.workbook import SERVICE_TABS

    assert BOT_GUIDE_TAB in SERVICE_TABS
    vals = bot_guide_values()
    assert vals[0][0].startswith("Бот «Пульс партнёрской сети»")
    joined = " ".join(r[0] for r in vals)
    assert "/plan" in joined and "/mine" in joined and "/join" in joined
    assert all("—" not in text for _, text in BOT_GUIDE)
    reqs = bot_guide_requests(10)
    assert len(reqs) == 2 + len(BOT_GUIDE)


def test_prev_sat_fri_week_and_myweek_period_hours():
    from bot.main import _wants_prev_week

    for offset in range(7):
        d = date(2026, 12, 19) + timedelta(days=offset)
        assert prev_sat_fri_week(d) == (date(2026, 12, 12), date(2026, 12, 18))

    assert _wants_prev_week(["прошл"]) is True
    assert _wants_prev_week(["прошлая"]) is True
    assert _wants_prev_week(["prev"]) is True
    assert _wants_prev_week(["-1"]) is True
    assert _wants_prev_week([]) is False
    assert _wants_prev_week(["тек"]) is False

    prev_s, prev_e = date(2026, 12, 12), date(2026, 12, 18)
    cur_s, cur_e = date(2026, 12, 19), date(2026, 12, 25)
    tab = PartnerTab(
        name="Петрова Анна",
        clients=[
            Lead(row=5, number="1", name="Котова Вера",
                 touches=[Touch(1, date(2026, 12, 14), ""), Touch(2, date(2026, 12, 17), "")]),
        ],
        days={
            date(2026, 12, 14): DayPlan(date(2026, 12, 14), {}, {"attract": 2.0, "warmup": 1.0}),
            date(2026, 12, 17): DayPlan(date(2026, 12, 17), {}, {"warmup": 0.5}),
        },
    )
    st = compute_partner(tab, date(2026, 12, 20))
    assert period_hours(tab, prev_s, prev_e) == {"attract": 2.0, "warmup": 1.5}
    assert period_hours(tab, cur_s, cur_e) == {}

    prev_report = render_partner_weekly(st, tab, prev_s, prev_e)
    assert "Недельный отчёт (Сб 12.12 - Пт 18.12)" in prev_report
    assert "Первый контакт: <b>1</b>" in prev_report
    assert "Повторное касание: <b>1</b>" in prev_report
    assert "Время за неделю: привлечение 2 · прогрев 1,5 · закрытие 0 ч" in prev_report

    cur_report = render_partner_weekly(st, tab, cur_s, cur_e)
    assert "Недельный отчёт (Сб 19.12 - Пт 25.12)" in cur_report
    assert "Первый контакт: <b>0</b>" in cur_report
    assert "Время за неделю" not in cur_report


def test_plans_all_reconciliation_and_next_week():
    from bot.main import _PLAN_ALL_RE, _plan_all_mode
    from bot.partner_tree import SaleLine, TurnoverSummary, render_plans_all
    import re

    start, end = date(2026, 12, 19), date(2026, 12, 25)
    today = date(2026, 12, 23)                      # среда, 5-й день недели Сб-Пт
    tab_anna = PartnerTab(
        name="Петрова Анна", next_date_col=4,
        clients=[
            Lead(row=5, number="1", name="Котова Вера",
                 touches=[Touch(1, date(2026, 12, 20), ""), Touch(2, date(2026, 12, 22), "")]),
            # касание в четверг: на среду в факт ещё не идёт
            Lead(row=6, number="2", name="Лисина Ада", touches=[Touch(1, date(2026, 12, 24), "")]),
        ],
    )
    tab_orlov = PartnerTab(name="Орлов Пётр", clients=[
        Lead(row=5, number="1", name="Зуев Марк", touches=[Touch(1, date(2026, 12, 21), "")])])
    stats = [compute_partner(tab_anna, today), compute_partner(tab_orlov, today)]
    tabs = {"Петрова Анна": tab_anna, "Орлов Пётр": tab_orlov}
    plan = {"partner": "Петрова Анна", "first_touches": 10, "repeat_touches": 5,
            "personal_sales": [{"product": "Книга ЛУ", "count": 7, "price": 5000, "total": 35000},
                               {"product": "Профессия 95", "count": 1, "price": 95000, "total": 95000}],
            "personal_total": 130000, "network_sales": [], "network_total": 0}
    turn = {"Петрова Анна": TurnoverSummary(
        "Петрова Анна", personal_lines=[SaleLine("Трек КЛУ", 1, 5000, 5000)], personal_count=1, personal_total=5000)}

    urls = {"Петрова Анна": "https://x/anna", "Орлов Пётр": "https://x/orlov"}
    cur = render_plans_all(stats, tabs, start, end, today, {"Петрова Анна": plan}, turn,
                           tab_urls=urls, report_url="https://x/svodka?a=1&b=2")
    # заголовок ведёт на «Сводку», каждое ФИО на вкладку партнёра
    assert '<b><a href="https://x/svodka?a=1&amp;b=2">План и факт на 23.12, среда</a></b>' in cur
    assert "день 5 из 7" in cur
    assert 'план сдали 1 из 2: <a href="https://x/anna">Петрова А.</a>' in cur
    assert '<b><a href="https://x/anna">Петрова Анна</a></b> · 12%' in cur          # 1 продажа из 8, касания не в счёт
    assert "↓ Первый контакт: <b>1 из 10</b> · 10%" in cur        # к 5-му дню ждём 71% плана
    assert "Деньги по плану: <b>5 000 из 130 000 ₽</b> · 4% (только у кого есть план)" in cur
    assert "↓ <b>Отстают от плана · 1</b>" in cur
    assert "↓ Повторное касание: <b>1 из 5</b> · 20%" in cur and "↓ Трек КЛУ: <b>1 из 7</b> · 14%" in cur
    assert "↓ Профессия 95: <b>0 из 1</b> · 0%" in cur
    assert "↓ Выполнение общее плана: <b>1 из 8</b> · 12%" in cur
    assert "1-й контакт <b>10/1</b> (10%) · повт. <b>5/1</b> (20%)" in cur            # план/факт (конверсия)
    assert "Трек КЛУ <b>7/1</b> (14%) · Профессия 95 <b>1/0</b> (0%)" in cur
    assert "     Неделя: 1-й контакт <b>10/1</b>" in cur and "Месяц:" not in cur       # цели месяца нет: строки нет
    stats[0].goals, stats[0].results = {"leads": 30, "c5000": 10}, {"leads": 20, "rep": 25}
    both = render_plans_all(stats, tabs, start, end, today, {"Петрова Анна": plan}, turn)
    assert "     Месяц: 1-й контакт <b>30/20</b> (67%) · повт. <b>0/25</b> · Трек КЛУ <b>10/0</b> (0%)" in both
    stats[0].goals, stats[0].results = {}, {}
    assert "· <b>Без плана · 1</b>" in cur
    assert '<a href="https://x/orlov">Орлов П.</a>: 1-й контакт 0/1 · повт. 0/0' in cur   # плана нет: 0/факт
    assert "Цифры идут как план/факт" in cur
    from bot.partner_tree import _aggregate_sales, cash_summary
    week_cash = [["Дата", "Партнёр", "Продукт", "Пришло, ₽", "Ступень"],
                 [date(2026, 12, 20), "Орлов Пётр", "Трек КЛУ", 5000, "вход"],
                 [date(2026, 12, 21), "", "Подписка в бизнес-клуб", 8500, "подписка"],
                 [date(2026, 12, 22), "Петрова Анна", "Встреча года: Организационный взнос", 1500, ""],
                 [date(2026, 12, 30), "Петрова Анна", "Трек КЛУ", 5000, "вход"]]
    cs = cash_summary(week_cash, start, today)
    assert cs == {"total": 15000, "sales": (1, 5000), "subs": (1, 8500), "fees": (1, 1500)}
    # оргвзнос под названием встречи продажей не считается
    assert _aggregate_sales(week_cash[1:], {"петрова анна"}, start, today)[1:] == (0, 0)
    with_cash = render_plans_all(stats, tabs, start, end, today, {"Петрова Анна": plan}, turn, cash=cs)
    assert ("Касса за неделю, вся сеть: <b>15 000 ₽</b> · продажи 5 000 ₽ (1) · подписки 8 500 ₽ (1) · "
            "оргвзносы 1 500 ₽ (1)") in with_cash
    assert render_plans_all(stats, tabs, start, end, today, {"Петрова Анна": plan}, turn,
                            money_url="https://x/money").endswith('<a href="https://x/money">Открыть таблицу «Деньги»</a>')
    assert "—" not in cur
    # без ссылок текст остаётся тем же, только без тегов <a>
    plain = render_plans_all(stats, tabs, start, end, today, {"Петрова Анна": plan}, turn)
    assert "<a " not in plain and "план сдали 1 из 2: Петрова А." in plain

    nxt = render_plans_all(stats, tabs, date(2026, 12, 26), date(2027, 1, 1), today, {"Петрова Анна": plan})
    assert "Планы на следующую неделю" in nxt and "10/1" not in nxt and "план/факт" not in nxt
    assert "Неделя: 1-й контакт <b>10</b> · повт. <b>5</b> · продажи <b>8</b> на 130 000 ₽" in nxt
    assert "Трек КЛУ 7, Профессия 95 1" in nxt and "Не сдали план · 1" in nxt

    past = render_plans_all(stats, tabs, start, end, date(2026, 12, 27), {"Петрова Анна": plan}, turn)
    assert "за прошлую неделю" in past and "1-й контакт <b>10/2</b> (20%)" in past and "Знак считает темп" not in past
    assert "Цифры идут как план/факт" in past

    for text, mode in [("/plan_all", "cur"), ("/plan-all прошлая", "prev"), ("/plan all след", "next"),
                       ("/planall@pulse_bot next", "next"), ("/plan_all@pulse_bot прошл", "prev")]:
        assert re.search(_PLAN_ALL_RE, text), text
        assert _plan_all_mode(text) == mode, text
    assert not re.search(_PLAN_ALL_RE, "/plan") and not re.search(_PLAN_ALL_RE, "/plan allegro")


def test_funnel_names_and_steps():
    from bot.funnel import plan_products, sales_by_step, step_of, title_of
    from bot.partner_tree import SaleLine

    assert title_of("Книга ЛУ", 5000) == title_of("«Игра в себя» с личным ментором", 5000) == "Трек КЛУ"
    # «Ментор» из кассы это лицензия при любой сумме; профессия считается только под своим именем
    assert title_of("Ментор", 90000) == title_of("Пакет ментора", 95000) == title_of("Ментор", 120000) == "Лицензия 125"
    assert title_of("Профессия 95", 95000) == title_of("Профессия", 0) == "Профессия 95"
    assert title_of("Пакет Старшего Ментора", 280000) == "Пакет Старшего Ментора"
    assert step_of("Пакет Ведущего Ментора", 650000) == "c240"
    for other in ("Оргвзнос", "Метапрофессия: Организационный взнос", "Подписка партнёра", "Женская баня",
                  "Пакет младшего партнёра"):
        assert step_of(other, 1500) is None, other
    names = [n for n, _ in plan_products([("Пакет ментора", 95000.0), ("Пакет Старшего Ментора", 280000.0),
                                          ("Книга ЛУ", 5000.0), ("Киноразбор", 3000.0)])]
    assert names == ["Трек КЛУ", "Профессия 95", "Лицензия 125", "Киноразбор"]      # пакеты от 280 в план не предлагаем

    three = [{"product": "Книга ЛУ", "count": 3, "price": 5000}]
    assert sales_by_step(three, []) == ([("Трек КЛУ", 3, 0)], 3, 0)
    # билет на встречу план по треку не закрывает, пока его самого нет в плане
    ticket = [SaleLine("Киноразбор", 2, 3000, 6000)]
    assert sales_by_step(three, ticket) == ([("Трек КЛУ", 3, 0)], 3, 0)
    assert sales_by_step([{"product": "Киноразбор", "count": 4, "price": 3000}], ticket)[1:] == (4, 2)


def test_month_block_written_from_cash(tmp_path):
    """Продажи месяца в блоке идут из кассы: статус без оплаты план не закрывает."""
    from bot.results import write_month
    from bot.store import Store

    class Resp:
        def raise_for_status(self):
            pass

    class FakeSheet:
        id = "B"

        def __init__(self):
            self.s, self.data = self, []

        def sep(self):
            return ";"

        def post(self, url, json, timeout):
            assert json["valueInputOption"] == "USER_ENTERED"
            self.data = {d["range"]: d["values"][0] for d in json["data"]}
            return Resp()

    today = date(2026, 12, 24)
    tab = PartnerTab(name="Петрова Анна", month_col=8, goals={"c5000": 3}, clients=[
        Lead(row=5, number="1", name="Котова Вера", status="Купил Книгу ЛУ",
             touches=[Touch(1, date(2026, 12, 2), ""), Touch(2, date(2026, 12, 9), "")])])
    head = ["Дата", "Партнёр", "Продукт", "Пришло, ₽", "Ступень"]
    store, sh = Store(str(tmp_path / "t.db")), FakeSheet()
    write_month(sh, store, "B", [tab], today, [head, [date(2026, 11, 30), "Петрова Анна", "Книга ЛУ", 5000, "вход"]])
    assert tab.results == {"leads": 1, "rep": 1, "c5000": 0, "c95": 0, "c125": 0, "c240": 0}
    row = sh.data["'Петрова Анна'!J3:O3"]
    assert row[0] == '=1&IF(N(J2)>0;" · "&ROUND(100*1/J2)&"%";"")' and row[-1].startswith("=0&IF(N(O2)>0;")

    write_month(sh, store, "B", [tab], today, [head, [date(2026, 12, 10), "Петрова Анна", "Ментор", 120000, "пакет"],
                                               [date(2026, 12, 11), "Петрова Анна", "Оргвзнос", 1500, "оргвзнос"]])
    assert tab.results["c125"] == 1 and sh.data["'Петрова Анна'!J3:O3"][-1].startswith("=1&IF(")
    assert "'Петрова Анна'!P1" not in sh.data
    # первая продажа пакета от 280: бот ставит подпись справа, по ней блок соберётся с новой колонкой
    write_month(sh, store, "B", [tab], today, [head, [date(2026, 12, 12), "Петрова Анна", "Пакет Старшего Ментора",
                                                      280000, "пакет"]])
    assert sh.data["'Петрова Анна'!P1"] == ["Пакет 280 и выше"]
    # цель месяца складывается из планов недель этого месяца; план ноябрьской недели в декабрь не идёт
    for ws, we, first in (("2026-12-05", "2026-12-11", 4), ("2026-12-19", "2026-12-25", 6),
                          ("2026-11-28", "2026-12-04", 50)):
        store.save_weekly_plan({"week_start": ws, "week_end": we, "partner": "Петрова Анна", "first_touches": first,
                                "repeat_touches": 5, "personal_sales": [
                                    {"product": "Книга ЛУ", "count": 2, "price": 5000, "total": 10000},
                                    {"product": "Киноразбор", "count": 1, "price": 3000, "total": 3000}]})
    cash = [head, [date(2026, 12, 8), "Петрова Анна", "Книга ЛУ", 5000, "вход"],
            [date(2026, 12, 15), "Петрова Анна", "Книга ЛУ", 5000, "вход"]]       # 15.12: неделя без плана
    write_month(sh, store, "B", [tab], today, cash)
    # касания: цель это сумма планов недель. Трек: на вкладке своя цель 3, она главнее суммы планов (4)
    assert sh.data["'Петрова Анна'!J2:N2"] == [10, 10, 3, "", ""] and tab.goals == {"leads": 10, "rep": 10, "c5000": 3}
    # факт касаний только за недели с планом: первое касание 02.12 было до них, повторное 09.12 внутри
    row = sh.data["'Петрова Анна'!J3:O3"]
    assert row[0] == '=0&IF(N(J2)>0;" · "&ROUND(100*0/J2)&"%";"")&" (за месяц 1)"'
    assert row[1] == '=1&IF(N(K2)>0;" · "&ROUND(100*1/K2)&"%";"")'               # совпало с месяцем: без скобок
    assert row[2] == '=2&IF(N(L2)>0;" · "&ROUND(100*2/L2)&"%";"")'               # своя цель месяца: факт за весь месяц
    assert tab.results["c5000"] == 2 and tab.results["leads"] == 0
    assert json.loads(store.get_setting("manual_goals:B:2026-12"))["Петрова Анна"] == {"c5000": 3}
    # партнёр стёр свою цель: трек возвращается к сумме планов недель, факт снова за недели с планом
    tab.goals = {"leads": 10, "rep": 10}
    write_month(sh, store, "B", [tab], today, cash)
    assert sh.data["'Петрова Анна'!J2:N2"] == [10, 10, 4, "", ""]
    assert sh.data["'Петрова Анна'!J3:O3"][2].endswith('&" (за месяц 2)"') and tab.results["c5000"] == 1
    write_month(sh, store, "B", [tab], today, [head, [date(2026, 12, 8), "Петрова Анна", "Пакет Старшего Ментора",
                                                      280000, "пакет"]])
    write_month(sh, store, "B", [tab], today, [])          # касса не прочиталась: продажи остаются прежними
    assert tab.results["c240"] == 1
    tab.month_ok, sh.data = False, None                    # блок под старыми подписями: не пишем мимо колонок
    write_month(sh, store, "B", [tab], today, [head])
    assert sh.data is None


def test_week_plan_from_month_goal(tmp_path):
    """Своя цель месяца на вкладке раскладывается по неделям: остаток делится на оставшиеся недели."""
    from bot.results import week_plans
    from bot.store import Store

    store = Store(str(tmp_path / "t.db"))
    store.set_setting("manual_goals:B:2026-12", json.dumps({"Петрова Анна": {"leads": 30, "c5000": 10, "c95": 1},
                                                           "Орлов Пётр": {"leads": 8}}))
    anna = PartnerTab(name="Петрова Анна", clients=[
        Lead(row=5 + i, number=str(i), name=f"Клиент {i}", touches=[Touch(1, date(2026, 12, 3 + i), "")])
        for i in range(20)])                                        # 16 первых контактов до 19.12
    orlov = PartnerTab(name="Орлов Пётр", clients=[])
    store.save_weekly_plan({"week_start": "2026-12-19", "week_end": "2026-12-25", "partner": "Орлов Пётр",
                            "first_touches": 2, "repeat_touches": 0, "personal_sales": []})
    money = [["Дата", "Партнёр", "Продукт", "Пришло, ₽", "Ступень"],
             [date(2026, 12, 10), "Петрова Анна", "Книга ЛУ", 5000, "вход"]]
    plans = week_plans(store, [("B", [anna, orlov])], date(2026, 12, 19), date(2026, 12, 25), money)
    p = plans["Петрова Анна"]
    assert p["source"] == "month" and p["first_touches"] == 7      # (30 - 16) на две недели: 19.12 и 26.12
    assert [(x["product"], x["count"]) for x in p["personal_sales"]] == [("Трек КЛУ", 5), ("Профессия 95", 1)]
    assert plans["Орлов Пётр"]["first_touches"] == 2 and plans["Орлов Пётр"]["source"] == "bot"   # свой план главнее


def test_week_sheet_relayout_when_columns_change(monkeypatch):
    from bot import setup_sheet
    from bot.partner_tree import WEEK_COLUMNS, WEEK_HEAD, WEEK_MAIN
    batches = []

    class Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return {"sheets": [{"properties": {"sheetId": 7, "gridProperties": {"columnCount": 37}},
                                "conditionalFormats": [{}, {}, {}]}]}

    class FakeSheet:
        head = ["Партнёр", "Старая колонка"]
        id = "sid"

        def __init__(self, *a):
            self.s = self

        def get(self, *a, **k):
            return Resp()

        def tabs(self):
            return {"Итоги недели, новый": 7}

        def get_values(self, rng):
            return [self.head]

        def batch(self, reqs):
            batches.append(reqs)

        def clear(self, rng):
            pass

        def put(self, *a, **k):
            pass

    monkeypatch.setattr(setup_sheet, "Sheet", FakeSheet)
    args = (None, "sid", "Итоги недели, новый", ["неделя"], WEEK_COLUMNS, [["Вся сеть"]], WEEK_MAIN)
    setup_sheet.write_week_sheet(*args)
    kinds = [next(iter(r)) for r in batches[0]]
    assert batches[0][0]["appendDimension"]["length"] == len(WEEK_HEAD) - 37
    assert kinds[1:3] == ["unmergeCells", "repeatCell"] and kinds.count("deleteConditionalFormatRule") == 3
    FakeSheet.head = list(WEEK_HEAD)
    setup_sheet.write_week_sheet(*args)
    assert len(batches) == 1                               # колонки те же: оформление не трогаем


def test_split_rich_keeps_links_under_telegram_limits():
    """Telegram берёт не больше 100 элементов разметки на сообщение: длинный список со ссылками делим."""
    from bot.network import split_rich
    import re

    short = "<b>Заголовок</b>\nстрока"
    assert split_rich(short) == [short]
    lines = [f'<b><a href="https://docs.google.com/spreadsheets/d/x/edit#gid={i}">Партнёр {i}</a></b> · 50%'
             for i in range(120)]
    chunks = split_rich("\n".join(lines))
    assert len(chunks) == 3
    assert all(len(re.findall(r"<(?:b|i|a)\b", c)) <= 90 for c in chunks)
    assert "\n".join(chunks) == "\n".join(lines)
    long_plain = "\n".join("слово " * 50 for _ in range(30))          # 9000 знаков без разметки
    assert all(len(c) <= 3800 for c in split_rich(long_plain))


def test_week_sheet_rows_plan_fact_and_arrows():
    """Лист «Итоги недели, новый»: люди на этапах, план и факт, стрелка к тем же дням прошлой недели."""
    from bot.partner_tree import NO_PLAN, WEEK_COLUMNS, WEEK_HEAD, WEEK_MAIN, stage_counts, trend, week_sheet_rows
    from bot.workbook import SERVICE_TABS, WEEK_TAB

    assert WEEK_TAB in SERVICE_TABS and len(WEEK_HEAD) == 50 and WEEK_HEAD[WEEK_MAIN] == "Активность, %"
    assert (trend(3, 1), trend(1, 3), trend(2, 2), trend(0, 0)) == ("▲ 2", "▼ 2", "=", "")
    assert trend(0, 15000, rub=True) == "▼ 15 000"

    start, today = date(2026, 12, 19), date(2026, 12, 22)        # вторник, 4-й день недели Сб-Пт
    tab_anna = PartnerTab(
        name="Петрова Анна",
        clients=[
            Lead(row=5, number="1", name="Котова Вера", stage="Прогрев", next_date=date(2026, 12, 24),
                 touches=[Touch(1, date(2026, 12, 13), ""), Touch(2, date(2026, 12, 20), "")]),
            Lead(row=6, number="2", name="Лисина Ада", stage="привлечение",
                 touches=[Touch(1, date(2026, 12, 21), "")]),
            Lead(row=7, number="3", name="Зуев Марк", touches=[Touch(1, date(2026, 12, 14), "")]),
            # касание в четверг в факт на вторник не идёт
            Lead(row=8, number="4", name="Гусев Семён", stage="Закрытие", next_date=date(2026, 12, 24),
                 touches=[Touch(1, date(2026, 12, 1), ""), Touch(2, date(2026, 12, 24), "")]),
        ],
        days={date(2026, 12, 20): DayPlan(date(2026, 12, 20), {}, {"warmup": 0.5}),
              date(2026, 12, 16): DayPlan(date(2026, 12, 16), {}, {"warmup": 1.0})},
    )
    tab_orlov = PartnerTab(name="Орлов Пётр", clients=[])
    stats = [compute_partner(tab_orlov, today), compute_partner(tab_anna, today)]
    assert stage_counts(stats[1].active) == {"attract": 1, "warmup": 1, "close": 1, "none": 1}
    money = [["Дата", "Партнёр", "Продукт", "Пришло, ₽", "Ступень"],
             [date(2026, 12, 21), "Петрова Анна", "Книга ЛУ", 5000, "вход"],
             [date(2026, 12, 21), "Петрова Анна", "Оргвзнос", 1500, "оргвзнос"],
             [date(2026, 12, 14), "Петрова Анна", "Книга ЛУ", 5000, "вход"],
             [date(2026, 12, 15), "Петрова Анна", "Книга ЛУ", 5000, "вход"],
             [date(2026, 12, 17), "Петрова Анна", "Книга ЛУ", 5000, "вход"],     # позже вторника: не сравниваем
             [date(2026, 12, 20), "Орлов Пётр", "Пакет ментора", 95000, "пакет"]]
    plan = {"partner": "Петрова Анна", "first_touches": 10, "repeat_touches": 5,
            "personal_sales": [{"product": "Книга ЛУ", "count": 7, "price": 5000, "total": 35000}],
            "personal_total": 35000, "network_sales": [], "network_total": 0}
    rows = week_sheet_rows(stats, {"Петрова Анна": tab_anna, "Орлов Пётр": tab_orlov}, start, today,
                           {"Петрова Анна": plan}, money, PartnerTree({"Орлов Пётр": "Петрова Анна"}))
    assert all(len(r) == len(WEEK_HEAD) for r in rows)
    net, anna, orlov = rows                              # сначала сеть, потом сдавшие план
    assert anna[:9] == ["Петрова Анна", 4, 2, 50, "1 из 4", 1, 1, 1, 1]
    assert anna[9:13] == [10, 1, "10%", "▼ 1"]           # первый контакт: было 2 за Сб-Вт прошлой недели
    assert anna[13:17] == [5, 1, "20%", "▲ 1"]           # повторное касание
    assert anna[17:20] == [7, 1, "14%"]                  # Трек КЛУ (в кассе и в плане «Книга ЛУ»)
    assert anna[20:26] == [0, 0, ""] * 2                 # профессии и лицензии нет ни в плане, ни в кассе
    assert anna[26:30] == [7, 1, "14%", "▼ 1"]           # общий план, шт: оргвзнос не в штуках
    assert anna[30:33] == [35000, 5000, "▼ 5 000"]
    assert anna[33:38] == [0, 1, 0, 95000, "▲ 95 000"]   # сетка: продажа Орлова
    assert orlov[9] == NO_PLAN and orlov[26] == NO_PLAN and orlov[33:38] == [""] * 5
    assert orlov[23:26] == [NO_PLAN, 1, ""]              # «Пакет ментора» это лицензия; без плана конверсии нет
    assert orlov[27:30] == [1, "", "▲ 1"]
    assert "Пакет 280 и выше" not in WEEK_HEAD and not any("280" in g for g, _ in WEEK_COLUMNS)
    assert net[0] == "Вся сеть, партнёров: 2" and net[1:4] == [4, 2, 50]
    assert net[9:13] == [10, 1, "10%", "▼ 1"] and net[30:33] == [35000, 100000, "▲ 90 000"]
    assert net[26:30] == [7, 2, "14%", "="]              # процент сети по сдавшим план: продажа Орлова его не поднимает
    assert not any("—" in str(x) for r in rows for x in r)


def test_week_sheet_format_and_write(monkeypatch):
    from bot import setup_sheet
    from bot.partner_tree import WEEK_COLUMNS, WEEK_HEAD, WEEK_MAIN

    reqs = setup_sheet.week_sheet_format_requests(77, WEEK_COLUMNS, WEEK_MAIN)
    merges = [r["mergeCells"]["range"] for r in reqs if "mergeCells" in r]
    assert (merges[0]["startColumnIndex"], merges[0]["endColumnIndex"]) == (1, 5)     # «Работа с базой»
    assert all(m["startRowIndex"] == 1 for m in merges) and merges[-1]["endColumnIndex"] == len(WEEK_HEAD)
    rules = [r["addConditionalFormatRule"]["rule"]["booleanRule"]["condition"] for r in reqs
             if "addConditionalFormatRule" in r]
    assert {c["values"][0]["userEnteredValue"] for c in rules} == {"▲", "▼", "нет"}

    calls = []

    class FakeSheet:
        def __init__(self, *a):
            pass

        def tabs(self):
            return {"Оглавление": 1, "Итоги недели": 2, "Сводка": 3}

        def add_tab(self, title, index=None, rows=300, cols=26):
            calls.append(("add", title, index, cols))
            return 77

        def batch(self, reqs):
            calls.append(("batch", len(reqs)))

        def clear(self, rng):
            calls.append(("clear", rng))

        def put(self, rng, values, raw=False):
            calls.append(("put", rng, values, raw))

    monkeypatch.setattr(setup_sheet, "Sheet", FakeSheet)
    setup_sheet.write_week_sheet(None, "sid", "Итоги недели, новый", ["неделя", "пояснение"], WEEK_COLUMNS,
                                 [["Вся сеть"] + [""] * 49], WEEK_MAIN, after="Итоги недели")
    assert calls[0] == ("add", "Итоги недели, новый", 2, 50)          # встаёт сразу за старым листом
    assert calls[2] == ("clear", "'Итоги недели, новый'!A1:AX400")    # чистит только свой лист
    put = calls[3]
    assert put[1] == "'Итоги недели, новый'!A1" and put[3] is True
    assert put[2][0] == ["неделя", "пояснение"] and put[2][2] == WEEK_HEAD
    assert put[2][1][1] == "Работа с базой" and put[2][1][2] == "" and put[2][1][9] == "Первый контакт"


def test_managers_weekly_arrows_and_transfers():
    from bot.money import WHY_NO_PAYMENT, WHY_POINTS

    start, end = date(2026, 12, 12), date(2026, 12, 18)
    tab = PartnerTab(name="Петрова Анна", clients=[
        Lead(row=5, number="1", name="Котова Вера", touches=[Touch(1, date(2026, 12, 14), "")]),
        Lead(row=6, number="2", name="Лисина Ада", touches=[Touch(1, date(2026, 12, 15), "")]),
        Lead(row=7, number="3", name="Зуев Марк",
             touches=[Touch(1, date(2026, 12, 6), ""), Touch(2, date(2026, 12, 8), ""), Touch(3, date(2026, 12, 9), "")]),
    ])
    money = [["Дата", "Партнёр", "Продукт", "Пришло, ₽", "Ступень"],
             [date(2026, 12, 14), "Петрова Анна", "Книга ЛУ", 5000, "вход"],
             [date(2026, 12, 7), "Петрова Анна", "Пакет ментора", 95000, "пакет"]]
    st = compute_partner(tab, end)
    turn = {"Петрова Анна": compute_turnover("Петрова Анна", start, end, money)}
    moved = [[date(2026, 12, 16), "Петрова Анна", "Лесная Олеся", "Книга ЛУ", 5000.0, WHY_NO_PAYMENT],
             [date(2026, 12, 17), "Петрова Анна", "Олег", "Подписка", 8500.0, WHY_POINTS],
             [date(2026, 12, 17), "Чужой Партнёр", "Икс", "Книга ЛУ", 5000.0, WHY_NO_PAYMENT],
             [date(2026, 12, 2), "Петрова Анна", "Игрек", "Книга ЛУ", 5000.0, WHY_NO_PAYMENT]]
    text = render_managers_weekly([st], {"Петрова Анна": tab}, start, end, turn, money_items=money,
                                  today=end, transfers=moved)
    assert "Первых касаний: <b>2</b> 📈 было 1 | Повторных касаний: <b>0</b> 📉 было 2" in text
    assert "Продаж по сети: <b>1 шт</b> = на <b>5 000 ₽</b> 📉 было 95 000 ₽" in text
    assert ("Переводы и перезачёты: <b>2</b> на 13 500 ₽, в продажи и сумму не входят "
            "(без оплаты в кассе 1, баллами 1)") in text
    assert "<b>Петрова Анна</b>: 1-е: 2 📈 | повт: 0 📉 | продаж: 1 (5 000 ₽) 📉" in text
    assert "—" not in text
    # в середине недели сравниваем с теми же днями прошлой: Сб-Пн 12-14.12 против Сб-Пн 05-07.12
    mid = render_managers_weekly([st], {"Петрова Анна": tab}, start, end, turn, money_items=money,
                                 today=date(2026, 12, 14))
    assert "Первых касаний: <b>1</b> = | Повторных касаний: <b>0</b>\n" in mid
    # без денег стрелок у продаж нет, остальное работает
    bare = render_managers_weekly([st], {"Петрова Анна": tab}, start, end, turn)
    assert "Продаж по сети: <b>1 шт</b> на <b>5 000 ₽</b>" in bare and "Переводы" not in bare


def test_waiting_refund_is_shown_to_partner(tmp_path):
    """Отмена без возврата: не просим отметить оплату, показываем в отчётах и справа от «Мой месяц»."""
    from bot.partner_tree import parse_money_sheet_snapshot
    from bot.results import write_month
    from bot.store import Store
    today = date(2026, 12, 24)
    head = ["Дата оплаты", "Плательщик", "Почта", "Товар", "Сумма, ₽", "Деньгами, ₽", "Баллами, ₽", "Статус",
            "№ покупки", "Партнёр", "Источник", "Сверка", "Продукт", "Тип"]
    row = lambda who, status, check: ["23.12.2026", who, "", "Книга ЛУ", 0, 0, 0, status, "1", "Петрова Анна",
                                      "админка", check, "Книга ЛУ", "перевод/перезачёт"]

    class Snap:
        def get_values(self, rng):
            if rng.startswith("'Касса'"):
                return [head, row("Вера", "ждёт возврата 5 000 ₽", ""), row("Олег", "ждёт возврата 5 000 ₽", MATCHED),
                        row("Инна", "оплачена", MATCHED)]
            return [["Дата"]]

    _, cash, tree, _ = parse_money_sheet_snapshot(Snap(), today)
    assert [c.payer for c in cash] == ["Вера", "Олег"]
    t = compute_turnover("Петрова Анна", today, today, [head], tree, cash)
    assert t.unmarked_cash == [] and len(t.waiting) == 2
    tab = PartnerTab(name="Петрова Анна", month_col=8)
    st = compute_partner(tab, today)
    for text in (render_partner_daily(st, tab, today, t),
                 render_partner_weekly(st, tab, today, today, t)):
        assert "Отмены, в продажи не входят:" in text and "Вера: Трек КЛУ, ждёт возврата 5 000 ₽" in text

    class Sh:
        id = "B"

        def __init__(self):
            self.s = self

        def sep(self):
            return ";"

        def post(self, url, json, timeout):
            self.data = {d["range"]: d["values"][0][0] for d in json["data"]}
            return self

        def raise_for_status(self):
            pass

    store, sh, cell = Store(str(tmp_path / "t.db")), Sh(), "'Петрова Анна'!P3"
    money = [head[:5], [today, "Петрова Анна", "Книга ЛУ", 5000, "вход"]]
    write_month(sh, store, "B", [tab], today, money, [])
    assert cell not in sh.data                       # своей пометки не было: чужую ячейку не трогаем
    write_month(sh, store, "B", [tab], today, money, cash[:1])
    assert sh.data[cell] == "Отмена. Вера: Трек КЛУ, ждёт возврата 5 000 ₽"
    write_month(sh, store, "B", [tab], today, [], None)
    assert cell not in sh.data                       # касса не прочиталась: пометка остаётся
    write_month(sh, store, "B", [tab], today, money, [])
    assert sh.data[cell] == ""                       # деньги вернули: пометку убрали
    write_month(sh, store, "B", [tab], today, money, [])
    assert cell not in sh.data
