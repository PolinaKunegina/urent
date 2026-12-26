"""Таблица «Деньги»: трекер → посещения и касса, сделки, конверсия, сверка. Имена вымышленные."""
from datetime import date

from bot.money import (MATCHED, TRANSFER, Cash, Deal, attendance_grid, mark_later, meeting_kind, money_rows,
                       parse_tracker_money, reconcile, transfer_rows)
from bot.partners import Directory, Partner

TODAY = date(2026, 12, 2)
DIR = Directory([Partner("Петрова Анна", aliases=["Аня Пе"]), Partner("Котов Олег")])
ROWS = [
    ["Дата", "Мероприятие", "Участник", "Статус", "Комментарий", "Списано", "№", "Оплачено", "Баллами", "Формат"],
    ["26.11", "Метапрофессия. Доход, 26.11, Citrus Hall", "Петрова Анна", "✅", "", "1 500", "847", "26.11 16:36", "0", "офлайн"],
    ["26.11", "Метапрофессия. Доход, 26.11, Citrus Hall", "Гость Анны Петровой", "✅", "", "1 500", "", "", "0"],
    ["24.11", "Встреча партнёров", "Аня Пе (Петрова Анна)", "", "", "0", "", "", "0", "онлайн"],
    ["24.11", "Встреча партнёров", "Котов Олег", "", "", "0", "", "", "0", "не был"],
    ["24.11", "Встреча партнёров", "Лисина Ада", "✅", "", "1 500", "850", "24.11 10:00", "500", "офлайн"],
]


def test_tracker_gives_partner_visits_and_cash():
    visits, cash = parse_tracker_money(ROWS, DIR, TODAY)
    assert [(v.day, v.partner, v.kind) for v in visits] == [
        (date(2026, 11, 26), "Петрова Анна", "Бизнес-встреча"),
        (date(2026, 11, 24), "Петрова Анна", "Продуктовая встреча")]
    assert [(c.number, c.amount, c.cash, c.points, c.partner, c.product) for c in cash] == [
        ("847", 1500, 1500, 0, "Петрова Анна", "Оргвзнос"), ("850", 1500, 1000, 500, "", "Оргвзнос")]
    assert cash[0].item == "Оргвзнос · 26.11 · Метапрофессия. Доход"


def test_meeting_kind_by_title_then_weekday():
    assert meeting_kind("Бизнес-вечер", date(2026, 11, 24)) == "Бизнес-встреча"
    assert meeting_kind("Встреча", date(2026, 11, 24)) == "Продуктовая встреча"     # вторник
    assert meeting_kind("Встреча", date(2026, 11, 26)) == "Бизнес-встреча"          # четверг


def test_conversion_and_reconcile():
    deals = [Deal(date(2026, 11, 10), "Петрова Анна", "Котова Вера", "Книга", 5000, stage="вход"),
             Deal(date(2026, 11, 20), "Петрова Анна", "Котова Вера", "Пакет ментора", 95000, stage="пакет"),
             Deal(date(2026, 11, 21), "Петрова Анна", "Орлов Пётр", "Пакет ментора", 95000, stage="пакет")]
    mark_later(deals)
    assert deals[0].later == "Пакет ментора · 20.11" and deals[1].later == ""
    cash = [Cash(date(2026, 11, 20), "Котова Вера", item="Пакет ментора", amount=93000, number="900"),
            Cash(date(2026, 11, 22), "Новикова Яна", item="Пакет ментора", amount=95000, number="901")]
    reconcile(deals, cash)
    assert (deals[1].paid, deals[1].paid_from, deals[1].check) == (93000, "касса", "✓")   # скидка видна
    assert deals[2].check.startswith("⚠ у партнёра продажа") and deals[2].paid is None   # денег не было
    assert cash[0].check == MATCHED and cash[1].check.startswith("⚠ деньги пришли")
    rows = money_rows(deals, cash)
    assert sum(r[3] for r in rows[1:]) == 93000 + 95000    # оплата 900 один раз, продажи без оплаты не в сумме


def test_attendance_grid_marks_and_totals():
    from bot.money import Visit
    vs = [Visit(date(2026, 11, 24), "Встреча", "Продуктовая встреча", "Петрова Анна"),
          Visit(date(2026, 11, 26), "Вечер", "Бизнес-встреча", "Петрова Анна")]
    g = attendance_grid(vs, ["Петрова Анна", "Котов Олег"])
    assert g[0] == ["Партнёр", "24.11 · продукт", "26.11 · бизнес", "Всего"]
    assert g[1] == ["Петрова Анна", "✓", "✓", 2] and g[2] == ["Котов Олег", "", "", 0]


