"""Телеграм-бот партнёрской сети (ТЗ от 3 ноября).

Партнёры ведут клиентов и часы в таблице, бот:
  08:00  руководителям в личку — клиенты без касания в ближайшие 7 дней, часы за вчера
         (факт и план), активность партнёров; по понедельникам — итоги недели;
  18:30  в чат партнёров — напоминание заполнить таблицу и кто ещё не заполнил;
         каждому партнёру в личку — его клиенты без касания, заполнен ли факт и план;
  каждый час — вкладки новым партнёрам (по листу «Партнёры») и лист «Сводка».
"""
from __future__ import annotations

import asyncio
import logging
import re
from datetime import date, datetime, timedelta

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, ReplyParameters, Update
from telegram.constants import ParseMode
from telegram.ext import (Application, CallbackQueryHandler, CommandHandler, ContextTypes,
                          MessageHandler, TypeHandler, filters)

from .config import Config, load_config
from .funnel import plan_products
from .network import (e, needs_evening_ping, render_evening_chat, render_partner_status,
                      split_message, split_rich)
from .onboarding import OnboardingError, add_partner, clean_name, give_access, parse_email, promote
from .money import TRANSFERS_TAB, parse_transfers
from .partner_tree import cash_summary
from .partner_tree import (PartnerTree, compute_turnover, next_sat_fri_week,
                           parse_money_sheet_snapshot, prev_sat_fri_week,
                           render_friday_reminder, render_managers_morning,
                           render_managers_weekly, render_partner_daily, render_plans_all,
                           render_partner_weekly, sat_fri_week, week_label)
from .report import load_network, morning_text, sync, weekly_text
from .store import Store
from .chat_plans import describe_plan, find_partner, looks_like_plan, parse_chat_plan, save_chat_plan
from .weekly_plan import DEFAULT_PRODUCTS, build_plan_handler, sync_plans_sheet

