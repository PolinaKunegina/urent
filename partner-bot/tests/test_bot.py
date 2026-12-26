"""Тесты на структуре таблицы по ТЗ от 3 ноября. Имена вымышленные: репозиторий публичный."""
import io
import json
from datetime import date, datetime, timedelta

from openpyxl import Workbook

from bot.config import parse_managers
from bot.network import (compute_network, needs_evening_ping, render_evening_chat, render_morning,
                         render_partner_status, render_weekly, split_message, summary_rows)
from bot.partners import UNKNOWN, Directory
from bot.setup_sheet import ensure_structure
from bot.sheets import PARTNERS_HEADER, to_date
from bot.store import Store
from bot.workbook import (COL_NEXT_DATE, COL_NEXT_WHAT, PLAN_COL0, fx, parse_partner_tabs,
                          partner_tab_format_requests, partner_tab_values, sep_for_locale)

TODAY = date(2026, 11, 10)


def partner_sheet(wb, name, clients, days=None, start=date(2026, 11, 3)):
    ws = wb.create_sheet(name)
    grid = partner_tab_values(name, start, date(2026, 12, 31), clients)
    for row in grid:
        ws.append([date.fromisoformat(v) if isinstance(v, str) and len(v) == 10 and v[4] == "-" else
                   (None if isinstance(v, str) and v.startswith("=") else v) for v in row])
    from bot.workbook import P_FACT, P_PEOPLE, P_PLAN
    for d, plan, fact, *people in days or []:
        r = 5 + (d - start).days
        for off, vals in ((P_PLAN, plan), (P_FACT, fact), (P_PEOPLE, people[0] if people else ())):
            for i, v in enumerate(vals):
                if v is not None:
                    ws.cell(row=r, column=PLAN_COL0 + off + 1 + i, value=v)
    return ws


def network_xlsx():
    wb = Workbook()
    wb.active.title = "Оглавление"
    p = wb.create_sheet("Партнёры")
    p.append(PARTNERS_HEADER)
    p.append(["Петрова Анна", "@anna_p", "Аня П."])
    p.append(["Орлов Пётр", "@petr_o", ""])
    p.append(["Новикова Дарья", "", ""])
    d = lambda x: (TODAY + timedelta(days=x)).isoformat()
    partner_sheet(wb, "Петрова Анна", [
        {"name": "Котова Вера", "source": "мероприятие", "next_date": d(2), "next_what": "созвон с Антоном",
         "touches": [{"n": 1, "date": d(-5), "fmt": "встреча"}]},
        {"name": "Лисина Ада", "next_date": d(12), "touches": [{"n": 1, "date": d(-5)}]},   # дальше 7 дней
        {"name": "Жуков Илья", "touches": [{"n": 1, "date": d(-9)}]},                       # нет шага
        {"name": "Ильин Олег", "status": "Оплатил пакет 240 / стал ментором", "touches": [{"n": 1, "date": d(-9)}]},
        {"name": "Гусев Семён", "status": "Отказ"},
        {"name": "Соколова Ия", "touches": [{"n": 1, "date": d(-3)}, {"n": 2, "date": d(1)}]},  # старый способ
        {"name": "Белых Ян", "next_date": d(-1), "next_what": "созвон"},                     # просрочен
        {"name": "Сегодня Тест", "next_date": d(0), "next_what": "пригласить на кинотренинг"},
    ], days=[(TODAY - timedelta(days=1), [2, 1, 0], [1.5, 1, 0], (3, 2, None)),
             (TODAY - timedelta(days=2), [1, 1, 1], [1, 2, 1]),
             (TODAY, [None, None, None], [1, 0, 0]),
             (TODAY + timedelta(days=1), [2, 2, 0], [None, None, None])])
    partner_sheet(wb, "Орлов Пётр", [{"name": "Белова Ника", "touches": [{"n": 1, "date": d(3)}]}])
    partner_sheet(wb, "Новикова Дарья", [])
    notes = wb.create_sheet("Лист2")
    notes.append(["имя клиента", "статус"])   # заметки, а не вкладка партнёра
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def stats():
    return {s.name: s for s in compute_network(parse_partner_tabs(network_xlsx()), TODAY)}


def test_parse_partner_tabs():
    tabs = {t.name: t for t in parse_partner_tabs(network_xlsx())}
    assert set(tabs) == {"Петрова Анна", "Орлов Пётр", "Новикова Дарья"}   # «Лист2» не вкладка
    anna = tabs["Петрова Анна"]
    assert [c.name for c in anna.clients][:2] == ["Котова Вера", "Лисина Ада"]
    kv = anna.clients[0]
    assert kv.source == "мероприятие" and kv.row == 5
    assert kv.next_date == TODAY + timedelta(days=2) and kv.next_what == "созвон с Антоном"
    assert [(t.n, t.when, t.fmt) for t in kv.touches] == [(1, TODAY - timedelta(days=5), "встреча")]
    y = anna.days[TODAY - timedelta(days=1)]
    assert y.plan == {"attract": 2, "warmup": 1, "close": 0} and y.fact == {"attract": 1.5, "warmup": 1, "close": 0}
    assert y.people == {"attract": 3, "warmup": 2}
    assert min(anna.days) == date(2026, 11, 3) and max(anna.days) == date(2026, 12, 31)


def test_compute_partner():
    s = stats()["Петрова Анна"]
    assert [l.name for l in s.active] == ["Котова Вера", "Лисина Ада", "Жуков Илья", "Соколова Ия", "Белых Ян",
                                          "Сегодня Тест"]
    assert [l.name for l in s.touch_today] == ["Сегодня Тест"]
    assert [l.name for l in s.closed] == ["Ильин Олег"]
    assert [l.name for l in s.no_touch] == ["Жуков Илья", "Белых Ян"]
    assert [l.name for l in s.far_touch] == []
    assert [l.name for l in s.touch_tomorrow] == ["Соколова Ия"]
    assert s.fact_days == 2 and s.window == 7
    assert s.week == {"attract": 2.5, "warmup": 3, "close": 1}
    assert s.today_fact == {"attract": 1, "warmup": 0, "close": 0}
    assert s.tomorrow_plan == {"attract": 2, "warmup": 2, "close": 0}
    assert s.activity == round(100 * (2 / 7 + 4 / 6) / 2)


