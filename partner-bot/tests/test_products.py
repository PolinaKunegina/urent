"""Покупки: колонки, продукт сам, журнал, «Откуда пришёл». Имена вымышленные."""
import io
import json
from datetime import date

from openpyxl import Workbook

from bot.events import Event
from bot.products import (PRODUCT_COLS, Product, autofill_updates, needs_product_cols, parse_products,
                          product_cols_upgrade_requests, purchases_text, purchases_updates, source_options,
                          update_purchases)
from bot.workbook import CRM_HEADERS, parse_partner_tabs

TODAY = date(2026, 12, 3)


def tab(clients=(), with_products=False, name="Петрова Анна"):
    head = list(CRM_HEADERS)
    st = head.index("Текущий статус") + 1
    if with_products:
        head[st:st] = PRODUCT_COLS
    at = head.index("Что происходит") + 1
    head[at:at] = ["Мероприятие", "Был", "В Советнике"]
    wb = Workbook()
    ws = wb.active
    ws.title = name
    ws.cell(1, 9, "Мой месяц: декабрь")
    for i, h in enumerate(head + ["", "Дата"]):
        ws.cell(4, i + 1, h)
    for r, c in enumerate(clients, start=5):
        ws.cell(r, 2, c["name"])
        ws.cell(r, 4, c.get("source", ""))
        ws.cell(r, 9, c.get("status", "Новый контакт"))
        if with_products:
            ws.cell(r, 10, c.get("product", ""))
            ws.cell(r, 11, c.get("purchases", ""))
    buf = io.BytesIO()
    wb.save(buf)
    return parse_partner_tabs(buf.getvalue())[0]


PRODUCTS = parse_products([
    ["Справочник продуктов"],
    ["Продукт", "Цена сейчас, ₽", "Базовая цена, ₽", "Подставлять сам при статусе", "Показывать партнёрам"],
    ["Книга", "5 000", "", "", "да"],
    ["Пакет ментора", "95 000", "120 000", "Оплатил 95", "да"],
    ["Старый тариф", "1 000", "", "", "нет"],
])


def test_parse_products():
    assert [p.name for p in PRODUCTS] == ["Книга", "Пакет ментора", "Старый тариф"]
    assert PRODUCTS[1].price == 95000 and PRODUCTS[1].base == 120000 and PRODUCTS[1].status == "Оплатил 95"
    assert not PRODUCTS[2].visible


def test_upgrade_inserts_two_columns_after_status():
    t = tab([{"name": "Котова Вера"}])
    assert needs_product_cols(t) and t.status_col == 8
    reqs = product_cols_upgrade_requests(t, 7, TODAY, ";", [], email="bot@x")
    ins = reqs[0]["insertDimension"]["range"]
    assert (ins["startIndex"], ins["endIndex"]) == (9, 11)
    text = json.dumps(reqs, ensure_ascii=False)
    assert '"Продукт"' in text and "Покупки (пишет бот)" in text and "bot:покупки" in text
    assert "'_списки'!G2:G100" in text and "'_списки'!H2:H200" in text
    assert 'REGEXMATCH(LOWER($I5);\\"купил|оплатил\\");$J5=\\"\\"' in text
    assert not needs_product_cols(tab(with_products=True))


def test_autofill_and_purchase_history():
    t = tab([{"name": "Котова Вера", "status": "Оплатил 95"},
             {"name": "Орлов Пётр", "status": "Купил маленький продукт (не оргвзнос)", "product": "Книга"},
             {"name": "Лисина Ада", "status": "Новый контакт"}], with_products=True)
    up = autofill_updates(t, PRODUCTS)
    assert up == [{"range": "'Петрова Анна'!J5", "values": [["Пакет ментора"]]}]
    seen = [("B", "Петрова Анна", "Орлов Пётр", "Книга", "2026-11-20")]
    new = update_purchases(seen, "B", [t], TODAY)
    assert new == [("B", "Петрова Анна", "Котова Вера", "Пакет ментора", "2026-12-03")]
    # Орлов потом купил пакет: обе покупки остаются в колонке «Покупки»
    seen += new + [("B", "Петрова Анна", "Орлов Пётр", "Пакет ментора", "2026-12-15")]
    texts = {u["range"]: u["values"][0][0] for u in purchases_updates(t, seen, "B")}
    assert texts["'Петрова Анна'!K6"] == "Книга · 20.11 → Пакет ментора · 15.12"
    assert texts["'Петрова Анна'!K5"] == "Пакет ментора · 03.12"
    assert "'Петрова Анна'!K7" not in texts           # пусто и было пусто — не пишем