def test_admin_purchase_to_cash():
    from bot.admin_api import purchase_to_cash
    item = {"id": 869, "numberLabel": "№869", "paidAt": "2026-12-02T06:00:00Z", "paymentStatus": "paid",
            "client": {"name": "Котов Олег", "email": "kotov@example.com"},
            "product": {"title": "Подписка партнёра"}, "price": "8500", "bonusSpent": "500",
            "referrer": {"name": "Аня Пе", "email": "anna@example.com"}}
    DIR.partners[0].emails = ["anna@example.com"]
    c = purchase_to_cash(item, DIR)
    assert (c.day, c.payer, c.item, c.amount, c.cash, c.points, c.number, c.partner, c.source) == (
        date(2026, 12, 2), "Котов Олег", "Подписка партнёра", 8500, 8000, 500, "869", "Петрова Анна", "админка")
    assert purchase_to_cash({**item, "paymentStatus": "pending"}, DIR) is None
    refunded = purchase_to_cash({**item, "paymentStatus": "refunded", "refundedAt": "x", "refundAmount": "8500"}, DIR)
    assert refunded.amount == 0 and refunded.status == "возвращена"


def test_manual_visit_edits_survive():
    from bot.money import Visit, keep_manual_visits
    bot_rows = [Visit(date(2026, 11, 24), "Встреча", "Продуктовая встреча", "Петрова Анна")]
    old = [["Дата", "Встреча", "Тип", "Партнёр", "Был", "Формат", "Откуда отметка"],
           ["24.11.2026", "Встреча", "Продуктовая встреча", "Петрова Анна", "FALSE", "", "трекер"],
           ["26.11.2026", "Вечер", "Бизнес-встреча", "Котов Олег", True, "офлайн", "вручную"]]
    out = keep_manual_visits(old, bot_rows, TODAY)
    assert [(v.partner, v.came, v.source) for v in out] == [("Петрова Анна", False, "трекер"),
                                                           ("Котов Олег", True, "вручную")]


def test_partner_list_has_everyone():
    from bot.modes import parse_plan_names
    from bot.money import keep_partner_marks
    ps = [Partner("Петрова Анна", mode="Профессиональный 5×5"), Partner("Котов Олег", mode="Архив")]
    plan = parse_plan_names([["№", "Партнёр", "Режим"], ["1", "Анна Петрова", "проф"], ["2", "Лисина Ада (Ада)", ""],
                             ["Следующие шаги"], ["1", "Декомпозиция вклада"]])
    assert plan == ["Анна Петрова", "Лисина Ада (Ада)"]
    old = [["Партнёр", "Режим", "Ключевой", "Линия от Кира"], ["Петрова Анна", "", True, "3"], ["Орлов Пётр", "", "", ""]]
    cash = [Cash(date(2026, 12, 1), "X", partner="Жуков Илья")]
    rows = keep_partner_marks(old, ps, {"Петрова Анна": "Профессиональный 5×5", "Котов Олег": "Архив"},
                              {"Петрова Анна": "link"}, plan, cash)
    got = {r[0]: (r[2], r[3], r[6]) for r in rows[1:]}
    assert got == {"Петрова Анна": (True, "3", "вкладка"), "Котов Олег": (False, "", "архив"),
                   "Лисина Ада": (False, "", "только в таблице планирования"),
                   "Жуков Илья": (False, "", "из оплат админки"), "Орлов Пётр": (False, "", "добавлен вручную")}


def test_sale_notification_and_manual_cash():
    from bot.money import merge_cash, parse_manual_cash, parse_sale_message, sale_row
    text = ("⚠️ письмо пришло не во «Входящие»\n💰 Новая продажа: Пакет партнёра — 120 000 ₽\n"
            "Продукт: Пакет партнёра\nСумма: 120 000 ₽\nПокупатель: Олег\nПочта: oleg@example.com\n"
            "Телефон: —\nПартнёр: @anya Аня Пе\nПокупка: №866 от 01.12.2026 14:02")
    sale = parse_sale_message(text)
    assert sale == {"date": "01.12.2026", "payer": "Олег", "email": "oleg@example.com", "product": "Пакет партнёра",
                    "amount": 120000, "number": "866", "partner": "Аня Пе"}
    rows = [["head"], sale_row(sale), ["03.12.2026", "Наличные", "", "Оргвзнос", "1 500", "", "", "", "наличными"]]
    manual = parse_manual_cash(rows, DIR, TODAY)
    assert [(c.number, c.amount, c.partner, c.source) for c in manual] == [
        ("866", 120000, "Петрова Анна", "вручную"), ("", 1500, "", "вручную")]
    admin = [Cash(date(2026, 12, 1), "Олег", item="Пакет партнёра", amount=120000, number="866", source="админка")]
    assert len(merge_cash(admin, manual)) == 2        # №866 один раз, наличные отдельно
    assert parse_sale_message("просто текст") is None