def test_activity_first_days_only_counts_since_start():
    s = compute_network(parse_partner_tabs(network_xlsx()), date(2026, 11, 4))
    orlov = next(x for x in s if x.name == "Орлов Пётр")
    assert orlov.window == 1 and orlov.fact_days == 0


def test_morning_report():
    text = render_morning(list(stats().values()), TODAY, "https://sheet")
    assert "Партнёров: <b>3</b>" in text
    assert "без касания в ближайшие 7 дней: <b>2</b>" in text
    assert "<b>Петрова Анна</b> (2): Жуков Илья, Белых Ян" in text
    assert "Ещё не внесли клиентов: Новикова Дарья" in text
    assert "<b>Петрова Анна</b>: привлечение 1,5 (2), 3 чел. · прогрев 1 (1), 2 чел. · закрытие 0 (0)" in text
    assert "Не заполнили факт: Новикова Дарья, Орлов Пётр" in text
    assert "https://sheet" in text


def test_weekly_and_summary():
    st = list(stats().values())
    w = render_weekly(st, TODAY)
    assert "Итоги недели 03.11–09.11" in w and "Петрова Анна" in w
    assert "на человека: привлечение 0,8 ч/чел · прогрев 1,5 ч/чел" in w
    rows = summary_rows(st)
    anna = next(r for r in rows if r[0] == "Петрова Анна")
    assert anna[2:6] == [6, 2, 67, 2] and anna[6:9] == [2.5, 3, 1] and anna[9:12] == [3, 2, 0]


def test_evening_texts():
    st = stats()
    chat = render_evening_chat(list(st.values()), TODAY)
    assert "Пока нет минут за сегодня: Новикова Дарья, Орлов Пётр" in chat
    p = render_partner_status(st["Петрова Анна"], TODAY, "https://tab")
    assert "Нет касания в ближайшие 7 дней (2)" in p and "Соколова Ия" in p
    assert "Факт за сегодня: привлечение 1 · прогрев 0 · закрытие 0 ч" in p
    assert "План на завтра: привлечение 2" in p and "https://tab" in p
    assert "Сегодня по плану:\n  • Сегодня Тест — пригласить на кинотренинг" in p
    assert needs_evening_ping(st["Петрова Анна"])
    assert "нет твоих клиентов" in render_partner_status(st["Новикова Дарья"], TODAY)


def test_layout_and_formulas():
    assert sep_for_locale("ru_RU") == ";" and sep_for_locale("en_US") == ","
    assert fx('=HYPERLINK("#gid=1","a,b")', ";") == '=HYPERLINK("#gid=1";"a,b")'
    grid = partner_tab_values("Анна", date(2026, 11, 3), date(2026, 12, 31), gid=77,
                              clients=[{"name": "Котова Вера", "next_date": "2026-11-06",
                                        "next_what": "созвон с Антоном"}])
    head = grid[3]
    assert head[1:10] == ["Имя клиента", "Контакт (по желанию)", "Откуда пришёл", "Следующий шаг: дата",
                          "Следующий шаг: что", "Время, мин", "Этап", "Текущий статус", "Что происходит"]
    assert head[10:13] == ["Дата 1-го касания", "Формат (этап)", "Мин"]
    assert head[PLAN_COL0] == "Дата" and PLAN_COL0 == 26 and head[PLAN_COL0 - 1] == ""
    assert head[PLAN_COL0 + 4] == "План: что буду делать"
    assert head[PLAN_COL0 + 8:PLAN_COL0 + 13] == ["Привлечение — людей", "Прогрев — людей", "Закрытие — людей",
                                                  "Факт: что сделал(а)", "% плана"]
    assert grid[4][PLAN_COL0 + 12] == '=IF(OR(SUM(AB5:AD5)=0;COUNT(AF5:AH5)=0);"";SUM(AF5:AH5)/SUM(AB5:AD5))'
    # факт: минуты касаний этого дня с нужным этапом; диапазоны сдвинуты на колонку и заходят за разделитель
    assert grid[4][PLAN_COL0 + 6] == ('=IFERROR(1/(1/ROUND(SUMIFS($M$5:$AB$104;$K$5:$Z$104;$AA5;'
                                      '$L$5:$AA$104;"*прогрев*")/60;2));"")')
    assert grid[5][PLAN_COL0 + 8] == '=IFERROR(1/(1/COUNTIFS($K$5:$Z$104;$AA6;$L$5:$AA$104;"*привлеч*"));"")'
    assert grid[4][COL_NEXT_DATE] == "2026-11-06" and grid[4][COL_NEXT_WHAT] == "созвон с Антоном"
    from bot.workbook import partner_links
    links = json.dumps(partner_links(77, PLAN_COL0, 1, 2), ensure_ascii=False)
    assert '"uri": "#gid=77&range=AA4"' in links and '"uri": "#gid=77&range=A4"' in links
    assert '"stringValue": "← Оглавление   📖 Инструкция"' in links and '"uri": "#gid=2"' in links
    assert "HYPERLINK" not in json.dumps(grid, ensure_ascii=False)
    assert grid[4][PLAN_COL0] == "2026-11-03" and grid[62][PLAN_COL0] == "2026-12-31"
    reqs = json.dumps(partner_tab_format_requests(42, service_email="bot@x"), ensure_ascii=False)
    assert 'OR($E5=\\"\\";$E5<TODAY())' in reqs
    assert '$E5>TODAY()+14' in reqs
    assert "=$AA5=TODAY()+1" in reqs and "DATE_IS_VALID" in reqs and "=$AA5>TODAY()" in reqs
    assert 'AND($G5<>\\"\\";$H5=\\"\\")' in reqs and '"Прогрев"' in reqs
    assert '"note": "Не обязательно.' in reqs
    assert reqs.count("addProtectedRange") == 8   # шапка кусками вокруг целей + даты, №, %, факт-формулы
    assert "userEnteredFormat(" not in reqs.replace("userEnteredFormat(textFormat,", "")


