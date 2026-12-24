"""Планы на неделю из чатов. Имена и тексты вымышленные: репозиторий публичный."""
import asyncio
import sqlite3
from datetime import date, datetime, timezone
from types import SimpleNamespace as NS

from bot.chat_plans import (CHAT, UNKNOWN_PRODUCT, describe_plan, find_partner, looks_like_plan,
                            parse_chat_plan, plan_week, save_chat_plan)
from bot.partners import Directory
from bot.products import Product
from bot.store import Store

PRODUCTS = [Product("Книга ЛУ", 5000, aliases=["Создание книги личной уникальности"]),
            Product("Пакет ментора", 95000, aliases=["Пакет партнёра"])]
MONDAY = date(2026, 12, 21)

BOT_TEXT = """План на неделю (Сб 19.12 - Пт 25.12)
Партнёр: Петрова Анна

1. Первые касания с новыми лидами: 20
2. Повторные касания за неделю: 27
3. План личных продаж: 8 шт
  - Книга ЛУ: 7 шт по 5 000 ₽ (35 000 ₽)
  - Пакет ментора: 1 шт по 95 000 ₽ (95 000 ₽)
   Общая сумма планируемых продаж: 130 000 ₽
4. План продаж в сетке: 2 шт
  - Книга ЛУ: 2 шт (10 000 ₽)
   Сумма планируемых продаж в сетке: 10 000 ₽"""

FREE_NUMBERED = """План на 21.12 - 27.12
1. Первое касание (нетворкинги) - 10 человек
2. Рассылка видео по схеме - 40 человек
3. Прогрев 10 человек
4. Продажа КЛУ - 3 человека

Через посещение 2х сторонних мероприятий и личные встречи в кафе"""

FREE_NO_SALES = """План на 19.12 - 25.12
1. Первое касание (запланирован созвон) - 4 человека
2. Приглашение на онлайн эфиры и офлайн - трое точно + ещё те, с кем пообщаюсь с новенькими.
3. Один онлайн нетворкинг точно, один пока под вопросом.
Цель взять новых контактов 5 человек."""

FREE_LOOSE = """План на неделю:
с 21 по 27ое

1. Касания с новыми 20

2. повторные касания 10

3. План личных продаж:
первый трек за 5000руб."""


def _short(plan):
    return (plan["first_touches"], plan["repeat_touches"],
            [(x["product"], x["count"]) for x in plan["personal_sales"]], plan["personal_total"])


def test_bot_template_is_parsed_exactly():
    plan = parse_chat_plan(BOT_TEXT, MONDAY, PRODUCTS)
    assert (plan["week_start"], plan["week_end"]) == ("2026-12-19", "2026-12-25")
    assert _short(plan) == (20, 27, [("Книга ЛУ", 7), ("Пакет ментора", 1)], 130000)
    assert [(x["product"], x["count"]) for x in plan["network_sales"]] == [("Книга ЛУ", 2)]
    assert plan["network_total"] == 10000 and plan["source"] == CHAT


def test_free_text_plans():
    # пункты со своими формулировками: считаем первые касания, прогрев и продажу «КЛУ», рассылку не трогаем
    assert _short(parse_chat_plan(FREE_NUMBERED, MONDAY, PRODUCTS)) == (10, 10, [("Книга ЛУ", 3)], 15000)
    # продаж цифрами нет; «новых контактов 5» не перебивает уже найденное первое касание
    assert _short(parse_chat_plan(FREE_NO_SALES, MONDAY, PRODUCTS)) == (4, 0, [], 0)
    # продукт назван без количества: одна штука; 5000 руб. это цена, а не количество
    assert _short(parse_chat_plan(FREE_LOOSE, MONDAY, PRODUCTS)) == (20, 10, [("Книга ЛУ", 1)], 5000)
    # количество продаж без продукта
    loose = parse_chat_plan("План на неделю\nНовых лидов 5\nПродажи: 2 шт", MONDAY, PRODUCTS)
    assert _short(loose) == (5, 0, [(UNKNOWN_PRODUCT, 2)], 0)


def test_what_is_not_a_plan():
    for text in ["План/факт\nЗдесь партнёры раз в неделю сверяют 5 пунктов",        # шапка темы
                 "Планы на неделю 21.12-27.12\nЖдём план от 5 человек",              # сверка от другого бота
                 "Двигаюсь по заданию ментора. Цель 2 человека",                     # слова «план» нет
                 "План такой: отдыхаю"]:                                             # нет цифр
        assert not looks_like_plan(text), text
    # начинается как план, но цифр плана нет: деньги количеством не считаем
    assert parse_chat_plan("План на неделю: продажи на сумму 50 000", MONDAY, PRODUCTS) is None