def test_sales_from_telegram_export():
    from bot.money import Products, normalize_products, parse_sale_messages, sales_to_cash
    from bot.products import Product
    text = """[12:58] Забота: 💰 Новая продажа: Пакет партнёра — 95 000 ₽
Продукт: ** Пакет партнёра
Сумма: ** 95 000 ₽
Покупатель: ** Котова Вера
Почта: ** vera@example.com
Телефон: ** —
Партнёр: ** @anya Аня Пе
Покупка: ** №792 от 03.11.2026 10:57
[13:00] Забота: Чаты с 03.11 11:00
Продукт: чужое поле не берём
\\\\[15:20\\\\] Забота: 💰 Новая продажа: Создание книги личной уникальности с Киром — 5 000 ₽
Продукт: Создание книги личной уникальности с Киром
Сумма: 5 000 ₽
Покупатель: Орлов Пётр
Покупка: №877 от 03.12.2026 15:15
повтор: Новая продажа: Пакет партнёра — 95 000 ₽
Сумма: 95 000 ₽
Покупка: №792 от 03.11.2026 10:57"""
    sales = parse_sale_messages(text)
    assert [(s["number"], s["amount"], s["payer"], s["partner"]) for s in sales] == [
        ("792", 95000, "Котова Вера", "Аня Пе"), ("877", 5000, "Орлов Пётр", "")]
    cash = sales_to_cash(sales, DIR, TODAY)
    assert cash[0].partner == "Петрова Анна" and cash[0].day == date(2026, 11, 3)
    prods = Products([Product("Пакет ментора", 95000, aliases=["Пакет партнёра"]),
                      Product("Книга ЛУ", 5000, aliases=["Создание книги личной уникальности"])])
    normalize_products(cash, prods)
    assert [c.product for c in cash] == ["Пакет ментора", "Книга ЛУ"]


def test_conversion_by_buyer_across_cash():
    from bot.money import Products, money_rows
    from bot.products import Product
    prods = Products([Product("Книга ЛУ", 5000, stage="вход"), Product("Пакет ментора", 95000, stage="пакет")])
    cash = [Cash(date(2026, 11, 2), "Вера", "vera@example.com", amount=5000, partner="Петрова Анна", product="Книга ЛУ"),
            Cash(date(2026, 11, 20), "Вера К.", "VERA@example.com", amount=95000, partner="Петрова Анна",
                 product="Пакет ментора"),
            Cash(date(2026, 11, 3), "Олег", "oleg@example.com", amount=5000, product="Книга ЛУ")]
    rows = money_rows([], cash, prods)
    assert rows[0][4:] == ["Ступень", "Дальше купил", "Покупатель"]
    got = {(r[2], r[6]): (r[4], r[5]) for r in rows[1:]}
    assert got[("Книга ЛУ", "vera@example.com")] == ("вход", "Пакет ментора · 20.11")
    assert got[("Книга ЛУ", "oleg@example.com")] == ("вход", "")
    assert got[("Пакет ментора", "vera@example.com")] == ("пакет", "")


def test_tracker_registry_new_layout():
    """Трекер с 04.12: таблица встреч сверху, «Реестр оплат» ниже — приводим к строкам старого листа."""
    from bot.events import tracker_registry_rows
    values = [
        ["Окупаемость встреч"],
        ["Дата", "Встреча", "Было, очно / онлайн", "Оплатили, чел.", "Собрано деньгами, ₽", "Баллами", "Аренда, ₽",
         "Итог", "Должны, ₽", "Название в счетах аренды"],
        ["10.12", "Лидерский кач, Атмосфера", "19 / 0", "11", "", "", "", "", "", "Вечерняя встреча с ведущим 10.12"],
        ["08.12", "Продуктовая встреча, psy.place", "7 / 0", "5", "", "", "", "", "", ""],
        ["", "Итого"],
        [],
        ["Долги участников", "", "Собираются из реестра"],
        ["", "Участник", "Долг, ₽", "За какие встречи"],
        ["", "Борис Сосновский", "1 500", "10.12"],
        ["Реестр оплат"],
        ["Дата", "Участник", "Статус", "Оплачено, ₽", "Из них баллами, ₽", "Долг, ₽", "Формат", "№ покупки",
         "Когда оплачено, МСК", "Комментарий", "Сообщение для Кати"],
        ["10.12", "Юлия Ромашкина", "оплачено", "1 500", "0", "", "офлайн", "906", "09.12 20:28", "Была в зале"],
        ["10.12", "Борис Сосновский", "долг", "0", "0", "1 500", "офлайн"],
        ["08.12", "Володя Кленов", "уточнить", "0", "0", "", "не был"],
        ["08.12", "Наиля Берёзкина", "с баланса", "1 500", "1 500", "", "офлайн"],
    ]
    rows = tracker_registry_rows(values)
    assert len(rows) == 5
    assert rows[1] == ["10.12", "Вечерняя встреча с ведущим 10.12", "Юлия Ромашкина", "оплачено", "Была в зале",
                       "1 500", "906", "09.12 20:28", "0", "офлайн"]
    assert rows[4][1] == "Продуктовая встреча, psy.place" and rows[4][9] == "офлайн"
    assert tracker_registry_rows([["Дата мероприятия", "Мероприятие", "Участник"], ["3.12", "x", "y"]]) is None