class Resp:
    def __init__(self, data=None):
        self._d, self.status_code = data or {}, 200

    def json(self):
        return self._d

    def raise_for_status(self):
        pass


class FakeSheets:
    def __init__(self, tabs):
        self.tabs, self.calls, self.next_id = dict(tabs), [], 100

    def get(self, url, params=None, timeout=None):
        if params and "locale" in params.get("fields", ""):
            return Resp({"properties": {"locale": "ru_RU"}})
        return Resp({"sheets": [{"properties": {"title": t, "sheetId": i}} for t, i in self.tabs.items()]})

    def post(self, url, json=None, timeout=None):
        self.calls.append(("POST", url, json))
        replies = []
        for r in (json or {}).get("requests", []):
            if "addSheet" in r:
                self.next_id += 1
                self.tabs[r["addSheet"]["properties"]["title"]] = self.next_id
                replies.append({"addSheet": {"properties": {"sheetId": self.next_id}}})
        return Resp({"replies": replies})

    def put(self, url, params=None, json=None, timeout=None):
        self.calls.append(("PUT", url, json))
        return Resp()


def test_ensure_structure_creates_missing_tabs_and_toc():
    from bot.partners import Partner
    fake = FakeSheets({"Партнёры": 1, "Петрова Анна": 2})
    d = Directory([Partner("Петрова Анна", telegram="@anna_p"), Partner("Орлов Пётр", telegram="@petr_o")])
    created = ensure_structure(fake, "ID", d, TODAY)
    assert created == ["Орлов Пётр"]
    puts = {c[2]["range"]: c[2]["values"] for c in fake.calls if c[0] == "PUT"}
    toc = puts["'Оглавление'!A1"]
    assert toc[6] == ["Петрова Анна", "Открыть →", "@anna_p"]
    posts = json.dumps([c[2] for c in fake.calls if c[0] == "POST"], ensure_ascii=False)
    assert '"uri": "#gid=2"' in posts
    fresh = FakeSheets({"Лист1": 0})
    ensure_structure(fresh, "SB", Directory([]), TODAY, sandbox=True)
    assert "Партнёры" in fresh.tabs and "Оглавление" in fresh.tabs and "Инструкция" in fresh.tabs
    assert ensure_structure(fake, "ID", d, TODAY) == [] and "Инструкция" in fake.tabs
    assert puts["'Орлов Пётр'!A1"][3][1] == "Имя клиента"
    assert ensure_structure(fake, "ID", d, TODAY) == []   # второй раз ничего не создаёт


def test_directory():
    d = Directory([])
    assert d.resolve("Анна Петрова") == ("Анна Петрова", True)
    assert d.resolve("Петрова  анна")[0] == "Анна Петрова"
    assert d.resolve("?") == (UNKNOWN, False)


def test_misc():
    assert to_date("29.10.2026") == date(2026, 10, 29) and to_date(46327) == date(2026, 11, 1)
    assert to_date(datetime(2026, 11, 3, 0, 0)) == date(2026, 11, 3)
    assert parse_managers("@Anton, https://t.me/Polina_K") == ["anton", "polina_k"]
    parts = split_message("\n".join("x" * 100 for _ in range(100)), 4000)
    assert all(len(p) <= 4000 for p in parts)


def test_store(tmp_path):
    st = Store(str(tmp_path / "t.db"))
    st.upsert_user(5, "Anna_P", "Анна", private_ok=True)
    st.upsert_user(5, "Anna_P", "Анна", private_ok=False)
    assert st.user_by_username("@anna_p") == (5, True)
    st.set_setting("sheet_id", "x")
    assert st.get_setting("sheet_id") == "x"


def test_onboarding_helpers():
    import pytest
    from bot.onboarding import OnboardingError, clean_name, due_for_promotion
    from bot.partners import Partner
    assert clean_name("  иванова   мария ") == "Иванова Мария"
    assert clean_name("Петрова-Водкина Анна") == "Петрова-Водкина Анна"
    for bad in ["Мария", "Иванова Мария 1990", "привет как дела у тебя сегодня", "@ivanov"]:
        with pytest.raises(OnboardingError):
            clean_name(bad)
    d = Directory([Partner("Новикова Дарья", added=TODAY - timedelta(days=14)),
                   Partner("Белова Ника", added=TODAY - timedelta(days=3)), Partner("Без Даты")])
    assert due_for_promotion(d, TODAY) == [("Новикова Дарья", TODAY - timedelta(days=14))]


def test_guide_tab_content():
    from bot.guide import GUIDE, guide_values
    text = " ".join(t for _, t in GUIDE)
    assert "прообраз" in text and "Советник" in text and "красным" in text
    assert guide_values()[0][0].startswith("Ваша CRM")


def test_month_results(tmp_path):
    from bot.network import month_line
    from bot.results import track
    from bot.sheets import Lead
    from bot.workbook import PartnerTab, result_cats
    assert result_cats("Стал партнёром") == set()
    assert result_cats("Оплатил 95") == {"c95"} and result_cats("Оплатил 240") == {"c240"}
    assert result_cats("Купил маленький продукт (не оргвзнос)") == {"c5000"} and result_cats("Оплатил интенсив 5000") == {"c5000"}
    assert result_cats("Думает") == set() and result_cats("Оплатил 95") == {"c95"}
    st = Store(str(tmp_path / "t.db"))
    tab = PartnerTab("Петрова Анна", clients=[Lead(5, "", "Котова Вера", status="Думает"),
                                              Lead(6, "", "Орлов Пётр", status="Оплатил 95")])
    assert track(st, "B", [tab], TODAY) == []                     # оплата без касаний в месяце — не результат
    tab.clients[0].status = "Оплатил 240"                         # Вера купила 240
    tab.clients.append(Lead(7, "", "Новый Ян", status="Оплатил интенсив 5000"))   # новый сразу с оплатой
    new = track(st, "B", [tab], TODAY)
    assert sorted((c, k) for _, c, k, _ in new) == [("Котова Вера", "c240"), ("Новый Ян", "c5000")]
    assert track(st, "B", [tab], TODAY) == []                     # повторно не засчитывает
    assert st.month_results("B", TODAY.strftime("%Y-%m")) == {("Петрова Анна", "c240"): 1,
                                                              ("Петрова Анна", "c5000"): 1}
    assert month_line({"leads": 3, "c240": 2}, {"c240": 1}) == "Первый контакт 0/3 (0%) · Пакет 280 и выше 1/2 (50%)"