def test_plan_week_from_dates_and_from_message_day():
    sat_fri = (date(2026, 12, 19), date(2026, 12, 25))
    nxt = (date(2026, 12, 26), date(2027, 1, 1))
    assert plan_week("План на неделю (Сб 19.12 - Пт 25.12)", MONDAY) == sat_fri
    assert plan_week("План на 21.12 - 27.12", MONDAY) == sat_fri          # Пн-Вс: 5 общих дней из 7
    assert plan_week("План на неделю:\nс 21 по 27ое", MONDAY) == sat_fri
    assert plan_week("План на 28.12 - 03.01", date(2026, 12, 28)) == nxt  # через Новый год
    assert plan_week("План\nс 29 по 4", date(2026, 12, 29)) == nxt
    assert plan_week("План на неделю", MONDAY) == sat_fri                 # дат нет: текущая неделя
    assert plan_week("План на неделю", date(2026, 12, 25)) == nxt         # написан в пятницу: следующая


def test_store_keeps_source_and_plan_from_wizard_wins(tmp_path):
    old = tmp_path / "old.db"                                  # база до планов из чатов: колонки source нет
    db = sqlite3.connect(old)
    db.execute("CREATE TABLE weekly_plans (week_start TEXT, week_end TEXT, partner TEXT, first_touches INTEGER,"
               " repeat_touches INTEGER, personal_sales_json TEXT, personal_total REAL, network_sales_json TEXT,"
               " network_total REAL, updated_at TEXT, PRIMARY KEY (week_start, partner))")
    db.execute("INSERT INTO weekly_plans VALUES ('2026-12-19','2026-12-25','Петрова Анна',3,5,'[]',0,'[]',0,'')")
    db.commit()
    db.close()
    store = Store(str(old))
    assert store.get_weekly_plan("2026-12-19", "Петрова Анна")["source"] == "bot"

    chat = dict(parse_chat_plan(FREE_NUMBERED, MONDAY, PRODUCTS), partner="Петрова Анна", updated_at="")
    assert save_chat_plan(store, chat) is False                # план через /plan главнее
    assert store.get_weekly_plan("2026-12-19", "Петрова Анна")["first_touches"] == 3

    chat["partner"] = "Орлов Пётр"
    assert save_chat_plan(store, chat) is True
    assert store.get_weekly_plan("2026-12-19", "Орлов Пётр")["source"] == CHAT
    again = dict(parse_chat_plan(FREE_LOOSE, MONDAY, PRODUCTS), partner="Орлов Пётр", updated_at="")
    assert save_chat_plan(store, again) is True                # новый текст в чате заменяет прежний
    assert store.get_weekly_plan("2026-12-19", "Орлов Пётр")["first_touches"] == 20
    store.save_weekly_plan(dict(again, source="bot", first_touches=7))      # потом сдал через /plan
    assert store.get_weekly_plan("2026-12-19", "Орлов Пётр")["source"] == "bot"


def test_author_lookup_and_reply_text():
    d = Directory.from_records([{"name": "Петрова Анна", "telegram": "@anna_p", "aliases": ["Аня Петрова"]},
                                {"name": "Орлов Пётр", "telegram": ""}])
    assert find_partner(d, "Anna_P").name == "Петрова Анна"
    assert find_partner(d, "", "Пётр Орлов").name == "Орлов Пётр"          # порядок имени и фамилии не важен
    assert find_partner(d, "stranger", "Иван Гость") is None
    text = describe_plan(parse_chat_plan(FREE_NUMBERED, MONDAY, PRODUCTS))
    assert "Первый контакт: <b>10</b>" in text and "Повторное касание: <b>10</b>" in text
    assert "личные продажи: <b>3 шт</b> (Трек КЛУ 3) на 15 000 ₽" in text and "—" not in text


def test_plan_from_chat_is_marked_in_plan_all_and_on_the_sheet():
    from bot.network import compute_partner
    from bot.partner_tree import render_plans_all
    from bot.weekly_plan import plans_sheet_rows
    from bot.workbook import PartnerTab

    tab = PartnerTab(name="Петрова Анна", clients=[])
    plan = dict(parse_chat_plan(FREE_NUMBERED, MONDAY, PRODUCTS), partner="Петрова Анна", updated_at="21.12.2026 10:28")
    stats = [compute_partner(tab, date(2026, 12, 22))]
    cur = render_plans_all(stats, {"Петрова Анна": tab}, date(2026, 12, 19), date(2026, 12, 25),
                           date(2026, 12, 22), {"Петрова Анна": plan})
    assert "<b>Петрова Анна</b> · 0% · план из чата" in cur
    assert "1-й контакт <b>10/0</b> (0%) · повт. <b>10/0</b> (0%)" in cur and "Трек КЛУ <b>3/0</b> (0%)" in cur
    assert "план из чата" not in render_plans_all(stats, {"Петрова Анна": tab}, date(2026, 12, 19),
                                                  date(2026, 12, 25), date(2026, 12, 22),
                                                  {"Петрова Анна": dict(plan, source="bot")})
    assert plans_sheet_rows([plan])[1][-1] == "21.12.2026 10:28 · из чата"
    assert plans_sheet_rows([dict(plan, source="bot")])[1][-1] == "21.12.2026 10:28"