def test_admin_cash_takes_referrer_from_network():
    """В списке оплат реферера нет — бот спрашивает сеть покупателя; не партнёр — не в зачёт."""
    from datetime import date
    from bot import admin_api

    class FakeAdmin:
        calls = 0

        def purchases(self):
            base = {"paidAt": "2026-12-10T10:00:00Z", "paymentStatus": "paid", "price": "5000", "bonusSpent": "0",
                    "product": {"title": "Книга"}}
            return [{**base, "numberLabel": "№914", "client": {"name": "Ольга", "email": "olga@x.ru"}},
                    {**base, "numberLabel": "№915", "client": {"name": "Иван", "email": "ivan@x.ru"}},
                    {**base, "numberLabel": "№916", "client": {"name": "Ольга", "email": "olga@x.ru"}}]

        def referrer(self, email):
            FakeAdmin.calls += 1
            return {"name": "Петрова Анна"} if email == "olga@x.ru" else {"name": "Случайный Клиент"}

    admin_api._REF_CACHE.clear()
    got = {c.number: c.partner for c in admin_api.admin_cash(FakeAdmin(), DIR, today=date(2026, 12, 14))}
    assert got == {"914": "Петрова Анна", "915": "", "916": "Петрова Анна"}
    assert FakeAdmin.calls == 2                     # одна почта — один запрос
    admin_api.admin_cash(FakeAdmin(), DIR, today=date(2026, 12, 14))
    assert FakeAdmin.calls == 2                     # повтор — из кэша


def test_network_chain_values_hierarchy_and_formulas():
    from bot.money import NETWORK_HEAD, PARTNERS_HEAD, network_chain_values
    prow = [
        PARTNERS_HEAD,
        ["Лисина Ада", "Проф", False, "1", "", "", "вкладка", "Корнев Кир"],
        ["Котов Олег", "Базовый", False, "2", "", "", "вкладка", "Петрова Анна"],
        ["Новикова Дарья", "Базовый", False, "4", "", "", "вкладка", "Орлов Пётр"],
        ["Петрова Анна", "Проф", True, "1", "", "", "вкладка", "Корнев Кир"],
        ["Орлов Пётр", "Проф", False, "3", "", "", "вкладка", "Котов Олег"],
        ["Корнев Кир", "", False, "0", "", "", "руками", ""],
    ]
    rows = network_chain_values(prow, ";")
    assert rows[0] == NETWORK_HEAD
    # Иерархическая сортировка: ветка Лисина -> потом ветка Петрова (с цепочкой до 4 линии) -> корень внизу
    ordered = [(r[6], r[0:4], r[7]) for r in rows[1:]]
    assert ordered == [
        ("Лисина Ада", ["Лисина Ада", "", "", ""], 1),
        ("Петрова Анна", ["Петрова Анна", "", "", ""], 1),
        ("Котов Олег", ["Петрова Анна", "Котов Олег", "", ""], 2),
        ("Орлов Пётр", ["Петрова Анна", "Котов Олег", "Орлов Пётр", ""], 3),
        ("Новикова Дарья", ["Петрова Анна", "Котов Олег", "Орлов Пётр", "Новикова Дарья"], 4),
        ("Корнев Кир", ["", "", "", ""], 0),
    ]
    # Проверяем формулы для строки Орлова Петра (индекс 4 -> строка 5 в таблице)
    orlov = rows[4]
    assert orlov[9] == "=COUNTIFS('_расчёт'!$M:$M;$G5;'_расчёт'!$L:$L;\">=\"&Дашборд!$K$3;'_расчёт'!$L:$L;\"<=\"&Дашборд!$L$3;'_расчёт'!$N:$N;\"<>Оргвзнос\")"
    assert orlov[10] == "=SUMIFS('_расчёт'!$O:$O;'_расчёт'!$M:$M;$G5;'_расчёт'!$L:$L;\">=\"&Дашборд!$K$3;'_расчёт'!$L:$L;\"<=\"&Дашборд!$L$3)"
    assert orlov[11] == "=SUMIF($C$2:$C;$G5;$K$2:$K)"