def test_month_block_parsed():
    from openpyxl import load_workbook
    wb = load_workbook(io.BytesIO(network_xlsx()))
    ws = wb["Петрова Анна"]
    assert ws.cell(row=1, column=9).value.startswith("Мой месяц")
    assert [ws.cell(row=1, column=10 + k).value for k in range(6)] == [
        "Первый контакт", "Повторное касание", "Трек КЛУ", "Профессия 95", "Лицензия 125",
        "Выполнение общее плана"]                      # пакетов от 280 на новой вкладке нет
    for k, v in enumerate([3, 10, 4, 5, 1]):
        ws.cell(row=2, column=10 + k, value=v)
    for k, v in enumerate(["1 · 33% (за месяц 4)", "8 · 80%", "1 (за месяц 3)", 2, "0 · 0%"]):      # факт с конверсией и просто число
        ws.cell(row=3, column=10 + k, value=v)
    buf = io.BytesIO()
    wb.save(buf)
    tab = next(t for t in parse_partner_tabs(buf.getvalue()) if t.name == "Петрова Анна")
    assert tab.month_ok and not tab.month_big
    assert tab.goals == {"leads": 3, "rep": 10, "c5000": 4, "c95": 5, "c125": 1}
    assert tab.results == {"leads": 1, "rep": 8, "c5000": 1, "c95": 2, "c125": 0}
    s = next(x for x in compute_network([tab], TODAY))
    assert ("🎯 Месяц (факт/цель): Первый контакт 1/3 (33%) · Повторное касание 8/10 (80%) · Трек КЛУ 1/4 (25%) · "
            "Профессия 95 2/5 (40%) · Лицензия 125 0/1 (0%)"
            in render_partner_status(s, TODAY))
    from bot.workbook import new_leads_in_month
    assert new_leads_in_month(tab, TODAY) == 5     # клиенты Анны с первым касанием в ноябре



def test_backfill_counts_payment_with_touch_this_month(tmp_path):
    from bot.results import track
    from bot.sheets import Lead, Touch
    from bot.workbook import PartnerTab
    st = Store(str(tmp_path / "t.db"))
    tab = PartnerTab("Тестова Полина", clients=[
        Lead(8, "", "Жуков Илья", status="Оплатил интенсив 5000",
             touches=[Touch(1, date(2026, 10, 29), "", "встреча"), Touch(3, date(2026, 11, 2), "", "оплата")]),
        Lead(9, "", "Старый Клиент", status="Оплатил 240", touches=[Touch(1, date(2026, 10, 1), "", "x")])])
    new = track(st, "B", [tab], date(2026, 11, 3))
    assert [(c, k) for _, c, k, _ in new] == [("Жуков Илья", "c5000")]
    assert track(st, "B", [tab], date(2026, 11, 3)) == []        # второй раз не дублирует


PRE_CONTACT_HEAD = ["№", "Имя клиента", "Откуда пришёл", "Следующий шаг: дата", "Следующий шаг: что",
                    "Время, мин", "Этап", "Текущий статус", "Что происходит"] + [
    h for n in range(1, 6) for h in (f"Дата {n}-го касания", "Формат (этап)", "Мин")] + ["", "Дата"]


def test_contact_column_added_to_existing_tab():
    from bot.setup_sheet import contact_upgrade_requests, needs_contact
    wb = Workbook()
    ws = wb.active
    ws.title = "Юля"
    ws.cell(1, 8, "Мой месяц: ноябрь")
    for i, h in enumerate(PRE_CONTACT_HEAD):
        ws.cell(4, i + 1, h)
    ws.cell(5, 2, "Коваленко Олеся")
    ws.cell(5, 10, date(2026, 11, 12))
    ws.cell(5, 11, "общение прогрев")
    ws.cell(5, 12, 60)
    buf = io.BytesIO()
    wb.save(buf)
    tab = parse_partner_tabs(buf.getvalue())[0]
    assert needs_contact(tab) and tab.plan_col == 25 and tab.month_ok
    assert tab.clients[0].touches[0].minutes == 60
    reqs = contact_upgrade_requests(tab, 9, 1, 2)
    ins = reqs[0]["insertDimension"]["range"]
    assert (ins["startIndex"], ins["endIndex"]) == (2, 3)      # сразу после имени: «Мой месяц» уезжает целиком
    assert reqs[1]["updateCells"]["rows"][0]["values"][0]["userEnteredValue"]["stringValue"] == "Контакт (по желанию)"
    text = json.dumps(reqs, ensure_ascii=False)
    assert '"uri": "#gid=9&range=AA4"' in text and '"note": "Не обязательно.' in text
    assert '"columnIndex": 4' in text                          # «→ к моим часам» теперь в E1
    # после вставки вкладка читается как новая и второй раз не трогается
    ws.insert_cols(3)
    ws.cell(4, 3, "Контакт (по желанию)")
    buf = io.BytesIO()
    wb.save(buf)
    new = parse_partner_tabs(buf.getvalue())[0]
    assert not needs_contact(new) and new.contact_col == 2 and new.plan_col == 26
    assert new.touch_cols[0] == (1, 10, 11, 12) and new.clients[0].touches[0].minutes == 60