def test_manager_forwards_partner_plan_to_the_bot(tmp_path, monkeypatch):
    """Руководитель пересылает боту сообщение партнёра из чата: план записан на партнёра, а не на руководителя."""
    import bot.main as main
    from zoneinfo import ZoneInfo

    directory = Directory.from_records([{"name": "Петрова Анна", "telegram": "@anna_p"},
                                        {"name": "Орлов Пётр", "telegram": "@orlov"}])
    store = Store(str(tmp_path / "bot.db"))
    cfg = NS(managers=["boss"], tz=ZoneInfo("Europe/Moscow"))
    ctx = NS(application=NS(bot_data={"cfg": cfg, "store": store, "net": NS(directory=directory)}))

    async def no_money(ctx, today):
        return [], [], None, PRODUCTS
    monkeypatch.setattr(main, "_load_money_snapshot", no_money)
    monkeypatch.setattr(main, "_save_plans_sheet", lambda ctx, plans: None)

    async def same_net(ctx, with_gids=True):                   # повторная сверка с таблицей: новых партнёров нет
        return ctx.application.bot_data["net"]
    monkeypatch.setattr(main, "_network", same_net)
    sent_at = datetime(2026, 12, 21, 7, 28, tzinfo=timezone.utc)
    replies = []

    def update(text, username, origin=None):
        async def reply_text(t, **kw):
            replies.append(t)
        msg = NS(text=text, date=sent_at, forward_origin=origin, reply_text=reply_text)
        return NS(effective_message=msg, effective_user=NS(id=1, username=username, full_name="Кто-то", is_bot=False))

    origin = NS(sender_user=NS(username="anna_p", full_name="Анна", is_bot=False), date=sent_at)
    assert asyncio.run(main._maybe_plan_text(update(FREE_NUMBERED, "boss", origin), ctx)) is True
    saved = store.get_weekly_plan("2026-12-19", "Петрова Анна")
    assert saved["source"] == CHAT and saved["first_touches"] == 10 and saved["personal_total"] == 15000
    assert "Записал: Петрова Анна, неделя Сб 19.12 - Пт 25.12." in replies[-1] and "план из чата" in replies[-1]

    # сообщение по шаблону бота, пересланное дважды: автора берём из строки «Партнёр: …»
    twice = NS(sender_user=NS(username="pulse_bot", full_name="Бот", is_bot=True), date=sent_at)
    assert asyncio.run(main._maybe_plan_text(update(BOT_TEXT, "boss", twice), ctx)) is True
    assert store.get_weekly_plan("2026-12-19", "Петрова Анна")["first_touches"] == 20

    # автора нет в справочнике: руководителю об этом говорим, в базу ничего не пишем
    stranger = NS(sender_user=None, sender_user_name="Иван Гость", date=sent_at)
    assert asyncio.run(main._maybe_plan_text(update(FREE_LOOSE, "boss", stranger), ctx)) is True
    assert "Не нашёл автора в справочнике партнёров: Иван Гость" in replies[-1]

    # партнёр сам пишет боту план текстом; обычный текст и план от постороннего бот пропускает дальше
    assert asyncio.run(main._maybe_plan_text(update(FREE_LOOSE, "orlov"), ctx)) is True
    assert store.get_weekly_plan("2026-12-19", "Орлов Пётр")["repeat_touches"] == 10
    assert "набери /plan" in replies[-1]
    assert asyncio.run(main._maybe_plan_text(update("Привет, как дела?", "orlov"), ctx)) is False
    assert asyncio.run(main._maybe_plan_text(update(FREE_LOOSE, "nobody"), ctx)) is False
    assert all("—" not in r for r in replies)