logging.basicConfig(format="%(asctime)s %(levelname)s %(name)s: %(message)s", level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("partner-bot")

GUIDE = (
    "<b>Как устроена твоя личная CRM</b>\n\n"
    "Таблица создана как опора для твоей работы, а не ради формальной отчётности. От первого знакомства "
    "до решения человеку обычно нужно около пяти касаний в течение 2 недель: система помогает никого не упустить.\n\n"
    "<b>1. Главное в каждой строке: колонка «Следующий шаг: дата».</b>\n"
    "Выбирай дату двойным кликом в календаре, рядом пиши конкретное действие. Каждый новый шаг "
    "автоматически сохраняется в историю касаний.\n\n"
    "<b>2. Что подсказывают цвета:</b>\n"
    "- Красный: у контакта не задан следующий шаг или дата уже прошла (пора вернуться).\n"
    "- Фиолетовый: шаг отодвинут дальше чем на 14 дней (сигнал для тебя и наставника, стоит ли сдвинуть встречу ближе).\n"
    "- Серый: статус «Лид на паузе» с датой возврата впереди.\n\n"
    "<b>3. Время по этапам (колонки справа):</b>\n"
    "Если тебе удобно отслеживать, сколько времени уходит на привлечение, прогрев и закрытие, вписывай "
    "минуты в шаге. Для новичков и в базовом ритме это по желанию.\n\n"
    "<b>4. Недельный цикл (суббота - пятница):</b>\n"
    "Каждый вечер в 18:30 я присылаю короткий срез дня и ссылки на строки, которые ждут внимания. "
    "В пятницу до 18:00 обнови таблицу, и я сразу соберу готовый отчёт недели и помогу составить план на следующую (/plan).\n\n"
    "Твоя сводка всегда под рукой: /mine."
)

HELP = (
    "Основные команды:\n\n"
    "/mine  Твоя сводка за сегодня и прямые ссылки на контакты, которые ждут внимания\n"
    "/myweek  Твой недельный отчёт (Сб-Пт); /myweek прошл — за прошлую неделю\n"
    "/plan  Составить план на неделю (Сб-Пт) и получить готовое сообщение для чата «План/факт»\n"
    "/guide Короткая памятка по работе с таблицей\n\n"
    "Для руководителей:\n"
    "/report  Утренняя сводка сейчас\n"
    "/week  Итоги недели (Сб-Пт) сейчас (сами приходят по пятницам в 19:00)\n"
    "/plan_all  Планы всех партнёров и сверка с фактом на сегодня; /plan_all прошл за прошлую неделю, "
    "/plan_all след планы на следующую\n"
    "План из чата: перешли мне сообщение партнёра с планом, запишу его как план на неделю\n"
    "/questions  Получать вопросы, которые мне пишут в личку, и отвечать на них ответом на сообщение "
    "(/questions off выключить)\n"
    "/status  Проверка настроек\n"
    "/bindchat  Отправить в чате (или теме), куда слать напоминания\n"
    "/pause  Пауза рассылок (до завтра 12:00, /pause 10.11.2027 до даты, /pause стоп без срока; /resume включить)\n"
    "/setsheet ссылка  Основная таблица\n"
    "/setsandbox ссылка  Таблица-песочница новых партнёров\n"
    "/addpartner Фамилия Имя @ник почта  Добавить новичка в песочницу и выдать доступ\n"
    "/promote Фамилия Имя  Перевести из песочницы в основную таблицу\n"
    "/access Фамилия Имя почта  Выдать доступ уже добавленному партнёру\n"
    "/products on|off  Колонки «Продукт» и «Покупки» у партнёров\n"
    "/setadmin почта пароль  Вход бота в админку для оплат (в личке; сообщение бот удалит)\n"
    "/setmoney ссылка  Закрытая таблица «Деньги»: справочник продуктов, касса, дашборд\n"
    "/setplan ссылка  Таблица планирования: режимы партнёров\n"
    "/myid  ID чата и пользователя"
)


# Тишина до этого момента (МСК): ни напоминаний, ни сводок. Просьба Полины 03.11.
QUIET_UNTIL = "2026-11-04T12:00"


def _paused(ctx) -> bool:
    """Пауза рассылок: до QUIET_UNTIL или пока руководитель не скажет /resume."""
    cfg = _cfg(ctx)
    until = _store(ctx).get_setting("pause_until") or QUIET_UNTIL
    if until == "off":
        return False
    try:
        end = datetime.fromisoformat(until).replace(tzinfo=cfg.tz)
    except ValueError:
        return False
    return datetime.now(cfg.tz) < end


def _cfg(ctx) -> Config:
    return ctx.application.bot_data["cfg"]


def _store(ctx) -> Store:
    return ctx.application.bot_data["store"]


def _today(cfg: Config):
    return datetime.now(cfg.tz).date()


SETTINGS_TAB = "_настройки"
_SHEET_KEYS = ("tracker_sheet", "plan_sheet", "money_sheet", "products", "money_skip", "sovetnik_folder", "sales_docs")


def _sheet_settings(ctx) -> dict:
    """Скрытый лист «_настройки» в основной таблице: ключ | значение (ссылка или on/off).
    Так руководитель может подключить таблицы без команд; команды бота главнее листа."""
    import time
    cache = ctx.application.bot_data.get("sheet_settings")
    if cache and time.time() - cache[0] < 600:
        return cache[1]
    out = {}
    try:
        from .setup_sheet import Sheet
        from .sheets import google_session
        cfg = _cfg(ctx)
        sid = _store(ctx).get_setting("sheet_id") or cfg.sheet_id
        rows = Sheet(google_session(cfg.service_account_file), sid).get_values(f"'{SETTINGS_TAB}'!A1:B40")
        for r in rows:
            if len(r) >= 2 and str(r[0]).strip() in _SHEET_KEYS and str(r[1]).strip():
                k, v = str(r[0]).strip(), str(r[1]).strip()
                if k == "sales_docs":                 # несколько ссылок через запятую или пробел
                    out[k] = ",".join(i for i in (_drive_id_from(x) for x in re.split(r"[,\s]+", v)) if i)
                else:
                    out[k] = v if k in ("products", "money_skip") else (_drive_id_from(v) or v)
    except Exception:
        log.debug("Лист «_настройки» не прочитан", exc_info=True)
    ctx.application.bot_data["sheet_settings"] = (time.time(), out)
    return out


def _setting(ctx, key: str) -> str | None:
    return _store(ctx).get_setting(key) or _sheet_settings(ctx).get(key)


def _apply_overrides(ctx) -> None:
    """Таблицы, заданные из Telegram (/setsheet, /setsandbox), главнее .env."""
    cfg, store = _cfg(ctx), _store(ctx)
    cfg.sheet_id = store.get_setting("sheet_id") or cfg.sheet_id
    cfg.sandbox_id = store.get_setting("sandbox_id") or cfg.sandbox_id


async def _network(ctx, with_gids: bool = True):
    _apply_overrides(ctx)
    cfg = _cfg(ctx)
    net = await asyncio.to_thread(load_network, cfg, _today(cfg), None, None, with_gids)
    ctx.application.bot_data["net"] = net
    return net


def _partners_chat(ctx) -> str | None:
    """«chat_id:thread[;chat_id:thread…]» для напоминаний (поддерживает и привязку из прошлой версии бота)."""
    store = _store(ctx)
    return (store.get_setting("partners_chat") or store.get_setting("reminder_thread")
            or (f"{store.get_setting('partners_chat_id')}:" if store.get_setting("partners_chat_id") else None))


def parse_chats(raw: str | None) -> list[tuple[int, int | None]]:
    """«-100…:12;-100…:» → [(chat_id, тема или None)]. Чатов может быть несколько — напоминание уходит во все."""
    out = []
    for part in (raw or "").split(";"):
        chat_id, _, thread = part.strip().partition(":")
        try:
            item = (int(chat_id), int(thread) if thread.strip() else None)
        except ValueError:
            continue
        if item not in out:
            out.append(item)
    return out


def format_chats(chats: list[tuple[int, int | None]]) -> str:
    return ";".join(f"{c}:{t or ''}" for c, t in chats)


def _chat_links(ctx, net) -> str:
    """Строка ссылок под групповым напоминанием: таблица и личный чат с ботом."""
    parts = []
    url = net.main_url()
    if url:
        parts.append(f'📊 <a href="{url}">Воронка партнёров</a>')
    username = getattr(ctx.bot, "username", "") or ""
    if username:
        parts.append(f'🤖 <a href="https://t.me/{username}">Бот-помощник</a> — нажмите Start, '
                     "если сводка вам ещё не приходит")
    return ("\n\n" + "\n".join(parts)) if parts else ""


async def _send_partner_chats(ctx, text: str, what: str) -> None:
    for chat_id, thread in parse_chats(_partners_chat(ctx)):
        try:
            await _send(ctx, chat_id, text, thread)
        except Exception:
            log.exception("Не удалось отправить %s в чат %s", what, chat_id)


def _is_manager(ctx, update: Update) -> bool:
    cfg, u = _cfg(ctx), update.effective_user
    if u is None:
        return False
    if not cfg.managers:
        return True  # этап настройки
    return str(u.id) in cfg.managers or (u.username or "").lower() in cfg.managers


def _manager_ids(ctx) -> tuple[list[int], list[str]]:
    ids, missing = [], []
    for m in _cfg(ctx).managers:
        if m.isdigit():
            ids.append(int(m))
            continue
        found = _store(ctx).user_by_username(m)
        if found and found[1]:
            ids.append(found[0])
        else:
            missing.append("@" + m)
    return ids, missing


async def _send(ctx, chat_id: int, text: str, thread_id: int | None = None) -> None:
    for chunk in split_message(text):
        await ctx.bot.send_message(chat_id, chunk, parse_mode=ParseMode.HTML,
                                   message_thread_id=thread_id, disable_web_page_preview=True)


async def _deny(update: Update) -> None:
    await update.effective_message.reply_text("Эта настройка доступна только руководителям сети.")


# ---------- учёт пользователей ----------

async def track_user(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    u, chat = update.effective_user, update.effective_chat
    if u is None or u.is_bot:
        return
    _store(ctx).upsert_user(u.id, u.username, u.full_name,
                            private_ok=bool(chat and chat.type == "private"))


# ---------- команды ----------

async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    lines = [HELP]
    u = update.effective_user
    net = ctx.application.bot_data.get("net")
    partner = net.directory.by_username(u.username or "") if net else None
    markup = None
    if _cfg(ctx).managers and _is_manager(ctx, update):
        lines.insert(0, "Ты в списке руководителей. Каждое утро в 08:00 сюда приходит компактная сводка по сети, "
                        "а по пятницам в 19:00 итоговый разрез за неделю (Сб-Пт).\n")
    elif partner:
        first_name = partner.name.split()[-1] if partner.name else ""
        lines.insert(0, f"Рад видеть тебя на связи, {first_name}. Твоя вкладка «{partner.name}» подключена: "
                        "по вечерам в 18:30 буду присылать короткую сводку по дню, а в пятницу в 18:00 помогу "
                        "закрыть неделю и составить план.\n")
    elif update.effective_chat.type == "private":
        lines = ["Рад знакомству. Я твой личный ассистент по партнёрской сети: помогаю бережно вести контакты, "
                 "планировать неделю и вовремя замечать, кому стоит написать.\n\n"
                 "Если ты только начинаешь работу в системе, нажми кнопку ниже. За минуту создам твою "
                 "персональную вкладку в таблице и пришлю короткую шпаргалку."]
        markup = InlineKeyboardMarkup([[InlineKeyboardButton("Создать мою вкладку", callback_data="join")]])
    await update.effective_message.reply_text("\n".join(lines), reply_markup=markup)


# ---------- новые партнёры ----------

async def _ask_name(ctx, update: Update) -> None:
    u = update.effective_user
    if not u.username:
        await ctx.bot.send_message(
            update.effective_chat.id,
            "Чтобы я мог безошибочно связывать твой профиль с таблицей, укажи в Telegram имя пользователя: "
            "Настройки -> Имя пользователя. После этого нажми /join, и мы сразу создадим вкладку.")
        return
    ctx.user_data["join"] = True
    await ctx.bot.send_message(update.effective_chat.id,
                               "Напиши, пожалуйста, свои фамилию и имя (например: Иванова Мария). "
                               "Так будет называться твоя личная вкладка в таблице.")


async def on_join_button(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    await update.callback_query.answer()
    await _ask_name(ctx, update)


async def cmd_join(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if update.effective_chat.type != "private":
        await update.effective_message.reply_text(
            "Чтобы сохранить личную историю и переписку чистой, напиши эту команду мне в личные сообщения.")
        return
    await _ask_name(ctx, update)


async def _notify_managers(ctx, text: str) -> None:
    for chat_id in _manager_ids(ctx)[0]:
        try:
            await _send(ctx, chat_id, text)
        except Exception:
            log.exception("Не удалось уведомить руководителя %s", chat_id)


# ---------- планы из чатов ----------

async def _take_chat_plan(ctx, text: str, username: str, full_name: str, sent) -> tuple[str, dict | None]:
    """Разбирает сообщение с планом и сохраняет его как план из чата. Итог: saved, kept (у партнёра уже
    есть план через /plan), nobody (автора нет в справочнике партнёров) или empty (цифр плана не нашлось)."""
    cfg = _cfg(ctx)
    cached = ctx.application.bot_data.get("net")
    net = cached or await _network(ctx, with_gids=False)
    partner = find_partner(net.directory, username, full_name)
    if partner is None and cached is not None:   # партнёра могли добавить после последней сверки с таблицей
        net = await _network(ctx, with_gids=False)
        partner = find_partner(net.directory, username, full_name)
    if partner is None:
        return "nobody", None
    day = sent.astimezone(cfg.tz).date() if sent else _today(cfg)
    _, _, _, products = await _load_money_snapshot(ctx, _today(cfg))
    plan = parse_chat_plan(text, day, products or DEFAULT_PRODUCTS)
    if plan is None:
        return "empty", None
    plan["partner"] = partner.name
    plan["updated_at"] = datetime.now(cfg.tz).strftime("%d.%m.%Y %H:%M")
    store = _store(ctx)
    if not save_chat_plan(store, plan):
        return "kept", plan
    try:
        await asyncio.to_thread(_save_plans_sheet, ctx, store.get_weekly_plans())
    except Exception:
        log.exception("Не удалось записать лист «Планы на неделю»")
    return "saved", plan


def _plan_week_label(plan: dict) -> str:
    return week_label(date.fromisoformat(plan["week_start"]), date.fromisoformat(plan["week_end"]))


async def on_group_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Партнёр написал план в общем чате: записываем и показываем ему в личке, что поняли."""
    msg, u = update.effective_message, update.effective_user
    if msg is None or u is None or u.is_bot or not looks_like_plan(msg.text or ""):
        return
    result, plan = await _take_chat_plan(ctx, msg.text, u.username or "", u.full_name or "", msg.date)
    if result != "saved":
        log.info("План из чата не записан (%s): @%s", result, u.username)
        return
    try:
        await ctx.bot.send_message(
            u.id, f"Увидел твой план в чате и записал его на неделю {_plan_week_label(plan)}:\n"
                  f"{describe_plan(plan)}\n\nЕсли что-то понял не так, набери /plan: новый план заменит этот.",
            parse_mode=ParseMode.HTML)
    except Exception:                            # автор не нажимал Start: план записан, написать некуда
        log.info("План из чата записан, но в личку автору не написать: @%s", u.username)


async def _maybe_plan_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> bool:
    """План текстом в личке: свой или чужой, который руководитель переслал из чата."""
    msg, u = update.effective_message, update.effective_user
    text = msg.text or ""
    if not looks_like_plan(text):
        return False
    username, full_name, sent, foreign = u.username or "", u.full_name or "", msg.date, False
    origin = getattr(msg, "forward_origin", None)
    named = re.search(r"(?mi)^\s*партн[её]р:\s*(.+?)\s*$", text)      # строка шаблона бота «Партнёр: Фамилия Имя»
    if _is_manager(ctx, update) and (origin is not None or named):
        sender = getattr(origin, "sender_user", None)
        foreign, sent = True, getattr(origin, "date", None) or msg.date
        if named:
            username, full_name = "", named.group(1)
        elif sender is not None and not sender.is_bot:
            username, full_name = sender.username or "", sender.full_name or ""
        else:                                    # автор скрыл профиль при пересылке: есть только имя
            username, full_name = "", getattr(origin, "sender_user_name", "") or ""
    result, plan = await _take_chat_plan(ctx, text, username, full_name, sent)
    if result == "nobody" and not foreign:
        return False                             # пишет не партнёр: это не план для сверки
    whose = f"{e(plan['partner'])}, неделя" if foreign and plan else "твой план на неделю"
    if result == "saved":
        tail = ("В /plan_all он пойдёт с пометкой «план из чата»." if foreign
                else "Если что-то понял не так, набери /plan: новый план заменит этот.")
        reply = f"Записал: {whose} {_plan_week_label(plan)}.\n{describe_plan(plan)}\n\n{tail}"
    elif result == "kept":
        reply = (f"На неделю {_plan_week_label(plan)} план уже сдан через /plan"
                 + (f" ({e(plan['partner'])})" if foreign else "") + ". Его не трогаю.")
    elif result == "nobody":
        reply = ("Не нашёл автора в справочнике партнёров" + (f": {e(full_name)}" if full_name else "")
                 + ". Проверь ник и имя на листе «Партнёры».")
    else:
        reply = ("Не нашёл в тексте цифр плана: первый контакт, повторное касание или продажи. "
                 "Надёжнее всего сдать план командой /plan.")
    await msg.reply_text(reply, parse_mode=ParseMode.HTML)
    return True


# ---------- вопросы из лички: человек пишет боту, руководитель отвечает через бота ----------

async def cmd_questions(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """/questions: вопросы из лички приходят тому руководителю, кто набрал команду; /questions off выключает."""
    if not _is_manager(ctx, update):
        return await _deny(update)
    store, u = _store(ctx), update.effective_user
    if update.effective_chat.type != "private":
        await update.effective_message.reply_text("Эту команду набери у меня в личке: вопросы приходят туда.")
        return
    if (ctx.args or [""])[0].lower() in {"off", "выкл", "стоп"}:
        store.set_setting("questions_to", "")
        await update.effective_message.reply_text("Вопросы больше никому не пересылаю. Включить: /questions")
        return
    net = ctx.application.bot_data.get("net")
    partner = net.directory.by_username(u.username or "") if net else None
    store.set_setting("questions_to", str(u.id))
    store.set_setting("questions_name", partner.name.split()[-1] if partner else (u.first_name or ""))
    await update.effective_message.reply_text(
        "Готово. Всё, что мне напишут в личку обычным сообщением, я буду приносить сюда. "
        "Чтобы ответить, ответь на сообщение с вопросом (свайп влево или «Ответить»): твой текст уйдёт автору от моего имени. "
        "Выключить: /questions off")


async def _maybe_answer(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> bool:
    """Руководитель ответил на сообщение с вопросом: несём ответ тому, кто спрашивал."""
    msg, u = update.effective_message, update.effective_user
    store = _store(ctx)
    asked = getattr(msg, "reply_to_message", None)
    if asked is None or str(u.id) != (store.get_setting("questions_to") or ""):
        return False
    found = store.question(asked.message_id)
    if found is None:
        return False
    user_id, user_msg_id, who = found
    try:
        await ctx.bot.send_message(
            user_id, f"Ответ на твой вопрос:\n\n{msg.text}",
            reply_parameters=ReplyParameters(message_id=user_msg_id, allow_sending_without_reply=True))
    except Exception:
        log.exception("Не удалось передать ответ на вопрос")
        await msg.reply_text(f"Не получилось передать ответ: {who or 'автор'} остановил бота или удалил чат.")
        return True
    await msg.reply_text(f"Передал ответ: {who}." if who else "Передал ответ.")
    return True


async def _maybe_question(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> bool:
    """Обычное сообщение боту в личку: передаём руководителю, который включил /questions."""
    msg, u = update.effective_message, update.effective_user
    store = _store(ctx)
    to = store.get_setting("questions_to") or ""
    if not to or str(u.id) == to or not (msg.text or "").strip():
        return False
    net = ctx.application.bot_data.get("net")
    partner = net.directory.by_username(u.username or "") if net else None
    who = partner.name if partner else (u.full_name or "без имени")
    nick = f" (@{u.username})" if u.username else ""
    try:
        sent = await ctx.bot.send_message(
            int(to), f"Вопрос от {who}{nick}:\n\n{msg.text}\n\nОтветь на это сообщение, и я передам ответ.")
    except Exception:
        log.exception("Не удалось передать вопрос")
        return False
    store.add_question(sent.message_id, u.id, msg.message_id, who,
                       datetime.now(_cfg(ctx).tz).strftime("%d.%m.%Y %H:%M"))
    name = store.get_setting("questions_name") or ""
    await msg.reply_text(f"Передал твой вопрос{' ' + name_dative(name) if name else ''}. Ответ придёт сюда.")
    return True


def name_dative(name: str) -> str:
    """«Полина» → «Полине», «Наталья» → «Наталье», «Антон» → «Антону»: кому передали вопрос."""
    n = (name or "").strip()
    low = n.lower()
    if low.endswith("ия"):
        return n[:-1] + "и"
    if low.endswith(("а", "я")):
        return n[:-1] + "е"
    if low.endswith("й"):
        return n[:-1] + "ю"
    if low and low[-1] in "бвгджзклмнпрстфхцчшщ":
        return n + "у"
    return n


async def on_private_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if await _maybe_answer(update, ctx):
        return
    if await _maybe_plan_text(update, ctx):
        return
    if _is_manager(ctx, update) and await _maybe_sale(update, ctx):
        return
    if not ctx.user_data.get("join"):
        await _maybe_question(update, ctx)
        return
    u = update.effective_user
    try:
        name = clean_name(update.effective_message.text)
    except OnboardingError as err:
        await update.effective_message.reply_text(str(err))
        return
    ctx.user_data.pop("join", None)
    await update.effective_message.reply_text("Подготавливаю твою личную вкладку в таблице, это займёт пару секунд...")
    _apply_overrides(ctx)
    try:
        added = await asyncio.to_thread(add_partner, _cfg(ctx), name, u.username or "", _today(_cfg(ctx)))
    except OnboardingError as err:
        await update.effective_message.reply_text(str(err))
        return
    except Exception:
        log.exception("Не удалось добавить партнёра")
        await update.effective_message.reply_text(
            "Сейчас не получилось создать вкладку автоматически. Напиши, пожалуйста, Наталье Сергиенко "
            "(@Natalya_Sergienko) или Полине Кунегиной (@Polina_Kunegina), мы подключим её вручную.")
        await _notify_managers(ctx, f"Не получилось завести вкладку для {name} (@{u.username}).")
        return
    await _send(ctx, update.effective_chat.id,
                f"Всё готово, {e(added.name.split()[-1])}. Твоя персональная вкладка создана:\n"
                f"{added.tab_url}\n\n"
                "Ниже короткая памятка, чтобы сразу почувствовать опору в системе.\n\n" + GUIDE)
    await _notify_managers(ctx, f"Новый участник в песочнице: <b>{e(added.name)}</b> (@{e(u.username)})\n"
                                f"Вкладка: {added.tab_url}")


async def cmd_addpartner(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_manager(ctx, update):
        return await _deny(update)
    args = ctx.args or []
    email = parse_email(" ".join(args))
    nick = next((a for a in args if a.startswith("@")), "")
    try:
        name = clean_name(" ".join(a for a in args if a != nick and a.lower() != email))
    except OnboardingError:
        await update.effective_message.reply_text("Так: /addpartner Иванова Мария @ivanova_m ivanova@gmail.com\n"
                                                  "(ник и почта — по желанию)")
        return
    _apply_overrides(ctx)
    try:
        added = await asyncio.to_thread(add_partner, _cfg(ctx), name, nick, _today(_cfg(ctx)), None, email)
    except OnboardingError as err:
        await update.effective_message.reply_text(str(err))
        return
    await update.effective_message.reply_text(
        f"✅ {added.name} — в песочнице, вкладка: {added.tab_url}\n"
        + (added.access + "\n" if added.access else
           "Доступа к таблице пока нет: /access " + added.name + " почта@gmail.com\n")
        + "Попроси партнёра нажать Start у бота, чтобы он получал напоминания.")


async def cmd_access(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """/access Фамилия Имя почта — записать почту партнёру и выдать доступ «Редактор» к его таблице."""
    if not _is_manager(ctx, update):
        return await _deny(update)
    args = ctx.args or []
    email = parse_email(" ".join(args))
    name = " ".join(a for a in args if a.lower() != email).strip()
    if not (email and name):
        await update.effective_message.reply_text("Так: /access Иванова Мария ivanova@gmail.com")
        return
    _apply_overrides(ctx)
    try:
        res = await asyncio.to_thread(give_access, _cfg(ctx), name, email)
    except OnboardingError as err:
        await update.effective_message.reply_text(str(err))
        return
    await update.effective_message.reply_text(f"{res.name}: {res.access or 'почта записана'}\nВкладка: {res.tab_url}")


async def cmd_promote(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_manager(ctx, update):
        return await _deny(update)
    query = " ".join(ctx.args or []).strip()
    if not query:
        await update.effective_message.reply_text("Так: /promote Иванова Мария")
        return
    _apply_overrides(ctx)
    await update.effective_message.reply_text("Переношу вкладку в основную таблицу…")
    try:
        moved = await asyncio.to_thread(promote, _cfg(ctx), query, _today(_cfg(ctx)))
    except OnboardingError as err:
        await update.effective_message.reply_text(str(err))
        return
    await update.effective_message.reply_text(
        f"✅ {moved.name} теперь в основной таблице со всеми клиентами и часами: {moved.tab_url}"
        + (f"\n{moved.access}" if moved.access else
           f"\nДоступа к основной таблице пока нет: /access {moved.name} почта@gmail.com"))


async def cmd_guide(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    await update.effective_message.reply_text(GUIDE, parse_mode=ParseMode.HTML)


async def cmd_myid(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    await update.effective_message.reply_text(
        f"chat_id: {update.effective_chat.id}\nuser_id: {update.effective_user.id}\n"
        f"username: @{update.effective_user.username or '—'}")


def _schedule_line(cfg) -> str:
    """Расписание, с которым бот реально запущен (из .env на сервере) — видно, применилась ли миграция."""
    days = ["пн", "вт", "ср", "чт", "пт", "сб", "вс"]
    t = lambda x: x.strftime("%H:%M") if x else "выкл"
    weekly = f"{days[cfg.weekly_day]} {t(cfg.weekly_time)}" if cfg.weekly_day is not None else "выкл"
    return (f"Расписание: итоги недели руководителям — {weekly}; пятница: напоминание {t(cfg.friday_remind_time)}, "
            f"факт партнёрам {t(cfg.partner_weekly_time)}")


async def cmd_deploykey(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Ключ сервера для приватного репозитория: его один раз добавляют в GitHub → Deploy keys."""
    if not _is_manager(ctx, update):
        return await _deny(update)
    import os
    data = os.path.dirname(os.path.abspath(_cfg(ctx).db_path))

    def read(name):
        try:
            return open(os.path.join(data, name), encoding="utf-8").read().strip()
        except OSError:
            return ""
    key, status = read("deploy_key.pub"), read("deploy_status")
    deployed, log_tail = read("deployed_commit")[:7], read("deploy_log").splitlines()[-3:]
    if not key:
        await update.effective_message.reply_text(
            "Ключ сервера ещё не создан. Он появится в течение 5 минут после обновления — повторите /deploykey.")
        return
    how = status.split(" ")[0] if status else ""
    state = {"ssh": "✅ Ключ уже работает: сервер забирает обновления по нему. Репозиторий можно делать приватным.",
             "https": "⏳ Ключ пока не добавлен в GitHub, обновления идут по-старому (репозиторий публичный).",
             "fail": "❌ Сервер сейчас не может забрать обновления: добавьте ключ в GitHub."}.get(how, "")
    await update.effective_message.reply_text(
        "Ключ сервера для GitHub. Добавить один раз:\n"
        "1. GitHub → репозиторий urent → Settings → Deploy keys → Add deploy key.\n"
        "2. Title: сервер бота. Key: всё, что ниже, целиком. Галочку «Allow write access» не ставить.\n"
        "3. Add key. Через 5 минут проверьте /deploykey — должна быть зелёная галочка.\n\n"
        f"{key}\n\n{state}" + (f"\nПоследняя проверка: {status.splitlines()[0].split(' ', 1)[1]}" if " " in status else "")
        + (f"\nЗапущена версия: {deployed}" if deployed else "")
        + "\n" + _schedule_line(_cfg(ctx))
        + ("\n⚠ " + status.splitlines()[-1] + "\n" + "\n".join(log_tail) if "сборка не прошла" in status else ""))


async def _build_morning_text(ctx, net) -> str:
    from .onboarding import SANDBOX_DAYS, due_for_promotion
    money_items, _, _, _ = await _load_money_snapshot(ctx, net.today)
    tabs_by_name = {t.name: t for b in net.books for t in b.tabs}
    text = render_managers_morning(net.reporting, tabs_by_name, net.today, money_items, net.main_url(), net.errors,
                                   tab_urls=_tab_urls(net), money_url=await _money_url(ctx),
                                   plans_by_partner=_week_plans(ctx, net, sat_fri_week(net.today - timedelta(days=1))[0],
                                                                money_items))
    due = [x for b in net.books if b.sandbox for x in due_for_promotion(b.directory, net.today)]
    if due:
        text += (f"\n\n🌱 <b>{SANDBOX_DAYS} дней в песочнице — пора переводить в основную таблицу</b>\n"
                 + "\n".join(f"{n} (с {d:%d.%m}) — /promote {n}" for n, d in due))
    return text


async def cmd_report(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_manager(ctx, update):
        return await _deny(update)
    await update.effective_message.reply_text("Собираю сводку…")
    net = await _network(ctx)
    await _send(ctx, update.effective_chat.id, await _build_morning_text(ctx, net))


async def _load_money_snapshot(ctx, today):
    """Читает готовый срез из «Денег» (оборот, неотмеченные оплаты кассы, дерево наставников, продукты)."""
    money_id = await asyncio.to_thread(_setting, ctx, "money_sheet")
    if not money_id:
        return [], [], PartnerTree(), []
    cfg = _cfg(ctx)

    def _fetch():
        from .setup_sheet import Sheet
        from .sheets import google_session
        sh = Sheet(google_session(cfg.service_account_file), money_id)
        return parse_money_sheet_snapshot(sh, today)

    try:
        return await asyncio.to_thread(_fetch)
    except Exception:
        log.exception("Не удалось прочитать срез из таблицы «Деньги»")
        return [], [], PartnerTree(), []


async def _load_transfers(ctx, today) -> list[list]:
    """Переводы и перезачёты из «Денег»: в продажи не входят, в сводке идут отдельной строкой."""
    money_id = await asyncio.to_thread(_setting, ctx, "money_sheet")
    if not money_id:
        return []
    cfg = _cfg(ctx)

    def _fetch():
        from .setup_sheet import Sheet
        from .sheets import google_session
        sh = Sheet(google_session(cfg.service_account_file), money_id)
        return parse_transfers(sh.get_values(f"'{TRANSFERS_TAB}'!A1:H5000"), today)

    try:
        return await asyncio.to_thread(_fetch)
    except Exception:
        log.info("Лист «%s» пока не прочитан", TRANSFERS_TAB, exc_info=True)
        return []


async def _refresh_week_sheet(ctx, net) -> None:
    """Лист «Итоги недели, новый»: план и факт текущей недели со стрелками к прошлой."""
    try:
        from .report import week_sheet
        money_items, _, tree, _ = await _load_money_snapshot(ctx, net.today)
        start, _ = sat_fri_week(net.today)
        plans = _week_plans(ctx, net, start, money_items)
        await asyncio.to_thread(week_sheet, _cfg(ctx), net, plans, money_items, tree)
    except Exception:
        log.exception("Не удалось записать лист плана и факта недели")


def _tab_urls(net) -> dict[str, str]:
    """ФИО → ссылка на вкладку партнёра, для отчётов руководителям."""
    return {s.name: net.tab_url(s.name) for s in net.reporting}


async def _money_url(ctx) -> str:
    """Ссылка на таблицу «Деньги»: ею заканчивается каждый отчёт руководителям."""
    money_id = await asyncio.to_thread(_setting, ctx, "money_sheet")
    return f"https://docs.google.com/spreadsheets/d/{money_id}/edit" if money_id else ""


def _week_plans(ctx, net, start, money_items) -> dict:
    """Планы недели: сданные через /plan, а где их нет, посчитанные из своей цели месяца на вкладке."""
    from .results import week_plans
    return week_plans(_store(ctx), [(b.sheet_id, b.tabs) for b in net.books], start, start + timedelta(days=6),
                      money_items)


async def _plan_context(ctx, username: str) -> dict | None:
    net = await _network(ctx)                # с gid вкладок: после сохранения плана даём ссылку на свою вкладку
    partner = net.directory.by_username(username or "")
    if partner is None:
        return None
    _, _, tab = net.tab_ref(partner.name)
    _, _, tree, products = await _load_money_snapshot(ctx, net.today)
    visible = [(p.name, float(p.price or 0)) for p in products if getattr(p, "visible", True)]
    return {
        "partner": partner.name,
        "tab_url": net.tab_url(partner.name),
        "today": net.today,
        "tab": tab,
        "products": plan_products(visible or DEFAULT_PRODUCTS),
        "downline": tree.downline(partner.name),
        "store": _store(ctx),
        "tz": _cfg(ctx).tz,
    }


def _save_plans_sheet(ctx, plans: list[dict]) -> None:
    from .setup_sheet import Sheet
    from .sheets import google_session
    cfg = _cfg(ctx)
    sid = _store(ctx).get_setting("sheet_id") or cfg.sheet_id
    if not sid:
        return
    sync_plans_sheet(Sheet(google_session(cfg.service_account_file), sid), plans)


async def cmd_week(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_manager(ctx, update):
        return await _deny(update)
    await update.effective_message.reply_text("Собираю итоги недели (Сб-Пт)...")
    net = await _network(ctx)
    start, end = sat_fri_week(net.today)
    nxt_start, _ = next_sat_fri_week(net.today)
    money_items, unmatched, tree, _ = await _load_money_snapshot(ctx, net.today)
    tabs_by_name = {t.name: t for b in net.books for t in b.tabs}
    turnovers = {s.name: compute_turnover(s.name, start, end, money_items, tree, unmatched) for s in net.reporting}
    store = _store(ctx)
    cur_plans = _week_plans(ctx, net, start, money_items)
    nxt_plans = {p["partner"]: p for p in store.get_weekly_plans(nxt_start.isoformat())}
    text = render_managers_weekly(net.reporting, tabs_by_name, start, end, turnovers, cur_plans, nxt_plans,
                                  net.main_url(), money_items=money_items, today=net.today,
                                  transfers=await _load_transfers(ctx, net.today),
                                  tab_urls=_tab_urls(net), money_url=await _money_url(ctx))
    await _send(ctx, update.effective_chat.id, text)


_PLAN_ALL_RE = r"(?i)^/plan(?:@\w+)?[\s_-]*all\b"


def _plan_all_mode(text: str) -> str:
    """cur | prev | next по хвосту команды: «/plan_all прошл», «/plan-all след»."""
    tail = re.sub(r"(?i)^/plan[\s_-]*all(?:@\w+)?", "", (text or "").strip()).strip().lower()
    if any(tail.startswith(p) for p in ("прошл", "пред", "prev", "last", "-1")):
        return "prev"
    if any(tail.startswith(p) for p in ("след", "буд", "next", "+1")):
        return "next"
    return "cur"


async def _build_plan_all(ctx: ContextTypes.DEFAULT_TYPE, mode: str) -> tuple[str, InlineKeyboardMarkup]:
    net = await _network(ctx)                # с gid вкладок: каждое ФИО ведёт на лист партнёра
    weeks = {"cur": sat_fri_week(net.today), "prev": prev_sat_fri_week(net.today),
             "next": next_sat_fri_week(net.today)}
    start, end = weeks[mode]
    tabs_by_name = {t.name: t for b in net.books for t in b.tabs}
    turnovers = {}
    if start <= net.today:
        money_items, unmatched, tree, _ = await _load_money_snapshot(ctx, net.today)
        fact_end = min(end, net.today)
        turnovers = {s.name: compute_turnover(s.name, start, fact_end, money_items, tree, unmatched)
                     for s in net.reporting}
    plans = _week_plans(ctx, net, start, money_items if start <= net.today else None)
    text = render_plans_all(net.reporting, tabs_by_name, start, end, net.today, plans, turnovers,
                            tab_urls={s.name: net.tab_url(s.name) for s in net.reporting},
                            report_url=net.summary_url(), money_url=await _money_url(ctx),
                            cash=cash_summary(money_items, start, min(end, net.today)) if start <= net.today else None)
    labels = {"prev": "Прошлая неделя", "cur": "Сегодня", "next": "Планы на следующую"}
    markup = InlineKeyboardMarkup([[InlineKeyboardButton(labels[m], callback_data=f"planall:{m}")
                                    for m in ("prev", "cur", "next") if m != mode]])
    return text, markup


async def _send_plan_all(ctx, chat_id: int, mode: str) -> None:
    text, markup = await _build_plan_all(ctx, mode)
    chunks = split_rich(text)
    for i, chunk in enumerate(chunks):
        await ctx.bot.send_message(chat_id, chunk, parse_mode=ParseMode.HTML, disable_web_page_preview=True,
                                   reply_markup=markup if i == len(chunks) - 1 else None)


async def cmd_plan_all(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """/plan_all: планы всех партнёров и сверка с фактом (руководителям). Понимает и /plan-all, и /plan all."""
    if not _is_manager(ctx, update):
        return await _deny(update)
    await update.effective_message.reply_text("Собираю планы и факт...")
    await _send_plan_all(ctx, update.effective_chat.id, _plan_all_mode(update.effective_message.text))


async def on_plan_all_button(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    q = update.callback_query
    await q.answer()
    if not _is_manager(ctx, update):
        return
    await _send_plan_all(ctx, q.message.chat_id, (q.data or "").split(":")[-1])


async def cmd_mine(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    net = await _network(ctx)
    partner = net.directory.by_username(update.effective_user.username or "")
    if partner is None:
        await update.effective_message.reply_text(
            "Не нашёл твой профиль на листе «Партнёры». Напиши, пожалуйста, Полине Кунегиной "
            "(@Polina_Kunegina) или Наталье Сергиенко (@Natalya_Sergienko), чтобы подключить твою вкладку.")
        return
    stats = next((s for s in net.stats if s.name == partner.name), None)
    if stats is None:
        await update.effective_message.reply_text(
            "Твоя персональная вкладка сейчас готовится и появится в течение часа. "
            "Я сразу смогу собирать по ней сводки.")
        return
    sid, gid, tab = net.tab_ref(partner.name)
    money_items, unmatched, tree, _ = await _load_money_snapshot(ctx, net.today)
    turnover = compute_turnover(partner.name, net.today, net.today, money_items, tree, unmatched)
    w_start, w_end = sat_fri_week(net.today)
    text = render_partner_daily(stats, tab, net.today, turnover, sid, gid, net.tab_url(partner.name),
                                plan=_week_plans(ctx, net, w_start, money_items).get(partner.name),
                                week_lines=compute_turnover(partner.name, w_start, net.today, money_items).personal_lines)
    prev_s, prev_e = prev_sat_fri_week(net.today)
    markup = InlineKeyboardMarkup([
        [InlineKeyboardButton("Составить план на неделю (/plan)", callback_data="plan:start")],
        [InlineKeyboardButton(f"Отчёт за прошлую неделю ({week_label(prev_s, prev_e)})",
                              callback_data="myweek:prev:new")],
    ])
    await ctx.bot.send_message(update.effective_chat.id, text, parse_mode=ParseMode.HTML,
                               reply_markup=markup, disable_web_page_preview=True)


def _wants_prev_week(args: list[str] | None) -> bool:
    if not args:
        return False
    token = " ".join(args).strip().lower()
    return any(token.startswith(p) for p in ("прошл", "пред", "prev", "last", "-1", "1"))


async def _build_myweek(ctx: ContextTypes.DEFAULT_TYPE, username: str,
                        prev: bool) -> tuple[str | None, InlineKeyboardMarkup | None, str | None]:
    """Собирает (text, markup, error) для недельного отчёта партнёра."""
    net = await _network(ctx)
    partner = net.directory.by_username(username or "")
    if partner is None:
        return None, None, (
            "Не нашёл твой профиль на листе «Партнёры». Напиши, пожалуйста, Полине Кунегиной "
            "(@Polina_Kunegina) или Наталье Сергиенко (@Natalya_Sergienko), чтобы подключить твою вкладку."
        )
    stats = next((s for s in net.stats if s.name == partner.name), None)
    if stats is None:
        return None, None, (
            "Твоя персональная вкладка сейчас готовится и появится в течение часа. "
            "Я сразу смогу собирать по ней сводки."
        )
    _, _, tab = net.tab_ref(partner.name)
    start, end = prev_sat_fri_week(net.today) if prev else sat_fri_week(net.today)
    other_s, other_e = sat_fri_week(net.today) if prev else prev_sat_fri_week(net.today)
    money_items, unmatched, tree, _ = await _load_money_snapshot(ctx, net.today)
    turnover = compute_turnover(partner.name, start, end, money_items, tree, unmatched)
    plan = _week_plans(ctx, net, start, money_items).get(partner.name)
    text = render_partner_weekly(stats, tab, start, end, turnover, plan, net.tab_url(partner.name))
    if prev:
        btn = InlineKeyboardButton(f"Текущая неделя ({week_label(other_s, other_e)})", callback_data="myweek:cur:edit")
    else:
        btn = InlineKeyboardButton(f"Прошлая неделя ({week_label(other_s, other_e)})", callback_data="myweek:prev:edit")
    return text, InlineKeyboardMarkup([[btn]]), None


async def cmd_myweek(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    prev = _wants_prev_week(ctx.args)
    text, markup, err = await _build_myweek(ctx, update.effective_user.username or "", prev=prev)
    if err:
        await update.effective_message.reply_text(err)
        return
    await ctx.bot.send_message(update.effective_chat.id, text, parse_mode=ParseMode.HTML,
                               reply_markup=markup, disable_web_page_preview=True)


async def on_myweek_button(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    q = update.callback_query
    await q.answer()
    parts = (q.data or "").split(":")
    prev = len(parts) >= 2 and parts[1] == "prev"
    mode = parts[2] if len(parts) >= 3 else "edit"
    text, markup, err = await _build_myweek(ctx, update.effective_user.username or "", prev=prev)
    if err:
        await q.message.reply_text(err)
        return
    if mode == "new":
        await ctx.bot.send_message(q.message.chat_id, text, parse_mode=ParseMode.HTML,
                                   reply_markup=markup, disable_web_page_preview=True)
    else:
        await q.edit_message_text(text, parse_mode=ParseMode.HTML,
                                  reply_markup=markup, disable_web_page_preview=True)


async def cmd_bindchat(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_manager(ctx, update):
        return await _deny(update)
    msg, chat = update.effective_message, update.effective_chat
    if chat.type == "private":
        await msg.reply_text("Эту команду нужно отправить в чате партнёров (можно внутри темы).")
        return
    thread = msg.message_thread_id if msg.is_topic_message else None
    store = _store(ctx)
    chats = parse_chats(_partners_chat(ctx))
    here = (chat.id, thread)
    if ctx.args and ctx.args[0].lower() in {"off", "убрать", "remove"}:
        chats = [c for c in chats if c != here]
        store.set_setting("partners_chat", format_chats(chats))
        await msg.reply_text("Готово: сюда напоминания больше не присылаю." + (
            f" Осталось чатов: {len(chats)}." if chats else " Других чатов не осталось — привяжите новый: /bindchat"))
        return
    if here not in chats:
        chats.append(here)
    store.set_setting("partners_chat", format_chats(chats))
    await msg.reply_text("✅ Готово: напоминания для партнёров буду присылать и сюда"
                         + (f" (всего чатов: {len(chats)})." if len(chats) > 1 else ".")
                         + "\nОтвязать этот чат: /bindchat off")


def _sheet_id_from(text: str) -> str | None:
    m = re.search(r"/d/([A-Za-z0-9_-]{20,})", text) or re.fullmatch(r"([A-Za-z0-9_-]{20,})", text)
    return m.group(1) if m else None


async def _set_book(update: Update, ctx, key: str, sandbox: bool) -> None:
    if not _is_manager(ctx, update):
        return await _deny(update)
    sid = _sheet_id_from(" ".join(ctx.args or []).strip())
    if not sid:
        await update.effective_message.reply_text(
            f"Пришли команду со ссылкой: /{'setsandbox' if sandbox else 'setsheet'} https://docs.google.com/spreadsheets/d/…")
        return
    old = _store(ctx).get_setting(key)
    _store(ctx).set_setting(key, sid)
    await update.effective_message.reply_text("Проверяю таблицу и создаю вкладки — это займёт до пары минут…")
    net = await _network(ctx)
    book = next((b for b in net.books if b.sheet_id == sid), None)
    if book is None:
        _store(ctx).set_setting(key, old or "")
        await update.effective_message.reply_text(
            "Не получилось открыть таблицу, оставила прежнюю. Проверь, что адресу "
            "partners-pulse-bot@partners-pulse.iam.gserviceaccount.com дан доступ «Редактор».")
        return
    warnings = await asyncio.to_thread(sync, _cfg(ctx), net)
    net = await _network(ctx)
    what = "Песочница" if sandbox else "Основная таблица"
    text = (f"✅ {what} подключена: партнёров на листе «Партнёры» — {len(book.directory.partners)}.\n"
            "Вкладки, оглавление и сводка готовы.")
    if not book.directory.partners:
        text += "\nДобавь партнёров на лист «Партнёры» (имя, @ник) — через час у них появятся вкладки."
    if warnings:
        text += "\n⚠️ " + "\n⚠️ ".join(warnings)
    await update.effective_message.reply_text(text)


async def cmd_setsheet(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    await _set_book(update, ctx, "sheet_id", sandbox=False)


async def cmd_setsandbox(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    await _set_book(update, ctx, "sandbox_id", sandbox=True)


FOREVER = "2099-12-31T23:59"


def parse_pause_arg(arg: str, now: datetime) -> datetime | None:
    """Понимает 2027-11-10, 10.11.2027, 10.11 и слово «всё»/«стоп» (пауза до /resume)."""
    from datetime import timedelta
    arg = arg.strip().lower()
    if not arg:
        return now.replace(hour=12, minute=0, second=0, microsecond=0, tzinfo=None) + timedelta(days=1)
    if arg in {"всё", "все", "стоп", "навсегда", "forever"}:
        return datetime.fromisoformat(FOREVER)
    m = re.fullmatch(r"(\d{1,2})[./](\d{1,2})(?:[./](\d{2,4}))?", arg)
    try:
        if m:
            d, mo, y = int(m[1]), int(m[2]), m[3]
            year = (int(y) + 2000 if len(y) == 2 else int(y)) if y else now.year
            day = datetime(year, mo, d)
            if not y and day.date() < now.date():
                day = day.replace(year=year + 1)
        else:
            day = datetime.fromisoformat(arg)
    except ValueError:
        return None
    return day.replace(hour=23, minute=59, second=0, microsecond=0, tzinfo=None)


async def cmd_pause(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """/pause — до завтрашнего полудня; /pause 10.11.2027 — до даты включительно; /pause стоп — до /resume."""
    if not _is_manager(ctx, update):
        return await _deny(update)
    cfg = _cfg(ctx)
    until = parse_pause_arg(" ".join(ctx.args or []), datetime.now(cfg.tz))
    if until is None:
        await update.effective_message.reply_text(
            "Так: /pause (до завтра 12:00), /pause 10.11.2027 (до даты) или /pause стоп (пока не скажете /resume)")
        return
    _store(ctx).set_setting("pause_until", until.strftime("%Y-%m-%dT%H:%M"))
    when = "пока не скажете /resume" if until.year >= 2099 else f"до {until:%d.%m.%Y %H:%M}"
    await update.effective_message.reply_text(
        f"⏸ Рассылки на паузе {when}: ни сводок, ни напоминаний. Включить — /resume")


def _events_on(ctx) -> bool:
    return (_store(ctx).get_setting("events") or "off") == "on"


def _drive_id_from(text: str) -> str:
    """ID таблицы (…/d/ID) или папки (…/folders/ID) из ссылки."""
    m = re.search(r"/(?:d|folders)/([A-Za-z0-9_-]{20,})", text or "") or re.search(r"([A-Za-z0-9_-]{25,})", text or "")
    return m.group(1) if m else ""


async def cmd_events(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """/events on|off — мероприятия: справочник, колонки на вкладках, лист «События»."""
    if not _is_manager(ctx, update):
        return await _deny(update)
    arg = (ctx.args[0] if ctx.args else "").lower()
    store = _store(ctx)
    if arg in {"on", "off"}:
        store.set_setting("events", arg)
    on = _events_on(ctx)
    tr, sv = store.get_setting("tracker_sheet"), store.get_setting("sovetnik_folder")
    await update.effective_message.reply_text(
        ("✅ Мероприятия включены: в течение 5 минут появятся справочник «Мероприятия», колонки "
         "«Мероприятие / Был / В Советнике» у партнёров и лист «События»." if on else
         "⏸ Мероприятия выключены. Включить: /events on") +
        f"\nТрекер комьюнити: {'подключён' if tr else 'нет — /settracker ссылка'}"
        f"\nПапка выгрузок Советника: {'подключена' if sv else 'нет — /setsovetnik ссылка на папку'}")


async def cmd_settracker(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_manager(ctx, update):
        return await _deny(update)
    sid = _drive_id_from(" ".join(ctx.args or []))
    if not sid:
        await update.effective_message.reply_text("Так: /settracker ссылка на «Трекер комьюнити»")
        return
    _store(ctx).set_setting("tracker_sheet", sid)
    await update.effective_message.reply_text(
        "✅ Трекер подключён. Дайте боту доступ «Читатель» к этой таблице: "
        "partners-pulse-bot@partners-pulse.iam.gserviceaccount.com")


async def cmd_setplan(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """/setplan ссылка — таблица планирования партнёров: из неё бот берёт режимы."""
    if not _is_manager(ctx, update):
        return await _deny(update)
    sid = _drive_id_from(" ".join(ctx.args or []))
    if not sid:
        await update.effective_message.reply_text("Так: /setplan ссылка на таблицу «Партнёры: роль, режим, цели…»")
        return
    _store(ctx).set_setting("plan_sheet", sid)
    await update.effective_message.reply_text(
        "✅ Таблица планирования подключена. Дайте боту доступ «Читатель»: "
        "partners-pulse-bot@partners-pulse.iam.gserviceaccount.com. В течение часа режимы появятся "
        "на листе «Партнёры» и в заголовках вкладок, а в отчёты пойдут только режимы "
        "«Профессиональный» и «Бизнес-хобби». «Архив» в колонке «Режим» прячет вкладку.")


async def cmd_products(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """/products on|off — колонки «Продукт» и «Покупки» на вкладках партнёров."""
    if not _is_manager(ctx, update):
        return await _deny(update)
    arg = (ctx.args[0] if ctx.args else "").lower()
    if arg not in ("on", "off"):
        state = "включены" if _store(ctx).get_setting("products") == "on" else "выключены"
        await update.effective_message.reply_text(f"Покупки сейчас {state}. Так: /products on или /products off")
        return
    _store(ctx).set_setting("products", arg)
    await update.effective_message.reply_text(
        "✅ Покупки включены: в течение 5 минут у партнёров появятся колонки «Продукт» и «Покупки» "
        "после «Текущего статуса», а в «Откуда пришёл» — список мероприятий." if arg == "on"
        else "⏸ Покупки выключены: колонки остаются, бот перестаёт их заполнять.")


async def cmd_setmoney(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """/setmoney ссылка — закрытая таблица «Деньги»: справочник продуктов, касса, дашборд."""
    if not _is_manager(ctx, update):
        return await _deny(update)
    sid = _drive_id_from(" ".join(ctx.args or []))
    if not sid:
        await update.effective_message.reply_text("Так: /setmoney ссылка на таблицу «Деньги»")
        return
    _store(ctx).set_setting("money_sheet", sid)
    await update.effective_message.reply_text(
        "✅ Таблица «Деньги» подключена. Дайте боту доступ «Редактор»: "
        "partners-pulse-bot@partners-pulse.iam.gserviceaccount.com. Через 5 минут продукты из листа "
        "«Продукты» появятся в списке у партнёров.")


async def _maybe_sale(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> bool:
    """Пересланное уведомление «Новая продажа» → строка в «Кассе вручную» таблицы «Деньги»."""
    from .money import MANUAL_CASH_TAB, parse_sale_message, sale_row
    sale = parse_sale_message(update.effective_message.text or update.effective_message.caption or "")
    if not sale:
        return False
    money = await asyncio.to_thread(_setting, ctx, "money_sheet")
    if not money:
        await update.effective_message.reply_text("Таблица «Деньги» не подключена — некуда записать продажу.")
        return True
    from .setup_sheet import Sheet
    from .sheets import google_session
    sh = Sheet(google_session(_cfg(ctx).service_account_file), money)
    try:
        have = await asyncio.to_thread(sh.get_values, f"'{MANUAL_CASH_TAB}'!G2:G3000")
        if any(str(r[0]).lstrip("№").strip() == sale["number"] for r in have if r):
            await update.effective_message.reply_text(f"Покупка №{sale['number']} уже есть в «Кассе вручную».")
            return True
        await asyncio.to_thread(sh.append, f"'{MANUAL_CASH_TAB}'!A:I", [sale_row(sale)])
    except Exception as exc:
        log.exception("Не удалось записать продажу")
        await update.effective_message.reply_text(f"❌ Не записалось: {exc.__class__.__name__}")
        return True
    await update.effective_message.reply_text(
        f"✅ В кассе: №{sale['number']} · {sale['product']} · {sale['amount']:,.0f} ₽".replace(",", " ")
        + (f" · партнёр {sale['partner']}" if sale["partner"] else "")
        + ". На дашборде — в течение получаса.")
    return True


async def cmd_setadmin(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """/setadmin почта пароль — вход бота в админку (только чтение). Сообщение с паролем бот удаляет."""
    if not _is_manager(ctx, update):
        return await _deny(update)
    msg = update.effective_message
    try:
        await msg.delete()                                    # пароль не остаётся в переписке
    except Exception:
        pass
    if update.effective_chat.type != "private":
        await ctx.bot.send_message(update.effective_chat.id, "Пароль — только в личке бота. Сообщение я удалил.")
        return
    args = ctx.args or []
    if len(args) < 2:
        await ctx.bot.send_message(update.effective_chat.id, "Так: /setadmin почта пароль (сообщение я сразу удалю)")
        return
    email, password = args[0], " ".join(args[1:])
    from .admin_api import Admin, AdminError
    try:
        a = Admin(email, password)
        await asyncio.to_thread(a.login)
        n = len(await asyncio.to_thread(a.purchases, 200))
    except AdminError as exc:
        await ctx.bot.send_message(update.effective_chat.id, f"❌ {exc}")
        return
    except Exception as exc:
        await ctx.bot.send_message(update.effective_chat.id, f"❌ Админка не ответила: {exc.__class__.__name__}")
        return
    store = _store(ctx)
    store.set_setting("admin_email", email)
    store.set_setting("admin_password", password)
    await ctx.bot.send_message(update.effective_chat.id,
                               f"✅ Вошёл в админку, вижу оплаты ({n} последних). Касса в «Деньгах» обновится "
                               "в течение 30 минут, дальше — сама каждые полчаса.")


async def cmd_moneyskip(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """/moneyskip Фамилия Имя — тестовую вкладку не считать в «Деньгах» (повтор — вернуть)."""
    if not _is_manager(ctx, update):
        return await _deny(update)
    name = " ".join(ctx.args or []).strip()
    store = _store(ctx)
    skip = {x.strip() for x in (store.get_setting("money_skip") or "").split(",") if x.strip()}
    if name:
        skip ^= {name}
        store.set_setting("money_skip", ",".join(sorted(skip)))
    await update.effective_message.reply_text("Не считаю в «Деньгах»: " + (", ".join(sorted(skip)) or "никого"))


async def job_money(ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Каждые 30 минут: таблица «Деньги» (если подключена /setmoney)."""
    store = _store(ctx)
    money = await asyncio.to_thread(_setting, ctx, "money_sheet")
    if not money:
        return
    async with _SHEET_LOCK:
        from .money_sync import run
        from .sheets import google_session
        cfg = _cfg(ctx)
        net = await _network(ctx)
        admin = None
        if store.get_setting("admin_email") and store.get_setting("admin_password"):
            from .admin_api import Admin
            admin = Admin(store.get_setting("admin_email"), store.get_setting("admin_password"))
        skip = {x.strip() for x in (_setting(ctx, "money_skip") or "").split(",") if x.strip()}
        try:
            session = google_session(cfg.service_account_file)
            for w in await asyncio.to_thread(run, session, store, net, money,
                                             _setting(ctx, "tracker_sheet") or "", admin, skip,
                                             _setting(ctx, "plan_sheet") or "",
                                             [x for x in (_setting(ctx, "sales_docs") or "").split(",") if x]):
                log.warning(w)
        except Exception:
            log.exception("«Деньги»: не удалось обновить")
        await _refresh_week_sheet(ctx, net)      # продажи пересчитаны: факт недели на листе сразу свежий


async def cmd_setsovetnik(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_manager(ctx, update):
        return await _deny(update)
    fid = _drive_id_from(" ".join(ctx.args or []))
    if not fid:
        await update.effective_message.reply_text("Так: /setsovetnik ссылка на папку с выгрузками Советника")
        return
    _store(ctx).set_setting("sovetnik_folder", fid)
    await update.effective_message.reply_text(
        "✅ Папка подключена. Дайте боту доступ «Читатель» к папке: "
        "partners-pulse-bot@partners-pulse.iam.gserviceaccount.com — бот берёт самый свежий файл.")


_SHEET_LOCK = asyncio.Lock()   # задачи, которые пишут во вкладки по номерам колонок, — по очереди:
                               # иначе одна вставит колонки, а другая запишет по старым номерам


async def job_events(ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Каждые 5 минут, если включено: мероприятия, покупки и лист «События»."""
    if not _events_on(ctx):
        return
    async with _SHEET_LOCK:
        await _job_events(ctx)


async def _job_events(ctx: ContextTypes.DEFAULT_TYPE) -> None:
    from .events_sync import run
    from .sheets import google_session
    cfg, store = _cfg(ctx), _store(ctx)
    net = await _network(ctx)
    try:
        session = google_session(cfg.service_account_file)
        for w in await asyncio.to_thread(run, session, store, net.books, cfg.tz, net.today,
                                         _setting(ctx, "tracker_sheet") or "",
                                         _setting(ctx, "sovetnik_folder") or "",
                                         _setting(ctx, "money_sheet") or "",
                                         (_setting(ctx, "products") or "").lower() == "on"):
            log.warning(w)
    except Exception:
        log.exception("Мероприятия: не удалось обновить")


async def cmd_resume(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_manager(ctx, update):
        return await _deny(update)
    _store(ctx).set_setting("pause_until", "off")
    await update.effective_message.reply_text("▶️ Рассылки снова включены: сводка в 8:00, напоминания в 18:30.")


async def cmd_status(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_manager(ctx, update):
        return await _deny(update)
    net = await _network(ctx, with_gids=False)
    ids, missing = _manager_ids(ctx)
    store = _store(ctx)
    lines = ["<b>Проверка настроек</b>"]
    for b in net.books:
        n = len([s for s in net.stats if s.sandbox == b.sandbox])
        lines.append(f"✅ {'Песочница' if b.sandbox else 'Основная таблица'}: вкладок партнёров {n}, "
                     f"в справочнике {len(b.directory.partners)}")
    if not any(b.sandbox for b in net.books):
        lines.append("⚪️ Песочница не подключена: /setsandbox ссылка")
    lines += [f"❌ {x}" for x in net.errors]
    lines.append(f"Руководители: получают {len(ids)}"
                 + (f", ещё не нажали Start: {', '.join(missing)}" if missing else ""))
    no_start = [p.name for p in net.directory.partners
                if p.username and not (store.user_by_username(p.username) or (0, False))[1]]
    lines.append(f"Партнёры без Start у бота (не получат личные напоминания): {len(no_start)}"
                 + (f" — {', '.join(no_start)}" if no_start else ""))
    chats = parse_chats(_partners_chat(ctx))
    lines.append((f"✅ Чатов для напоминаний: {len(chats)}" if len(chats) > 1 else "✅ Чат для напоминаний привязан")
                 if chats else "⚠️ Чат не привязан: /bindchat в чате партнёров")
    cfg = _cfg(ctx)
    rt = cfg.reminder_time.strftime("%H:%M") if cfg.reminder_time else "выкл"
    lines.append(f"Сводка в {cfg.report_time:%H:%M}, напоминание в {rt}")
    if _paused(ctx):
        until = store.get_setting("pause_until") or QUIET_UNTIL
        shown = "без срока" if until >= FOREVER else "до " + datetime.fromisoformat(until).strftime("%d.%m.%Y %H:%M")
        lines.append(f"⏸ Рассылки на паузе {shown} — /resume, чтобы включить")
    await _send(ctx, update.effective_chat.id, "\n".join(lines))


# ---------- расписание ----------

async def job_morning(ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if _paused(ctx):
        log.info("Пауза рассылок — утреннюю сводку не отправляю")
        return
    net = await _network(ctx)
    texts = [await _build_morning_text(ctx, net)]
    ids, missing = _manager_ids(ctx)
    if missing:
        log.warning("Руководители не нажали Start, сводку им не отправить: %s", missing)
    for chat_id in ids:
        for t in texts:
            try:
                await _send(ctx, chat_id, t)
            except Exception:
                log.exception("Не удалось отправить сводку %s", chat_id)


async def job_friday_remind(ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Пятница 15:00: предупреждение партнёрам дозаполнить таблицу до 18:00 (неделя Сб-Пт)."""
    cfg = _cfg(ctx)
    if cfg.weekly_day is None or datetime.now(cfg.tz).weekday() != cfg.weekly_day:
        return
    if _paused(ctx):
        return
    store = _store(ctx)
    net = await _network(ctx)
    start, end = sat_fri_week(net.today)
    await _send_partner_chats(ctx,
                              f"Коллеги, сегодня закрываем неделю {week_label(start, end)} ✨\n\n"
                              "До 18:00 по Москве внесите в свою вкладку касания и продажи за неделю. "
                              "В 18:00 бот пришлёт каждому в личные сообщения итоги вашей недели "
                              "и кнопку /plan: пара минут, и план на следующую неделю готов.\n\n"
                              "Останется переслать оба сообщения в тему План/факт, и неделя закрыта."
                              + _chat_links(ctx, net),
                              "Не удалось отправить пятничное напоминание в чат")
    for s in net.stats:
        p = next((x for x in net.directory.partners if x.name == s.name), None)
        found = store.user_by_username(p.username) if p and p.username else None
        if not found or not found[1]:
            continue
        try:
            await _send(ctx, found[0], render_friday_reminder(s.name, start, end, net.tab_url(s.name)))
        except Exception:
            log.exception("Не удалось отправить пятничное напоминание %s", s.name)


async def job_partner_weekly(ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Пятница 18:00: готовый недельный отчёт (Сб-Пт) каждому партнёру в личку + кнопка /plan."""
    cfg = _cfg(ctx)
    if cfg.weekly_day is None or datetime.now(cfg.tz).weekday() != cfg.weekly_day:
        return
    if _paused(ctx):
        return
    store = _store(ctx)
    net = await _network(ctx)
    start, end = sat_fri_week(net.today)
    nxt_start, nxt_end = next_sat_fri_week(net.today)
    money_items, unmatched, tree, _ = await _load_money_snapshot(ctx, net.today)
    cur_plans = _week_plans(ctx, net, start, money_items)
    markup = InlineKeyboardMarkup([[
        InlineKeyboardButton(f"Составить план ({week_label(nxt_start, nxt_end)})", callback_data="plan:start")
    ]])
    for s in net.stats:
        p = next((x for x in net.directory.partners if x.name == s.name), None)
        found = store.user_by_username(p.username) if p and p.username else None
        if not found or not found[1]:
            continue
        _, _, tab = net.tab_ref(s.name)
        turnover = compute_turnover(s.name, start, end, money_items, tree, unmatched)
        report_msg = render_partner_weekly(s, tab, start, end, turnover, cur_plans.get(s.name), net.tab_url(s.name))
        try:
            await _send(ctx, found[0], report_msg)
            await ctx.bot.send_message(
                found[0],
                "Отчёт выше готов для пересылки в тему «План/факт».\n\n"
                f"Когда отправишь его, нажми кнопку ниже, чтобы за 1 минуту зафиксировать план на новую неделю ({week_label(nxt_start, nxt_end)}):",
                reply_markup=markup,
            )
        except Exception:
            log.exception("Не удалось отправить недельный отчёт партнёру %s", s.name)


async def job_weekly(ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Пятница 19:00: итоги недели Сб-Пт руководителям (с контролем «кто не заполнил») + снимок на лист «Итоги недели»."""
    cfg = _cfg(ctx)
    if cfg.weekly_day is None or datetime.now(cfg.tz).weekday() != cfg.weekly_day:
        return
    if _paused(ctx):
        log.info("Пауза рассылок — итоги недели не отправляю")
        return
    net = await _network(ctx)
    try:
        from .report import weekly_snapshot
        await asyncio.to_thread(weekly_snapshot, cfg, net)
    except Exception:
        log.exception("Не удалось записать лист «Итоги недели»")
    await _refresh_week_sheet(ctx, net)
    start, end = sat_fri_week(net.today)
    nxt_start, _ = next_sat_fri_week(net.today)
    money_items, unmatched, tree, _ = await _load_money_snapshot(ctx, net.today)
    tabs_by_name = {t.name: t for b in net.books for t in b.tabs}
    turnovers = {s.name: compute_turnover(s.name, start, end, money_items, tree, unmatched) for s in net.reporting}
    store = _store(ctx)
    cur_plans = _week_plans(ctx, net, start, money_items)
    nxt_plans = {p["partner"]: p for p in store.get_weekly_plans(nxt_start.isoformat())}
    text = render_managers_weekly(net.reporting, tabs_by_name, start, end, turnovers, cur_plans, nxt_plans,
                                  net.main_url(), money_items=money_items, today=net.today,
                                  transfers=await _load_transfers(ctx, net.today),
                                  tab_urls=_tab_urls(net), money_url=await _money_url(ctx))
    for chat_id in _manager_ids(ctx)[0]:
        try:
            await _send(ctx, chat_id, text)
        except Exception:
            log.exception("Не удалось отправить итоги недели %s", chat_id)


def _evening_group_text(ctx, net) -> str:
    w_start, w_end = sat_fri_week(net.today)
    return (f"Коллеги, добрый вечер! 🌿\n\n"
            f"Идёт неделя {week_label(w_start, w_end)}. Пять минут перед концом дня, "
            "и ваша вкладка снова показывает правду:\n\n"
            "• у каждого, с кем вы в диалоге, стоит дата следующего шага;\n"
            "• сегодняшние касания и продажи внесены;\n"
            "• часы по этапам — только если вы ведёте учёт нагрузки.\n\n"
            "Личная сводка с прямой ссылкой на вашу вкладку уже ждёт в сообщениях от бота."
            + _chat_links(ctx, net))


async def cmd_remindchat(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """/remindchat — прямо сейчас отправить в чат(ы) партнёров вечернее напоминание (личные сводки не дублирует)."""
    if not _is_manager(ctx, update):
        return await _deny(update)
    chats = parse_chats(_partners_chat(ctx))
    if not chats:
        await update.effective_message.reply_text("Чат не привязан: отправьте /bindchat в чате партнёров.")
        return
    net = await _network(ctx)
    await _send_partner_chats(ctx, _evening_group_text(ctx, net), "напоминание")
    if update.effective_chat.type == "private":
        await update.effective_message.reply_text(f"✅ Отправил напоминание в чатов: {len(chats)}.")


async def job_evening(ctx: ContextTypes.DEFAULT_TYPE) -> None:
    cfg = _cfg(ctx)
    if cfg.weekly_day is not None and datetime.now(cfg.tz).weekday() == cfg.weekly_day:
        return  # в пятницу вместо обычного 18:30 идут 15:00 (напоминание) и 18:00 (недельный отчёт + /plan)
    if _paused(ctx):
        log.info("Пауза рассылок — вечерние напоминания не отправляю")
        return
    store = _store(ctx)
    net = await _network(ctx)
    w_start, w_end = sat_fri_week(net.today)
    await _send_partner_chats(ctx, _evening_group_text(ctx, net), "напоминание")
    directory = net.directory
    money_items, unmatched, tree, _ = await _load_money_snapshot(ctx, net.today)
    lines_by_tab = {}
    if _events_on(ctx):          # день мероприятия: отметить, кто пришёл
        from .events import evening_lines, parse_event_rows
        from .setup_sheet import Sheet
        from .sheets import google_session
        try:
            main_book = next(b for b in net.books if not b.sandbox)
            rows = Sheet(google_session(_cfg(ctx).service_account_file), main_book.sheet_id).get_values(
                "'Мероприятия'!A5:F500")
            evs = {e.key: e for e in parse_event_rows(rows)}
            lines_by_tab = {t.name: evening_lines(t, evs, net.today) for b in net.books for t in b.tabs}
        except Exception:
            log.exception("Мероприятия: не удалось собрать вечерние строки")
    w_start, _ = sat_fri_week(net.today)
    week_plans_now = _week_plans(ctx, net, w_start, money_items)
    for s in net.stats:
        extra = lines_by_tab.get(s.name) or []
        p = next((x for x in directory.partners if x.name == s.name), None)
        found = store.user_by_username(p.username) if p and p.username else None
        if not found or not found[1]:
            continue  # партнёр не нажал Start — написать первым бот не может
        sid, gid, tab = net.tab_ref(s.name)
        turnover = compute_turnover(s.name, net.today, net.today, money_items, tree, unmatched)
        body = render_partner_daily(s, tab, net.today, turnover, sid, gid, net.tab_url(s.name),
                                    plan=week_plans_now.get(s.name),
                                    week_lines=compute_turnover(s.name, w_start, net.today, money_items).personal_lines)
        try:
            await _send(ctx, found[0], "\n".join([body, *extra]))
        except Exception:
            log.exception("Не удалось написать партнёру %s", s.name)


def _track_results(cfg: Config, store: Store, net, money_items: list | None = None,
                   cash: list | None = None) -> None:
    from .results import track, write_month
    from .setup_sheet import Sheet
    from .sheets import google_session
    session = google_session(cfg.service_account_file)
    for b in net.books:
        new = track(store, b.sheet_id, b.tabs, net.today)
        if new:
            log.info("Новые результаты: %s", new)
        write_month(Sheet(session, b.sheet_id), store, b.sheet_id, b.tabs, net.today, money_items, cash)


async def job_results(ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Каждые 5 минут: касания и оплаты месяца → блок «Мой месяц»."""
    async with _SHEET_LOCK:
        await _job_results(ctx)


async def _job_results(ctx: ContextTypes.DEFAULT_TYPE) -> None:
    net = await _network(ctx, with_gids=False)
    try:
        money_items, cash = None, None           # «Деньги» не подключены: продажи считаем по статусам
        if await asyncio.to_thread(_setting, ctx, "money_sheet"):
            money_items, cash = (await _load_money_snapshot(ctx, net.today))[:2]
        await asyncio.to_thread(_track_results, _cfg(ctx), _store(ctx), net, money_items, cash)
    except Exception:
        log.exception("Не удалось посчитать результаты месяца")


async def job_sync(ctx: ContextTypes.DEFAULT_TYPE) -> None:
    async with _SHEET_LOCK:
        await _job_sync(ctx)


async def _job_sync(ctx: ContextTypes.DEFAULT_TYPE) -> None:
    net = await _network(ctx)
    plan = await asyncio.to_thread(_setting, ctx, "plan_sheet")
    for w in await asyncio.to_thread(sync, _cfg(ctx), net, None, plan):
        log.warning(w)
    await _refresh_week_sheet(ctx, net)


def main() -> None:
    cfg = load_config()
    if not cfg.bot_token:
        raise SystemExit("Не задан TELEGRAM_BOT_TOKEN")
    app = Application.builder().token(cfg.bot_token).build()
    app.bot_data["cfg"] = cfg
    app.bot_data["store"] = Store(cfg.db_path)

    app.add_handler(TypeHandler(Update, track_user), group=-1)
    app.add_handler(CommandHandler(["start", "help"], cmd_start))
    app.add_handler(CommandHandler(["guide", "template"], cmd_guide))
    app.add_handler(CommandHandler("myid", cmd_myid))
    app.add_handler(CommandHandler("deploykey", cmd_deploykey))
    app.add_handler(CommandHandler("report", cmd_report))
    app.add_handler(CommandHandler("week", cmd_week))
    app.add_handler(CommandHandler("mine", cmd_mine))
    app.add_handler(CommandHandler("myweek", cmd_myweek))
    app.add_handler(CommandHandler("bindchat", cmd_bindchat))
    app.add_handler(CommandHandler("remindchat", cmd_remindchat))
    app.add_handler(CommandHandler("setsheet", cmd_setsheet))
    app.add_handler(CommandHandler("setsandbox", cmd_setsandbox))
    app.add_handler(CommandHandler("status", cmd_status))
    app.add_handler(CommandHandler("pause", cmd_pause))
    app.add_handler(CommandHandler("questions", cmd_questions))
    app.add_handler(CommandHandler("resume", cmd_resume))
    app.add_handler(CommandHandler("events", cmd_events))
    app.add_handler(CommandHandler("settracker", cmd_settracker))
    app.add_handler(CommandHandler("setsovetnik", cmd_setsovetnik))
    app.add_handler(CommandHandler("setplan", cmd_setplan))
    app.add_handler(CommandHandler("setmoney", cmd_setmoney))
    app.add_handler(CommandHandler("products", cmd_products))
    app.add_handler(CommandHandler("setadmin", cmd_setadmin))
    app.add_handler(CommandHandler("moneyskip", cmd_moneyskip))
    app.add_handler(CommandHandler("join", cmd_join))
    app.add_handler(CommandHandler("addpartner", cmd_addpartner))
    app.add_handler(CommandHandler("access", cmd_access))
    app.add_handler(CommandHandler("promote", cmd_promote))
    # раньше диалога /plan: иначе «/plan-all» и «/plan all» Telegram отдаст как /plan
    app.add_handler(MessageHandler(filters.Regex(_PLAN_ALL_RE), cmd_plan_all))
    app.add_handler(CallbackQueryHandler(on_plan_all_button, pattern=r"^planall:(cur|prev|next)$"))
    app.add_handler(build_plan_handler(_plan_context, _save_plans_sheet))
    app.add_handler(CallbackQueryHandler(on_join_button, pattern=r"^join$"))
    app.add_handler(CallbackQueryHandler(on_myweek_button, pattern=r"^myweek:(cur|prev)(?::(new|edit))?$"))
    app.add_handler(MessageHandler(filters.ChatType.PRIVATE & filters.TEXT & ~filters.COMMAND,
                                   on_private_text))
    # планы текстом из общих чатов; бот видит их, только если у него выключен режим приватности
    app.add_handler(MessageHandler(filters.ChatType.GROUPS & filters.TEXT & ~filters.COMMAND, on_group_text))

    jq = app.job_queue
    jq.run_daily(job_morning, time=cfg.report_time.replace(tzinfo=cfg.tz), name="morning")
    if cfg.friday_remind_time:
        jq.run_daily(job_friday_remind, time=cfg.friday_remind_time.replace(tzinfo=cfg.tz), name="friday_remind")
    if cfg.partner_weekly_time:
        jq.run_daily(job_partner_weekly, time=cfg.partner_weekly_time.replace(tzinfo=cfg.tz), name="partner_weekly")
    jq.run_daily(job_weekly, time=cfg.weekly_time.replace(tzinfo=cfg.tz), name="weekly")
    if cfg.reminder_time:
        jq.run_daily(job_evening, time=cfg.reminder_time.replace(tzinfo=cfg.tz), name="evening")
    jq.run_repeating(job_sync, interval=3600, first=30, name="sync")
    jq.run_repeating(job_results, interval=300, first=60, name="results")
    jq.run_repeating(job_events, interval=300, first=120, name="events")
    jq.run_repeating(job_money, interval=1800, first=180, name="money")

    log.info("Бот запущен: сводка в %s, напоминание в %s, руководители %s",
             cfg.report_time, cfg.reminder_time, cfg.managers)
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