def test_expand_history_triples():
    from bot.setup_sheet import expand_history

    class FakeSheet:
        def __init__(self):
            self.reqs = []

        def batch(self, reqs):
            self.reqs += reqs
    from bot.workbook import PartnerTab, TOUCH_COLS
    tab = PartnerTab(name="X", touch_cols=list(TOUCH_COLS), plan_col=26)
    sh = FakeSheet()
    expand_history(sh, tab, 5, add=2)
    ins = sh.reqs[0]["insertDimension"]["range"]
    assert (ins["startIndex"], ins["endIndex"]) == (25, 31)       # перед разделителем — формулы расширятся
    heads = [v["userEnteredValue"]["stringValue"] for v in sh.reqs[1]["updateCells"]["rows"][0]["values"]]
    assert heads == ["Дата 6-го касания", "Формат (этап)", "Мин", "Дата 7-го касания", "Формат (этап)", "Мин"]
    assert "range=AG4" in json.dumps(sh.reqs, ensure_ascii=False)


NEW_LABELS = ["Первый контакт", "Повторное касание", "Трек КЛУ", "Профессия 95", "Лицензия 125",
              "Пакет 280 и выше", "Выполнение общее плана"]


def test_month_block_repaired_after_column_insert():
    """Так выглядел блок после вставки колонки «Мин»: пустая колонка между 240 и продуктом."""
    from bot.setup_sheet import month_repair_requests
    from bot.workbook import CRM_HEADERS
    wb = Workbook()
    ws = wb.active
    ws.title = "Сдвинутый"
    for i, v in enumerate(["Мой месяц: ноябрь", "Новые контакты", "Партнёры 95", "Партнёры 240", "",
                           "Маленький продукт", "Выполнено"]):
        ws.cell(1, 9 + i, v)
    for i, v in enumerate([3, 5, 2, None, 4]):
        ws.cell(2, 10 + i, v)
    for i, h in enumerate(CRM_HEADERS + ["", "Дата"]):
        ws.cell(4, i + 1, h)
    buf = io.BytesIO()
    wb.save(buf)
    tab = parse_partner_tabs(buf.getvalue())[0]
    assert tab.goals == {"leads": 3, "c95": 5, "c240": 2, "c5000": 4} and not tab.month_ok
    assert tab.month_big                                   # на 280 стоит цель: колонка остаётся
    prot = [{"protectedRangeId": 1, "description": "bot:заголовки", "editors": {"users": ["bot@x"]},
             "range": {"startRowIndex": 1, "endRowIndex": 2, "startColumnIndex": 0, "endColumnIndex": 8}},
            {"protectedRangeId": 2, "description": "bot:факт-формулы",
             "range": {"startRowIndex": 4, "endRowIndex": 104}}]
    reqs = month_repair_requests(tab, 9, TODAY, ";", prot, 39)
    rows = {r["updateCells"]["start"]["rowIndex"]: [v.get("userEnteredValue", {}) for v in r["updateCells"]["rows"][0]["values"]]
            for r in reqs if "updateCells" in r and "start" in r["updateCells"]}
    assert [v.get("stringValue") for v in rows[0]] == ["Мой месяц: ноябрь", *NEW_LABELS]
    # цели переехали под новые подписи; повторных касаний и лицензии в старом блоке не было
    assert [v.get("numberValue") for v in rows[1][1:7]] == [3, None, 4, 5, None, 2]
    assert rows[1][7]["formulaValue"] == '=IF(SUM(L2:O2)=0;"";SUM(L2:O2))'
    # общее выполнение: только продажи к цели по продажам
    assert rows[2][7]["formulaValue"] == '=0&IF(N(P2)>0;" · "&ROUND(100*0/P2)&"%";"")'
    # новый блок шире старого: хвоста справа не остаётся
    assert not any("range" in r["updateCells"] for r in reqs if "updateCells" in r)
    text = json.dumps(reqs)
    assert '"protectedRangeId": 1' in text and '"protectedRangeId": 2' not in text
    assert text.count("addProtectedRange") == 4
    # собранный блок читается как правильный
    for i, v in enumerate(["Мой месяц: ноябрь", *NEW_LABELS]):
        ws.cell(1, 9 + i).value = v
    buf = io.BytesIO()
    wb.save(buf)
    assert not parse_partner_tabs(buf.getvalue())[0].month_ok       # строка цели ещё со старой подписью
    ws.cell(2, 9).value = "Цель: своя или из планов недели"
    buf = io.BytesIO()
    wb.save(buf)
    assert parse_partner_tabs(buf.getvalue())[0].month_ok
    # та же вкладка без цели на 280: колонки пакетов в новом блоке нет
    for col in range(9, 16):
        ws.cell(1, col).value = None
    for i, v in enumerate(["Мой месяц: ноябрь", "Новые контакты", "Партнёры 95", "Партнёры 280", "Маленький продукт",
                           "Выполнено"]):
        ws.cell(1, 9 + i).value = v
    for i, v in enumerate([3, 5, None, 4, None, None]):
        ws.cell(2, 10 + i).value = v
    buf = io.BytesIO()
    wb.save(buf)
    small = parse_partner_tabs(buf.getvalue())[0]
    assert not small.month_big and not small.month_ok
    heads = [v["userEnteredValue"].get("stringValue") for v in
             month_repair_requests(small, 9, TODAY, ";", [], 39)[0]["updateCells"]["rows"][0]["values"]]
    assert heads == ["Мой месяц: ноябрь", *[x for x in NEW_LABELS if x != "Пакет 280 и выше"]]