def test_network_chain_fallbacks_and_cycle_safety():
    from bot.money import PARTNERS_HEAD, network_chain_values
    prow = [
        PARTNERS_HEAD,
        ["Жуков Илья", "Базовый", False, "3", "", "", "нет вкладки", "Внешний Наставник"],
        ["Соколов Глеб", "Базовый", False, "", "", "", "нет вкладки", ""],
        ["Цикл Один", "Проф", False, "", "", "", "нет вкладки", "цикл два"],
        ["Цикл Два", "Проф", False, "", "", "", "нет вкладки", "Цикл Один"],
    ]
    rows = network_chain_values(prow, ",")
    by_name = {r[6]: r for r in rows[1:]}
    # Жуков Илья на 3-й линии при отсутствии 1-й: наставник попадает в Линию 2, сам в Линию 3
    assert by_name["Жуков Илья"][0:6] == ["", "Внешний Наставник", "Жуков Илья", "", "", ""]
    assert by_name["Жуков Илья"][7] == 3
    assert by_name["Жуков Илья"][11] == "=SUMIF($C$2:$C,$G4,$K$2:$K)"
    # Без линии и наставника — пустая цепочка и оборот ветки равен личному
    assert by_name["Соколов Глеб"][0:6] == ["", "", "", "", "", ""]
    assert by_name["Соколов Глеб"][7] == ""
    assert by_name["Соколов Глеб"][11].startswith("=K")
    # Цикл не зацикливается, регистр наставника нормализуется
    assert by_name["Цикл Один"][0:2] == ["Цикл Два", "Цикл Один"]
    assert by_name["Цикл Два"][0:2] == ["Цикл Один", "Цикл Два"]


def test_network_tab_format_requests():
    from bot.money import NETWORK_HEAD, network_tab_format_requests
    reqs = network_tab_format_requests(777, max_rows=200)
    assert any(r.get("updateSheetProperties", {}).get("properties", {}).get("gridProperties", {}).get("frozenRowCount") == 1 for r in reqs)
    bf = next(r["setBasicFilter"]["filter"]["range"] for r in reqs if "setBasicFilter" in r)
    assert bf == {"sheetId": 777, "startRowIndex": 0, "endRowIndex": 200,
                  "startColumnIndex": 0, "endColumnIndex": len(NETWORK_HEAD)}
    assert any(r.get("repeatCell", {}).get("cell", {}).get("userEnteredFormat", {}).get("numberFormat", {}).get("pattern") == '#,##0" ₽"' for r in reqs)


def _book(day, partner, client, product="Книга ЛУ", price=5000, **kw):
    return Deal(day, partner, client, product, price, stage="вход", **kw)


def _paid(day, payer, number, partner="Петрова Анна", email="", product="Книга ЛУ"):
    return Cash(day, payer, email, "Создание книги личной уникальности", 5000, 5000, 0, number=number,
                partner=partner, source="админка", product=product)


def test_same_sale_written_differently_counts_once():
    """Партнёр записал клиента по-своему, в оплате имя короче, в другом порядке или уменьшительное."""
    d = lambda n: date(2026, 12, n)
    deals = [_book(d(16), "Петрова Анна", "Ромашкин Николай"), _book(d(18), "Петрова Анна", "Наталья Лугова"),
             _book(d(16), "Петрова Анна", "Вера Баня"), _book(d(17), "Котов Олег", "Сергей Полев"),
             _book(d(20), "Котов Олег", 'Дмитрий "клуб"', "Маленький продукт (уточнить)", None)]
    cash = [_paid(d(14), "Николай", "1"), _paid(d(17), "Наташа", "2", product='Трек "Игра в себя"'),
            _paid(d(14), "Вера", "3"), _paid(d(13), "Полев Сергей", "4", partner=""),
            _paid(d(16), "Дмитрий", "5", partner="Котов Олег")]
    reconcile(deals, cash)
    assert [x.purchase_no for x in deals] == ["1", "2", "3", "4", "5"]
    assert all(c.check == MATCHED for c in cash)
    assert deals[0].day == d(14)                          # в периоде считаем по дате оплаты
    assert deals[4].product == "Книга ЛУ" and deals[4].paid == 5000
    rows = money_rows(deals, cash)[1:]
    assert len(rows) == 5 and sum(r[3] for r in rows) == 25000