def test_partner_added_after_last_sync_is_found(tmp_path, monkeypatch):
    """Партнёра завели командой /addpartner, справочник в памяти бота ещё старый: перечитываем таблицу."""
    import bot.main as main
    from zoneinfo import ZoneInfo

    old = NS(directory=Directory.from_records([{"name": "Петрова Анна", "telegram": "@anna_p"}]))
    fresh = NS(directory=Directory.from_records([{"name": "Петрова Анна", "telegram": "@anna_p"},
                                                 {"name": "Орлов Пётр", "telegram": "@orlov"}]))
    store = Store(str(tmp_path / "bot.db"))
    ctx = NS(application=NS(bot_data={"cfg": NS(managers=[], tz=ZoneInfo("Europe/Moscow")), "store": store, "net": old}))

    async def reload(ctx, with_gids=True):
        ctx.application.bot_data["net"] = fresh
        return fresh

    async def no_money(ctx, today):
        return [], [], None, PRODUCTS
    monkeypatch.setattr(main, "_network", reload)
    monkeypatch.setattr(main, "_load_money_snapshot", no_money)
    monkeypatch.setattr(main, "_save_plans_sheet", lambda ctx, plans: None)
    sent = datetime(2026, 12, 21, 7, 52, tzinfo=timezone.utc)
    result, plan = asyncio.run(main._take_chat_plan(ctx, FREE_LOOSE, "orlov", "", sent))
    assert result == "saved" and plan["partner"] == "Орлов Пётр"


def test_question_goes_to_manager_and_answer_comes_back(tmp_path):
    """Человек пишет боту в личку, вопрос приходит руководителю; тот отвечает на сообщение, ответ уходит автору."""
    import bot.main as main
    from zoneinfo import ZoneInfo

    directory = Directory.from_records([{"name": "Петрова Анна", "telegram": "@anna_p"},
                                        {"name": "Белова Полина", "telegram": "@boss"}])
    store = Store(str(tmp_path / "bot.db"))
    sent = []

    async def send_message(chat_id, text, **kw):
        sent.append((chat_id, text, kw))
        return NS(message_id=500 + len(sent))
    ctx = NS(application=NS(bot_data={"cfg": NS(managers=["boss"], tz=ZoneInfo("Europe/Moscow")), "store": store,
                                      "net": NS(directory=directory)}),
             bot=NS(send_message=send_message), args=[], user_data={})
    replies = []

    def update(text, user_id, username, reply_to=None, msg_id=10):
        async def reply_text(t, **kw):
            replies.append(t)
        msg = NS(text=text, message_id=msg_id, reply_to_message=reply_to, reply_text=reply_text, forward_origin=None,
                 date=datetime(2026, 12, 22, 19, 0, tzinfo=timezone.utc))
        return NS(effective_message=msg, effective_chat=NS(type="private", id=user_id),
                  effective_user=NS(id=user_id, username=username, full_name="Кто-то", first_name="Кто-то", is_bot=False))

    # пока никто не включил /questions, вопросы никуда не идут
    assert asyncio.run(main._maybe_question(update("Как поставить паузу?", 7, "anna_p"), ctx)) is False
    asyncio.run(main.cmd_questions(update("/questions", 1, "boss"), ctx))
    assert store.get_setting("questions_to") == "1" and store.get_setting("questions_name") == "Полина"

    assert asyncio.run(main._maybe_question(update("Как поставить паузу?", 7, "anna_p", msg_id=42), ctx)) is True
    chat_id, text, _ = sent[-1]
    assert chat_id == 1 and text.startswith("Вопрос от Петрова Анна (@anna_p):") and "Как поставить паузу?" in text
    assert replies[-1] == "Передал твой вопрос Полине. Ответ придёт сюда."
    asked = NS(message_id=501)                                  # сообщение бота с вопросом в чате руководителя

    # свой текст руководителя вопросом не считается; ответ на постороннее сообщение тоже никуда не уходит
    assert asyncio.run(main._maybe_question(update("Заметка себе", 1, "boss"), ctx)) is False
    assert asyncio.run(main._maybe_answer(update("Ответ", 1, "boss", reply_to=NS(message_id=999)), ctx)) is False
    assert asyncio.run(main._maybe_answer(update("Ответ", 7, "anna_p", reply_to=asked), ctx)) is False

    assert asyncio.run(main._maybe_answer(update("Команда /pause, до завтра 12:00", 1, "boss", reply_to=asked), ctx)) is True
    chat_id, text, kw = sent[-1]
    assert chat_id == 7 and text == "Ответ на твой вопрос:\n\nКоманда /pause, до завтра 12:00"
    assert kw["reply_parameters"].message_id == 42
    assert replies[-1] == "Передал ответ: Петрова Анна."

    asyncio.run(main.cmd_questions(NS(**{**vars(update("/questions off", 1, "boss"))}), NS(**{**vars(ctx), "args": ["off"]})))
    assert asyncio.run(main._maybe_question(update("Ещё вопрос", 7, "anna_p"), ctx)) is False
    assert [main.name_dative(n) for n in ("Полина", "Наталья", "Антон", "Мария", "Андрей")] == \
        ["Полине", "Наталье", "Антону", "Марии", "Андрею"]
    assert all("—" not in r for r in replies + [t for _, t, _ in sent])