def test_stage_matched_by_word_and_old_formulas_rewritten():
    from bot.setup_sheet import stage_criteria_updates
    from bot.workbook import PartnerTab, fact_formulas
    new = fact_formulas(5, 25, 9, ";")
    assert '"*прогрев*"' in new[1] and '"*привлеч*"' in new[3] and '"*закрыт*"' in new[5]
    old = [f.replace('"*привлеч*"', '"*(привлечение)*"').replace('"*прогрев*"', '"*(прогрев)*"')
           .replace('"*закрыт*"', '"*(закрытие)*"') for f in new]
    tab = PartnerTab(name="Юля", plan_col=25, time_col=5)
    data = stage_criteria_updates(tab, [old, [1.5, "", "", 3, "", ""], new])
    assert [d["range"] for d in data] == [f"'Юля'!{c}5" for c in ("AE", "AF", "AG", "AH", "AI", "AJ")]
    assert [d["values"][0][0] for d in data] == new          # ручные цифры и новые формулы не трогаем


def test_history_format_column_takes_text():
    """Колонка «Формат (этап)» новых касаний не наследует проверку «только число» от «Мин»."""
    from bot.setup_sheet import expand_history, touch_column_requests
    from bot.workbook import PartnerTab, TOUCH_COLS

    class FakeSheet:
        def __init__(self):
            self.reqs = []

        def batch(self, reqs):
            self.reqs += reqs
    sh = FakeSheet()
    expand_history(sh, PartnerTab(name="X", touch_cols=list(TOUCH_COLS), plan_col=26), 5, add=1)
    dv = {r["setDataValidation"]["range"]["startColumnIndex"]: r["setDataValidation"].get("rule")
          for r in sh.reqs if "setDataValidation" in r}
    assert dv[25]["condition"]["type"] == "DATE_IS_VALID"         # дата 6-го касания
    assert dv[26] is None                                          # формат — свободный текст
    assert dv[27]["condition"]["type"] == "NUMBER_GREATER_THAN_EQ"  # минуты
    reqs = touch_column_requests(5, [(6, 25, 26, 27)])
    assert sum(1 for r in reqs if "setDataValidation" in r and "rule" not in r["setDataValidation"]) == 1


def test_partner_email_and_access():
    from bot.onboarding import _grant, parse_email
    assert parse_email("Голубева Елена @elena_k Elena.K@gmail.com") == "elena.k@gmail.com"
    assert parse_email("Голубева Елена @elena_k") == ""

    class Resp:
        def __init__(self, code, body=None):
            self.status_code, self._b = code, body or {}

        def json(self):
            return self._b

    class Session:
        def __init__(self):
            self.shared = []

        def post(self, url, params=None, json=None, timeout=None):
            self.shared.append((json["emailAddress"], params["sendNotificationEmail"]))
            if json["emailAddress"].startswith("nogoogle"):
                return Resp(400, {"error": {"message": "Invalid sharing request"}})
            return Resp(200)

    class FakeSheet:
        id = "SID"

        def __init__(self, head):
            self.head, self.puts = head, []

        def get_values(self, rng):
            return [self.head] if rng.endswith("1:Z1") else [["Партнёр"], ["Иванова Мария"], ["Голубева Елена"]]

        def put(self, rng, values, raw=False):
            self.puts.append((rng, values))

    s, sh = Session(), FakeSheet(["Партнёр", "Telegram", "Как ещё", "Добавлен", "Почта (Google)"])
    msg = _grant(s, sh, "Голубева Елена", ["elena@gmail.com", "nogoogle@mail.ru"])
    assert sh.puts == [("'Партнёры'!E3", [["elena@gmail.com, nogoogle@mail.ru"]])]
    assert s.shared == [("elena@gmail.com", "true"), ("nogoogle@mail.ru", "true")]
    assert "выдан: elena@gmail.com" in msg and "nogoogle@mail.ru — к этой почте не привязан Google-аккаунт" in msg
    sh = FakeSheet(["Партнёр", "Telegram", "Как ещё", "Добавлен"])      # колонки «Почта» ещё нет
    _grant(Session(), sh, "Голубева Елена", ["elena@gmail.com"])
    assert sh.puts[0][0] == "'Партнёры'!E1" and sh.puts[1][0] == "'Партнёры'!E3"
    assert _grant(Session(), sh, "Голубева Елена", []) == ""


def test_paused_lead_not_red_while_return_date_ahead():
    from datetime import date, timedelta
    from bot.network import compute_partner
    from bot.sheets import Lead
    from bot.workbook import PAUSE_STATUS, PartnerTab
    today = date(2026, 12, 2)
    tab = PartnerTab("Петрова Анна", clients=[
        Lead(5, "", "Котова Вера", status=PAUSE_STATUS, next_date=today + timedelta(days=90)),
        Lead(6, "", "Орлов Пётр", status=PAUSE_STATUS),                                   # без даты — красный
        Lead(7, "", "Лисина Ада", status=PAUSE_STATUS, next_date=today - timedelta(days=1)),  # дата прошла
        Lead(8, "", "Жуков Илья", status="Новый контакт", next_date=today + timedelta(days=90)),
    ])
    ps = compute_partner(tab, today)
    assert [l.name for l in ps.no_touch] == ["Орлов Пётр", "Лисина Ада"]
    assert [l.name for l in ps.far_touch] == ["Жуков Илья"]
    assert len(ps.active) == 4


def test_pause_rule_for_existing_tabs():
    import json
    from bot.setup_sheet import pause_status_requests
    from bot.workbook import PartnerTab
    t = PartnerTab("Петрова Анна", status_col=8, next_date_col=4)
    reqs = json.dumps(pause_status_requests(t, 3, ";"), ensure_ascii=False)
    assert '"Лид на паузе"' in reqs and 'REGEXMATCH(LOWER($I5);\\"пауз\\");$E5>=TODAY()' in reqs
    assert '"index": 0' in reqs


def test_status_240_becomes_280_and_book_status():
    from bot.workbook import STATUS_MIGRATION, STATUSES, result_cats
    assert "Оплатил 240" not in STATUSES and "Оплатил 280" in STATUSES and "Купил Книгу ЛУ" in STATUSES
    assert STATUS_MIGRATION["оплатил 240"] == "Оплатил 280"
    assert result_cats("Оплатил 280") == {"c240"} and result_cats("Оплатил 240") == {"c240"}
    assert result_cats("Купил Книгу ЛУ") == {"c5000"}