def test_different_people_are_not_glued():
    d = lambda n: date(2026, 12, n)
    deals = [_book(d(18), "Петрова Анна", "Мария @masha"),              # оплаты нет вовсе
             _book(d(17), "Петрова Анна", "Лесная Олеся"),              # тёзка платила полтора месяца назад
             _book(d(16), "Петрова Анна", "Ольга"),                     # тёзка у другого партнёра
             _book(d(16), "Петрова Анна", "Марина Белова")]             # та же фамилия, другое имя
    cash = [_paid(date(2026, 10, 30), "Полевая Олеся", "1"), _paid(d(15), "Ольга", "2", partner="Котов Олег"),
            _paid(d(16), "Белова Инна", "3")]
    reconcile(deals, cash)
    assert not any(x.purchase_no for x in deals)
    assert all(x.check.startswith("⚠ у партнёра продажа") for x in deals)
    assert len(money_rows(deals, cash)) - 1 == 3          # в продажах только оплаты из кассы
    assert len(transfer_rows(deals, cash)) == 4           # четыре отметки без оплаты видны отдельно


def test_other_surname_matches_only_when_single_candidate():
    d = lambda n: date(2026, 12, n)
    deals = [_book(d(16), "Петрова Анна", "Луговой Дима")]
    reconcile(deals, [_paid(d(14), "Иванович Полев Дмитрий", "1")])
    assert deals[0].purchase_no == "1" and "Полев" in deals[0].check          # видно, с кем связали
    deals = [_book(d(16), "Петрова Анна", "Луговой Дима")]
    reconcile(deals, [_paid(d(14), "Полев Дмитрий", "1"), _paid(d(15), "Лесной Дмитрий", "2")])
    assert deals[0].purchase_no == ""


def test_email_in_contact_wins_and_later_package_is_linked():
    d = lambda n: date(2026, 12, n)
    deals = [_book(d(5), "Петрова Анна", "Марина", contact="тг @m, marina@example.com")]
    cash = [_paid(d(5), "Марина", "1"), _paid(d(1), "М. Б.", "2", partner="Котов Олег", email="marina@example.com"),
            Cash(d(20), "М. Б.", "marina@example.com", "Пакет", 95000, number="3", product="Пакет ментора")]
    reconcile(deals, cash)
    assert deals[0].purchase_no == "2"
    assert money_rows(deals, cash)[1][5] == "Пакет ментора · 20.12"           # конверсия вход → пакет не теряется


def test_admin_get_retries_when_silent(monkeypatch):
    import pytest
    import requests
    from bot import admin_api

    class Session:
        def __init__(self, fails):
            self.fails, self.calls = fails, 0

        def get(self, *a, **k):
            self.calls += 1
            if self.calls <= self.fails:
                raise requests.ReadTimeout("тишина")
            r = requests.Response()
            r.status_code, r._content = 200, b'{"items": [], "total": 0}'
            return r

    monkeypatch.setattr(admin_api.time, "sleep", lambda s: None)
    ok, dead = admin_api.Admin("a", "b", Session(2)), admin_api.Admin("a", "b", Session(9))
    ok.access = dead.access = "t"
    assert ok.purchases() == [] and ok.s.calls == 3
    with pytest.raises(requests.Timeout):
        dead.purchases()
    assert dead.s.calls == 3


def test_sheet_keeps_last_numbers_when_admin_is_down(monkeypatch):
    from types import SimpleNamespace as NS
    from bot import admin_api, events_sync, money_sync
    puts = []

    class FakeSheet:
        def __init__(self, *a):
            pass

        def get_values(self, rng):
            return []

        def put(self, rng, rows, raw=False):
            puts.append((rng, rows))

    def down(*a, **k):
        raise TimeoutError("тишина")

    monkeypatch.setattr(money_sync, "Sheet", FakeSheet)
    monkeypatch.setattr(events_sync, "parse_event_rows", lambda rows: [])
    monkeypatch.setattr(admin_api, "admin_cash", down)
    net = NS(today=TODAY, books=[NS(sandbox=False, directory=DIR, sheet_id="s", gids={}, tabs=[])])
    warnings = money_sync.run(None, None, net, "money", admin=object())
    assert puts == [("'_расчёт'!T4", [["Админка не ответила, показаны данные прошлого обновления"]])]
    assert len(warnings) == 1