def test_purchases_text_sorted_by_date():
    assert purchases_text([("Пакет ментора", "2026-12-15"), ("Книга", "2026-11-20")]) == \
        "Книга · 20.11 → Пакет ментора · 15.12"


def test_source_options_recent_events_then_common():
    evs = [Event(date(2026, 12, 1), "Продуктовая встреча"), Event(date(2026, 11, 26), "Бизнес-встреча"),
           Event(date(2026, 10, 1), "Давняя встреча"), Event(date(2026, 12, 20), "Будущая")]
    t = tab([{"name": "А", "source": "нетворкинг"}, {"name": "Б", "source": "нетворкинг"},
             {"name": "В", "source": "редкое"}])
    assert source_options(evs, [t], TODAY) == ["01.12 · Продуктовая встреча", "26.11 · Бизнес-встреча",
                                               "нетворкинг"]


def test_lists_sheet_gets_room_for_products():
    from bot.products import list_columns_request
    assert list_columns_request(5, 6) == [{"appendDimension": {"sheetId": 5, "dimension": "COLUMNS", "length": 2}}]
    assert list_columns_request(5, 8) == []


class FakeSheet:
    """Таблица в памяти: листы со значениями и журнал записей."""
    def __init__(self, tabs):
        self.data, self.batches, self.puts = tabs, [], []

    def tabs(self):
        return {name: i for i, name in enumerate(self.data)}

    def get_values(self, rng):
        return self.data[rng.split("!")[0].strip("'")]

    def add_tab(self, title, index=None, rows=300, cols=26):
        self.data[title] = []
        return 77

    def batch(self, requests):
        self.batches += requests

    def put(self, rng, values, raw=False):
        assert raw
        self.puts.append(rng)
        self.data[rng.split("!")[0].strip("'")] = [r[:] for r in values]


def test_sandbox_gets_hidden_lists_from_main(monkeypatch):
    from bot import products
    monkeypatch.setattr(products, "ensure_list_columns", lambda sh: None)
    main = FakeSheet({"_списки": [["Мероприятия", "", "", "", "", "Партнёры", "Продукты", "Откуда"],
                                  ["26.11 · Завтрак", "Тип", "", "", "", "Петрова Анна", "Книга ЛУ", "нетворкинг"],
                                  ["27.11 · Встреча", "", "", "", "", "Орлов Пётр", "Подписка"]]})
    sand = FakeSheet({"Оглавление": []})
    assert products.mirror_lists(main, sand) is True
    got = sand.data["_списки"]
    assert (got[1][0], got[1][6], got[1][7], got[2][6]) == ("26.11 · Завтрак", "Книга ЛУ", "нетворкинг", "Подписка")
    assert not any("Петрова" in c or "Орлов" in c for r in got for c in r)      # чужие имена новичкам не уходят
    assert sand.batches[0]["updateSheetProperties"]["properties"] == {"sheetId": 77, "hidden": True}
    assert products.mirror_lists(main, sand) is False and len(sand.puts) == 1   # без изменений не пишем
    main.data["_списки"].pop()
    assert products.mirror_lists(main, sand) is True and sand.data["_списки"][2][6] == ""


def test_lists_are_restored_after_promotion():
    from bot.products import list_rules_requests
    head = ["№", "Имя клиента", "Контакт", "Откуда пришёл", "Текущий статус", "Продукт", "Покупки (пишет бот)",
            "Что происходит", "Мероприятие", "Был"]
    rules = {r["setDataValidation"]["range"]["startColumnIndex"]:
             r["setDataValidation"]["rule"]["condition"]["values"][0]["userEnteredValue"]
             for r in list_rules_requests(9, head)}
    assert rules == {8: "='_списки'!A2:A300", 5: "='_списки'!G2:G100", 3: "='_списки'!H2:H200"}
    assert list_rules_requests(9, []) == []


def test_products_wait_when_event_columns_just_moved(monkeypatch):
    from types import SimpleNamespace as NS
    from bot import products
    called = []
    monkeypatch.setattr(products, "upgrade_product_cols", lambda sh, t, gid, today: called.append(t.name) or True)
    monkeypatch.setattr(products, "ensure_list_columns", lambda sh: None)
    monkeypatch.setattr(products, "Sheet", lambda session, sid: NS(clear=lambda r: None, put=lambda *a, **k: None))
    a, b = tab([], name="Петрова Анна"), tab([], name="Орлов Пётр")
    book = NS(sandbox=False, sheet_id="B", tabs=[a, b], gids={a.name: 1, b.name: 2}, directory=NS(partners=[]))
    store = NS(purchases=lambda: [], add_purchases=lambda new: None)
    products.run(None, store, [book], TODAY, [], skip={("B", "Петрова Анна")})
    assert called == ["Орлов Пётр"]