def test_partner_chats_several():
    from bot.main import format_chats, parse_chats
    assert parse_chats("-1001:") == [(-1001, None)]
    assert parse_chats("-1001:;-1002:12;-1002:12;мусор") == [(-1001, None), (-1002, 12)]
    assert parse_chats(None) == []
    assert format_chats([(-1001, None), (-1002, 12)]) == "-1001:;-1002:12"


def test_group_reminder_links():
    from types import SimpleNamespace
    from bot.main import _chat_links
    net = SimpleNamespace(main_url=lambda: "https://docs.google.com/spreadsheets/d/abc/edit")
    ctx = SimpleNamespace(bot=SimpleNamespace(username="demo_helper_bot"))
    text = _chat_links(ctx, net)
    assert '<a href="https://docs.google.com/spreadsheets/d/abc/edit">Воронка партнёров</a>' in text
    assert '<a href="https://t.me/demo_helper_bot">Бот-помощник</a>' in text
    assert _chat_links(SimpleNamespace(bot=SimpleNamespace(username="")), SimpleNamespace(main_url=lambda: "")) == ""


def test_client_end_follows_numbering():
    """Место под клиентов кончается там, где кончается нумерация в «№», а не на сотой строке."""
    from bot.workbook import CLIENT_ROWS, HEADER_ROW, _parse_rows
    head = ("№", "Имя клиента", "Текущий статус")
    rows = [head] + [(k, f"Клиент {k}" if k in (1, 128) else None, None) for k in range(1, 131)]
    rows += [(None, None, "приписка под таблицей")]
    tab = _parse_rows("X", rows, False)
    assert tab.client_end == HEADER_ROW + 130
    assert tab.clients[-1].row == HEADER_ROW + 128 and tab.clients_full_soon()
    short = _parse_rows("X", [head] + [(k, "Клиент" if k == 1 else None, None) for k in range(1, 101)], False)
    assert short.client_end == HEADER_ROW + CLIENT_ROWS and not short.clients_full_soon()


def test_client_rows_requests():
    from bot.setup_sheet import client_rows_requests
    from bot.workbook import PartnerTab, TOUCH_COLS
    tab = PartnerTab(name="X", touch_cols=list(TOUCH_COLS), plan_col=26, client_end=104)
    ins, fmt, val, nums = client_rows_requests(tab, 5, add=3)
    rng = ins["insertDimension"]["range"]
    assert (rng["dimension"], rng["startIndex"], rng["endIndex"]) == ("ROWS", 104, 107)
    for cp, kind in ((fmt, "PASTE_FORMAT"), (val, "PASTE_DATA_VALIDATION")):
        src, dst = cp["copyPaste"]["source"], cp["copyPaste"]["destination"]
        assert cp["copyPaste"]["pasteType"] == kind
        assert (src["startRowIndex"], src["endRowIndex"], src["endColumnIndex"]) == (103, 104, 25)   # без блока часов
        assert (dst["startRowIndex"], dst["endRowIndex"], dst["endColumnIndex"]) == (104, 107, 25)
    assert [r["values"][0]["userEnteredValue"]["numberValue"] for r in nums["updateCells"]["rows"]] == [101, 102, 103]
    assert nums["updateCells"]["start"] == {"sheetId": 5, "rowIndex": 104, "columnIndex": 0}


def test_client_rows_keep_clients_written_below():
    """Клиенты вписаны ниже оформленных строк: их не сдвигаем, оформляем и нумеруем, новые строки после них."""
    from bot.setup_sheet import client_rows_requests
    from bot.sheets import Lead
    from bot.workbook import PartnerTab, TOUCH_COLS
    tab = PartnerTab(name="X", touch_cols=list(TOUCH_COLS), plan_col=26, client_end=104,
                     clients=[Lead(row=112, number="", name="Ниже таблицы", source="", status="", description="")])
    assert tab.clients_full_soon()
    ins, fmt, _, nums = client_rows_requests(tab, 5, add=3)
    rng = ins["insertDimension"]["range"]
    assert (rng["startIndex"], rng["endIndex"]) == (112, 115)
    dst = fmt["copyPaste"]["destination"]
    assert (dst["startRowIndex"], dst["endRowIndex"]) == (104, 115)
    got = [r["values"][0]["userEnteredValue"]["numberValue"] for r in nums["updateCells"]["rows"]]
    assert got == list(range(101, 112))


def test_client_area_requests_and_fact_ranges():
    from bot.setup_sheet import client_area_requests, fact_range_updates
    from bot.workbook import PartnerTab, TOUCH_COLS
    tab = PartnerTab(name="X", touch_cols=list(TOUCH_COLS), plan_col=26, client_end=134)
    col = lambda c, a=4, b=104: {"sheetId": 5, "startRowIndex": a, "endRowIndex": b,
                                 "startColumnIndex": c, "endColumnIndex": c + 1}
    sheet = {"protectedRanges": [
        {"protectedRangeId": 1, "description": "bot:заголовки", "range": col(0)},       # «№»: дотянуть
        {"protectedRangeId": 2, "description": "bot:покупки", "range": col(10)},        # дотянуть
        {"protectedRangeId": 3, "description": "bot:факт-формулы", "range": col(31)},   # блок часов: не трогать
        {"protectedRangeId": 4, "description": "bot:заголовки", "range": col(0, 0, 4)},  # шапка: не трогать
        {"protectedRangeId": 5, "description": "своя защита", "range": col(3)},          # не бота: не трогать
        {"protectedRangeId": 6, "description": "bot:заголовки", "range": col(1, 4, 134)}],  # уже до конца
        "filterViews": [{"filterViewId": 7, "range": {"sheetId": 5, "startRowIndex": 3, "endRowIndex": 104,
                                                      "startColumnIndex": 0, "endColumnIndex": 12}}]}
    reqs = client_area_requests(tab, sheet, 134)
    assert [r["updateProtectedRange"]["protectedRange"]["protectedRangeId"] for r in reqs[:2]] == [1, 2]
    assert all(r["updateProtectedRange"]["protectedRange"]["range"]["endRowIndex"] == 134 for r in reqs[:2])
    assert reqs[2]["updateFilterView"]["filter"] == {"filterViewId": 7, "range": {
        "sheetId": 5, "startRowIndex": 3, "endRowIndex": 134, "startColumnIndex": 0, "endColumnIndex": 12}}
    assert len(reqs) == 3 and client_area_requests(tab, sheet, 104) == []

    old = '=IFERROR(1/(1/ROUND(SUMIFS($M$5:$AA$104;$K$5:$Y$104;$Z5;$L$5:$Z$104;"*привлеч*")/60;2));"")'
    new = '=IFERROR(1/(1/ROUND(SUMIFS($M$5:$AA$134;$K$5:$Y$134;$Z5;$L$5:$Z$134;"*привлеч*")/60;2));"")'
    data = fact_range_updates(tab, [[old, "", 1.5], [new]], 134)
    assert data == [{"range": "'X'!AF5", "values": [[new]]}]          # вторая строка уже до конца: без правки
    assert fact_range_updates(tab, [[new]], 104) == []                 # назад диапазон не сужается