def test_partner_typed_product_goes_through_synonyms():
    """Партнёр стёр выпадающий список и написал по-своему: сделка всё равно идёт под названием справочника."""
    from datetime import date
    from bot.money import Products, funnel_deals
    from bot.products import Product
    from bot.sheets import Lead, Touch
    from bot.workbook import PartnerTab

    prods = Products([Product("Книга ЛУ", 5000, stage="вход",
                              aliases=["Книга личной уникальности", "КЛУ", "Создание книги"]),
                      Product("Пакет ментора", 95000, aliases=["Пакет партнёра"])])
    assert prods.canonical("книга  личной уникальности") == "Книга ЛУ"
    assert prods.canonical("клу") == "Книга ЛУ"
    assert prods.canonical("Создание книги личной уникальности с Киром") == "Книга ЛУ"
    assert prods.canonical("Пакет партнера") == "Пакет ментора"
    assert prods.canonical("Марафон") == "Марафон"          # незнакомое не трогаем

    def lead(row, name, product):
        l = Lead(row=row, number=str(row), name=name, status="Купил", touches=[Touch(1, date(2026, 12, 14), "")])
        l.product = product
        return l
    tab = PartnerTab(name="Петрова Анна", clients=[lead(5, "Котова Вера", "книга личной уникальности"),
                                                   lead(6, "Лисина Ада", "Марафон")])
    # в журнале покупок продукт записан так, как его ввёл партнёр: дата из журнала не теряется
    seen = [(1, "Петрова Анна", "Котова Вера", "книга личной уникальности", "2026-12-10")]
    deals = funnel_deals([tab], {}, prods, date(2026, 12, 15), seen)
    assert [(d.product, d.price, d.stage) for d in deals][0] == ("Книга ЛУ", 5000, "вход")
    assert deals[0].day == date(2026, 12, 10)
    assert deals[1].product == "Марафон"


def test_track_with_mentor_in_the_name_is_entry_not_package():
    """Трек продаётся под названием со словом «ментором»: это вход, и покупка с воронкой складывается в одну."""
    from bot.money import _guess_stage
    track = "«Игра в себя» с личным ментором. Индивидуальный трек «Книга личной уникальности»"
    assert _guess_stage(track) == "вход"
    assert _guess_stage("Пакет ментора") == "пакет" and _guess_stage("Ментор") == "пакет"
    assert _guess_stage("Книга ЛУ") == "вход"
    d = lambda n: date(2026, 12, n)
    deals = [_book(d(17), "Петрова Анна", "Альбина Лугова"), _book(d(18), "Петрова Анна", "Наталья Полева")]
    cash = [_paid(d(16), "Альбина", "11", product=track), _paid(d(17), "Наташа", "12", product=track)]
    reconcile(deals, cash)
    assert [x.purchase_no for x in deals] == ["11", "12"] and not any(x.kind for x in deals)
    rows = money_rows(deals, cash)[1:]
    assert len(rows) == 2 and sum(r[3] for r in rows) == 10000        # не четыре продажи на 20 000
    assert transfer_rows(deals, cash) == []


def test_transfers_are_not_sales_but_stay_visible():
    """Перевод/перезачёт: продажа без оплаты, оплата на 0 ₽, возврат, оплата баллами. Не в штуках и не в сумме."""
    from bot.money import (TRANSFERS_HEAD, TRANSFERS_TOP, WHY_FREE, WHY_NO_PAYMENT, WHY_POINTS, WHY_POINTS_PART,
                           WHY_REFUND, cash_values, deals_values, parse_transfers, transfers_sheet_values)
    d = lambda n: date(2026, 12, n)
    deals = [_book(d(22), "Петрова Анна", "Лесная Олеся", "Маленький продукт (уточнить)", None),   # оплаты нет
             _book(d(16), "Петрова Анна", "Вера Баня")]                                            # оплата есть
    cash = [_paid(d(14), "Вера", "1"),
            Cash(d(10), "Гость", item="Тест-драйв (бесплатно)", amount=0, cash=0, points=0, number="2",
                 partner="Котов Олег", product="Тест-драйв (бесплатно)"),
            Cash(d(11), "Инна", item="Баня", amount=0, cash=0, points=0, status="возвращена", number="3",
                 partner="Котов Олег", product="Баня"),
            Cash(d(12), "Олег", item="Подписка", amount=8500, cash=0, points=8500, number="4",
                 partner="Петрова Анна", product="Подписка в бизнес-клуб"),
            Cash(d(7), "Илья", item="Ментор", amount=50000, cash=10000, points=40000, number="5",
                 partner="Котов Олег", product="Пакет ментора")]
    reconcile(deals, cash)
    assert deals[0].kind == TRANSFER and deals[0].why == WHY_NO_PAYMENT and deals[0].paid is None
    assert [c.kind for c in cash] == ["", TRANSFER, TRANSFER, TRANSFER, ""]
    assert cash[1].check == "" and cash[3].check == ""           # перевод не ругаем «у партнёра пусто»
    sales = money_rows(deals, cash)[1:]
    assert sorted((r[2], r[3]) for r in sales) == [("Книга ЛУ", 5000), ("Пакет ментора", 10000)]   # только деньги
    moved = transfer_rows(deals, cash)
    assert [(r[2], r[4], r[5]) for r in moved] == [
        ("Лесная Олеся", 0, WHY_NO_PAYMENT), ("Олег", 8500, WHY_POINTS), ("Инна", 0, WHY_REFUND),
        ("Гость", 0, WHY_FREE), ("Илья", 40000, WHY_POINTS_PART)]
    assert deals_values(deals, {}, {})[1][-1] == TRANSFER and deals_values(deals, {}, {})[2][-1] == "продажа"
    assert [r[-1] for r in cash_values(cash)[1:]].count(TRANSFER) == 3
    sheet = transfers_sheet_values(moved, ";")
    assert sheet[TRANSFERS_TOP - 1] == TRANSFERS_HEAD and len(sheet) == TRANSFERS_TOP + 5
    assert sheet[1][1] == '=COUNTIFS($A$5:$A;">="&Дашборд!$K$3;$A$5:$A;"<="&Дашборд!$L$3)'
    as_text = [[x.strftime("%d.%m.%Y") if isinstance(x, date) else x for x in r] for r in sheet]
    back = parse_transfers(as_text, d(22))
    assert len(back) == 5 and back[0][:2] == [d(22), "Петрова Анна"] and back[1][4] == 8500


