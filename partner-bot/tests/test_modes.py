from bot.modes import (ARCHIVE, ARCHIVE_PREFIX, HOBBY, NO_MODE, PROF, archive_requests, mode_updates,
                       normalize_mode, parse_plan, reporting_names, tab_title)
from bot.partners import Partner

PLAN = [
    ["№", "Партнёр", "Твёрдость", "Роль", "Режим"],
    ["1", "Анна Петрова", "10", "Ментор", "Профессиональный бизнес 5×5"],
    ["2", "Ирина Смирнова (Ира Смит)", "8", "Ментор", "Бизнес- хобби 3*3"],
    ["3", "Олег Котов", "", "Ученик", "Организовать 2-3 мероприятия МК\nБизнес-хобби - 3 х 3"],
    ["4", "Вера Лисина", "", "Ментор на программе лояльности"],
    ["5", "Пётр Орлов", "7", "Ментор", "Профессиональный 5*5"],
]


def test_normalize_mode_variants():
    assert normalize_mode("Профессиональный бизнес 5×5") == PROF
    assert normalize_mode("Бизнес- хобби 3*3") == HOBBY
    assert normalize_mode("архив") == ARCHIVE
    assert normalize_mode("") == ""


def test_plan_to_partner_modes_and_reporting():
    plan = parse_plan(PLAN)
    ps = [Partner("Петрова Анна"), Partner("Ира Смит"), Partner("Котов Олег"), Partner("Лисина Вера"),
          Partner("Орлов Пётр", mode=ARCHIVE), Partner("Новикова Яна")]
    want = mode_updates(ps, plan)
    assert want == {"Петрова Анна": PROF, "Ира Смит": HOBBY, "Котов Олег": HOBBY,
                    "Лисина Вера": NO_MODE, "Новикова Яна": NO_MODE}   # архив руками не трогаем
    for p in ps:
        p.mode = want.get(p.name, p.mode)
    assert reporting_names(ps) == {"Петрова Анна", "Ира Смит", "Котов Олег"}
    assert reporting_names([Partner("Без Режимов")]) is None


def test_archive_hides_and_returns_tabs():
    ps = [Partner("Петрова Анна", mode=ARCHIVE), Partner("Котов Олег", mode=HOBBY)]
    reqs = archive_requests(ps, {"Петрова Анна": 1, ARCHIVE_PREFIX + "Котов Олег": 2})
    props = [r["updateSheetProperties"]["properties"] for r in reqs]
    assert props == [{"sheetId": 1, "title": ARCHIVE_PREFIX + "Петрова Анна", "hidden": True},
                     {"sheetId": 2, "title": "Котов Олег", "hidden": False}]
    assert archive_requests(ps, {ARCHIVE_PREFIX + "Петрова Анна": 1, "Котов Олег": 2}) == []


def test_tab_title_shows_reporting_mode_only():
    assert tab_title("Петрова Анна", PROF) == "Клиенты — Петрова Анна · режим: Профессиональный 5×5"
    assert tab_title("Лисина Вера", NO_MODE) == "Клиенты — Лисина Вера"


def test_toc_lists_only_active_partners():
    from bot.partners import Directory
    from bot.setup_sheet import write_toc

    class FakeSheet:
        def __init__(self):
            self.rows = []

        def put(self, rng, values, raw=False):
            self.rows = values

        def clear(self, rng):
            pass

        def batch(self, reqs):
            return {}

    sh = FakeSheet()
    d = Directory([Partner("Петрова Анна", mode=PROF), Partner("Котов Олег", mode=ARCHIVE)])
    write_toc(sh, d, {"Оглавление": 0, "Петрова Анна": 1, ARCHIVE_PREFIX + "Котов Олег": 2})
    names = [r[0] for r in sh.rows[6:]]
    assert names == ["Петрова Анна"]