def test_fact_formulas_reach_last_client_row():
    from bot.workbook import fact_formulas
    assert "$104" in fact_formulas(5, 26)[0] and "$134" not in fact_formulas(5, 26)[0]
    assert fact_formulas(5, 26, last=134)[0].count("$134") == 3


def test_days_horizon():
    from bot.workbook import days_horizon
    assert days_horizon(date(2026, 12, 26)) == date(2027, 1, 31)
    assert days_horizon(date(2027, 1, 1)) == date(2027, 2, 28)
    assert days_horizon(date(2027, 10, 5)) == date(2027, 11, 30)
    assert days_horizon(date(2027, 11, 30)) == date(2027, 12, 31)


def _tab_with_days(last_day, last_row, **kw):
    from bot.workbook import DayPlan, PartnerTab, TOUCH_COLS
    days = {last_day - timedelta(days=k): DayPlan(last_day - timedelta(days=k), {}, {}, row=last_row - k)
            for k in range(3)}
    return PartnerTab(name="X", touch_cols=list(TOUCH_COLS), plan_col=26, days=days, **kw)


def test_new_day_rows_until_end_of_next_month():
    from bot.setup_sheet import new_day_rows
    tab = _tab_with_days(date(2026, 12, 31), 63)
    rows = new_day_rows(tab, date(2026, 12, 26))
    assert rows[0] == (64, date(2027, 1, 1)) and rows[-1] == (94, date(2027, 1, 31)) and len(rows) == 31
    tab.days[date(2027, 1, 31)] = type(tab.days[date(2026, 12, 31)])(date(2027, 1, 31), {}, {}, row=94)
    assert new_day_rows(tab, date(2026, 12, 31)) == []                       # до конца января дни уже есть
    assert [d for _, d in new_day_rows(tab, date(2027, 1, 1))][::27] == [date(2027, 2, 1), date(2027, 2, 28)]
    from bot.workbook import PartnerTab
    assert new_day_rows(PartnerTab(name="Пусто", plan_col=26), date(2027, 1, 1)) == []


def test_day_rows_requests_and_values():
    from bot.setup_sheet import day_rows_requests, day_rows_values
    tab = _tab_with_days(date(2026, 12, 31), 103, client_end=134)
    rows = [(104, date(2027, 1, 1)), (105, date(2027, 1, 2))]
    blk = lambda c, b=104: {"sheetId": 5, "startRowIndex": 4, "endRowIndex": b,
                            "startColumnIndex": c, "endColumnIndex": c + 1}
    sheet = {"properties": {"sheetId": 5, "gridProperties": {"rowCount": 104}}, "protectedRanges": [
        {"protectedRangeId": 1, "description": "bot:факт-формулы", "range": blk(31)},   # блок часов: дотянуть
        {"protectedRangeId": 2, "description": "bot:заголовки", "range": blk(26)},      # колонка дат: дотянуть
        {"protectedRangeId": 3, "description": "bot:заголовки", "range": blk(0)},       # «№»: это клиенты, не трогать
        {"protectedRangeId": 4, "description": "bot:заголовки", "range": blk(38, 300)}]}  # уже дальше
    reqs = day_rows_requests(tab, 5, rows, sheet)
    assert reqs[0] == {"appendDimension": {"sheetId": 5, "dimension": "ROWS", "length": 1}}
    cp = reqs[1]["copyPaste"]
    assert (cp["source"]["startRowIndex"], cp["source"]["endRowIndex"]) == (102, 103)      # образец: последний день
    assert (cp["source"]["startColumnIndex"], cp["source"]["endColumnIndex"]) == (26, 39)  # только блок часов
    assert (cp["destination"]["startRowIndex"], cp["destination"]["endRowIndex"]) == (103, 105)
    assert reqs[2]["copyPaste"]["pasteType"] == "PASTE_DATA_VALIDATION"
    prot = [r["updateProtectedRange"]["protectedRange"] for r in reqs[3:]]
    assert [(p["protectedRangeId"], p["range"]["endRowIndex"]) for p in prot] == [(1, 105), (2, 105)]

    data = day_rows_values(tab, rows, ";")
    assert data[0] == {"range": "'X'!AA104", "values": [["2027-01-01"]]}
    assert data[1]["range"] == "'X'!AF104:AK104" and len(data[1]["values"][0]) == 6
    assert "$AA104" in data[1]["values"][0][0] and data[1]["values"][0][0].count("$134") == 3   # до последнего клиента
    assert data[2] == {"range": "'X'!AM104", "values": [['=IF(OR(SUM(AB104:AD104)=0;COUNT(AF104:AH104)=0);"";SUM(AF104:AH104)/SUM(AB104:AD104))']]}
    assert len(data) == 6 and not any(r["range"].split("!")[1].startswith(("AB", "AE", "AL")) for r in data)