def test_sale_paid_with_points_and_marked_in_funnel_is_one_transfer():
    d = lambda n: date(2026, 12, n)
    deals = [_book(d(16), "Петрова Анна", "Вера Баня")]
    cash = [Cash(d(14), "Вера", item="Создание книги", amount=5000, cash=0, points=5000, number="1",
                 partner="Петрова Анна", product="Книга ЛУ")]
    reconcile(deals, cash)
    assert deals[0].paired and deals[0].kind == TRANSFER and cash[0].check == MATCHED
    assert money_rows(deals, cash)[1:] == []
    assert len(transfer_rows(deals, cash)) == 1                  # строка кассы идёт один раз


def test_cancelled_booking_leaves_sales_before_refund_is_made():
    """Клиент отменил запись, деньги ещё не вернули: в админке «paid», но это уже не продажа."""
    from bot import admin_api
    from bot.money import cash_values
    base = {"paidAt": "2026-12-10T10:00:00Z", "paymentStatus": "paid", "price": "5000", "bonusSpent": "0",
            "product": {"title": "Книга"}, "partner": {"name": "Петрова Анна"}}
    items = [{**base, "id": 1, "client": {"name": "Ольга", "email": "o@x.ru"}},
             {**base, "id": 2, "client": {"name": "Иван", "email": "i@x.ru"}, "comment": "Отмена, ждет возврата"},
             {**base, "id": 3, "client": {"name": "Вера", "email": "v@x.ru"}, "comment": "оплата за Олега"},
             {**base, "id": 4, "client": {"name": "Глеб", "email": "g@x.ru"}},
             {**base, "id": 5, "client": {"name": "Нина", "email": "n@x.ru"}, "paymentStatus": "refunded",
              "refundedAt": "2026-12-12T10:00:00Z", "refundAmount": "5000", "comment": "ждёт возврата"}]

    class FakeAdmin:
        down = False

        def purchases(self):
            return items

        def pending_refunds(self):
            if self.down:
                raise admin_api.AdminError("нет прав")
            return [{"purchaseId": 1, "amount": 5000}, {"purchaseId": 4, "amount": 2000}, {"purchaseId": None}]

    admin_api._LAST_WAITING.clear()
    admin = FakeAdmin()
    for admin.down in (False, True):                # список не прочитался: берём прошлый, продажа не возвращается
        cash = admin_api.admin_cash(admin, DIR, today=date(2026, 12, 14))
        reconcile([], cash)
        assert [(c.number, c.amount, c.status, c.kind) for c in cash] == [
            ("1", 0, "ждёт возврата 5 000 ₽", TRANSFER), ("2", 0, "ждёт возврата 5 000 ₽", TRANSFER),
            ("3", 5000, "оплачена", ""), ("4", 3000, "ждёт возврата 2 000 ₽", ""), ("5", 0, "возвращена", TRANSFER)]
        assert [r[3] for r in money_rows([], cash)[1:]] == [5000, 3000]
        assert [r[5] for r in transfer_rows([], cash)] == ["ждёт возврата 5 000 ₽"] * 2 + ["возврат"]
        assert cash[0].check == "" and cash_values(cash)[1][7] == "ждёт возврата 5 000 ₽"
    admin_api._LAST_WAITING.clear()
