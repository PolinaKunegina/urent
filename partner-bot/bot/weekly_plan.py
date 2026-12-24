"""Пошаговый диалог «План на неделю (Сб-Пт)» (/plan) и синхронизация на лист «Планы на неделю»."""
from __future__ import annotations

import asyncio
import html
import logging
import re
from collections import defaultdict
from datetime import date, datetime

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import (CallbackQueryHandler, CommandHandler, ContextTypes,
                          ConversationHandler, MessageHandler, filters)

from .funnel import FIRST, REPEAT, title_of
from .partner_tree import (count_touches, fmt_rub, next_sat_fri_week,
                           planned_repeat_touches, sat_fri_week, week_label)
from .workbook import col_letter

log = logging.getLogger(__name__)

PLANS_TAB = "Планы на неделю"
PLANS_HEAD = [
    "Неделя (Сб-Пт)", "Партнёр", f"{FIRST}, план", f"{REPEAT}, план",
    "План личных продаж", "Сумма личных, ₽",
    "План продаж в сетке", "Сумма сетки, ₽", "Обновлено",
]
DEFAULT_PRODUCTS = [
    ("Книга ЛУ", 5000.0),
    ("Пакет ментора", 125000.0),
    ("Пакет Старшего Ментора", 280000.0),
    ("Пакет Ведущего Ментора", 650000.0),
]

FIRST_TOUCHES, REPEAT_TOUCHES, PERSONAL_PICK, PERSONAL_QTY, NETWORK_PICK, NETWORK_QTY, CONFIRM = range(7)


def _e(s: str) -> str:
    return html.escape(str(s or ""), quote=False)


def parse_int(text: str) -> int | None:
    m = re.search(r"\d+", str(text or "").strip())
    return int(m.group(0)) if m else None


def format_sales_cell(items: list[dict]) -> str:
    if not items:
        return ""
    parts = []
    for it in items:
        cnt = int(it.get("count", 0))
        price = float(it.get("price", 0))
        tot = float(it.get("total", cnt * price))
        parts.append(f"{title_of(it['product'], price)}: {cnt} шт x {fmt_rub(price)} = {fmt_rub(tot)}")
    return "; ".join(parts)


def aggregate_downline_plans(plans: list[dict], downline: list[str]) -> tuple[list[dict], float]:
    """Суммирует уже сданные планы личных продаж партнёров из ветки наставника."""
    dset = {x.lower() for x in downline}
    by_prod: dict[str, dict] = {}
    for p in plans:
        if (p.get("partner") or "").lower() not in dset:
            continue
        for item in p.get("personal_sales") or []:
            cnt = int(item.get("count") or 0)
            price = float(item.get("price") or 0)
            prod = title_of(str(item.get("product") or "").strip(), price)
            tot = float(item.get("total") or cnt * price)
            if not prod or cnt <= 0:
                continue
            cur = by_prod.setdefault(prod, {"product": prod, "count": 0, "price": price, "total": 0.0})
            cur["count"] += cnt
            cur["total"] += tot
            if cur["count"]:
                cur["price"] = cur["total"] / cur["count"]
    items = sorted(by_prod.values(), key=lambda x: (-x["total"], x["product"]))
    return items, sum(x["total"] for x in items)


def render_plan_message(plan: dict, has_network: bool = False) -> str:
    """Чистый текст плана на неделю (Сб-Пт), готовый к пересылке в чат «План/факт»."""
    ws = date.fromisoformat(plan["week_start"])
    we = date.fromisoformat(plan["week_end"])
    out = [
        f"<b>План на неделю ({week_label(ws, we)})</b>",
        f"Партнёр: {_e(plan['partner'])}",
        "",
        f"1. {FIRST}: <b>{int(plan.get('first_touches', 0))}</b>",
        f"2. {REPEAT}: <b>{int(plan.get('repeat_touches', 0))}</b>",
    ]
    p_sales = plan.get("personal_sales") or []
    p_tot = float(plan.get("personal_total") or 0)
    if p_sales:
        cnt = sum(int(x.get("count", 0)) for x in p_sales)
        out.append(f"3. План личных продаж: <b>{cnt} шт</b>")
        for it in p_sales:
            c, pr, t = int(it["count"]), float(it["price"]), float(it["total"])
            out.append(f"  - {_e(title_of(it['product'], pr))}: {c} шт по {fmt_rub(pr)} ({fmt_rub(t)})")
        out.append(f"   Общая сумма планируемых продаж: <b>{fmt_rub(p_tot)}</b>")
    else:
        out.append("3. План личных продаж: 0")

    n_sales = plan.get("network_sales") or []
    n_tot = float(plan.get("network_total") or 0)
    if has_network or n_sales or n_tot > 0:
        if n_sales:
            cnt = sum(int(x.get("count", 0)) for x in n_sales)
            out.append(f"4. План продаж в сетке: <b>{cnt} шт</b>")
            for it in n_sales:
                c, pr, t = int(it["count"]), float(it["price"]), float(it["total"])
                out.append(f"  - {_e(title_of(it['product'], pr))}: {c} шт ({fmt_rub(t)})")
            out.append(f"   Сумма планируемых продаж в сетке: <b>{fmt_rub(n_tot)}</b>")
        else:
            out.append("4. План продаж в сетке: 0")
    return "\n".join(out)


def plans_sheet_rows(plans: list[dict]) -> list[list]:
    rows = [PLANS_HEAD]
    for p in plans:
        ws = date.fromisoformat(p["week_start"])
        we = date.fromisoformat(p["week_end"])
        rows.append([
            week_label(ws, we),
            p["partner"],
            int(p.get("first_touches", 0)),
            int(p.get("repeat_touches", 0)),
            format_sales_cell(p.get("personal_sales") or []),
            round(float(p.get("personal_total") or 0)),
            format_sales_cell(p.get("network_sales") or []),
            round(float(p.get("network_total") or 0)),
            p.get("updated_at", "") + (" · из чата" if p.get("source") == "chat" else ""),
        ])
    return rows


def sync_plans_sheet(sh, plans: list[dict]) -> None:
    """Создаёт (если нет) и обновляет лист «Планы на неделю» в таблице «Воронка»."""
    tabs = sh.tabs()
    if PLANS_TAB not in tabs:
        gid = sh.add_tab(PLANS_TAB, rows=500, cols=len(PLANS_HEAD))
        sh.batch([
            {"updateSheetProperties": {
                "properties": {"sheetId": gid, "gridProperties": {"frozenRowCount": 1}},
                "fields": "gridProperties.frozenRowCount",
            }},
            {"repeatCell": {
                "range": {"sheetId": gid, "startRowIndex": 0, "endRowIndex": 1,
                          "startColumnIndex": 0, "endColumnIndex": len(PLANS_HEAD)},
                "cell": {"userEnteredFormat": {"textFormat": {"bold": True}}},
                "fields": "userEnteredFormat.textFormat.bold",
            }},
        ])
    rows = plans_sheet_rows(plans)
    sh.clear(f"'{PLANS_TAB}'!A1:{col_letter(len(PLANS_HEAD) - 1)}5000")
    if rows:
        sh.put(f"'{PLANS_TAB}'!A1", rows, raw=True)


# ---------- клавиатуры диалога ----------

def _products_keyboard(products: list[tuple[str, float]], prefix: str, has_items: bool) -> InlineKeyboardMarkup:
    rows = []
    for idx, (name, price) in enumerate(products):
        label = f"{name} ({fmt_rub(price)})" if price else name
        rows.append([InlineKeyboardButton(label, callback_data=f"{prefix}:pick:{idx}")])
    done_text = "Готово, дальше" if has_items else "Без продаж (0), дальше"
    rows.append([InlineKeyboardButton(done_text, callback_data=f"{prefix}:done")])
    if has_items:
        rows.append([InlineKeyboardButton("Очистить список", callback_data=f"{prefix}:clear")])
    rows.append([InlineKeyboardButton("Отмена", callback_data="plan:cancel")])
    return InlineKeyboardMarkup(rows)


def _qty_keyboard(prefix: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(str(n), callback_data=f"{prefix}:qty:{n}") for n in (1, 2, 3, 5)],
        [InlineKeyboardButton("Назад к продуктам", callback_data=f"{prefix}:back")],
    ])


def _confirm_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("Сохранить и получить текст", callback_data="plan:save")],
        [InlineKeyboardButton("Заполнить заново", callback_data="plan:restart"),
         InlineKeyboardButton("Отмена", callback_data="plan:cancel")],
    ])


def _target_week(today: date) -> tuple[date, date]:
    """В пятницу и субботу планируем новую неделю (Сб-Пт); в остальные дни — текущую Сб-Пт."""
    if today.weekday() == 4:   # пятница: план на неделю, которая стартует завтра в субботу
        return next_sat_fri_week(today)
    return sat_fri_week(today)


def build_plan_handler(load_ctx_fn, save_sheet_fn) -> ConversationHandler:
    """Создаёт ConversationHandler для /plan и кнопки «Заполнить план на неделю».

    load_ctx_fn(ctx, username) -> dict | None:
      {"partner": str, "today": date, "tab": PartnerTab | None, "products": [(name, price)],
       "downline": list[str], "store": Store, "tz": ZoneInfo}
    save_sheet_fn(ctx, plans: list[dict]) -> None
    """

    async def start(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
        if update.callback_query:
            await update.callback_query.answer()
        chat = update.effective_chat
        u = update.effective_user
        if chat.type != "private":
            await update.effective_message.reply_text(
                "Чтобы сохранить личную историю и переписку чистой, напиши эту команду мне в личные сообщения.")
            return ConversationHandler.END

        info = await load_ctx_fn(ctx, u.username or "")
        if not info:
            await ctx.bot.send_message(
                chat.id,
                "Не нашёл твой профиль на листе «Партнёры». Напиши, пожалуйста, Полине Кунегиной "
                "(@Polina_Kunegina) или Наталье Сергиенко (@Natalya_Sergienko), чтобы подключить твою вкладку.",
            )
            return ConversationHandler.END

        today = info["today"]
        ws, we = _target_week(today)
        prev_start, prev_end = sat_fri_week(ws - date.resolution)
        tab = info.get("tab")
        prev_first, prev_rep = count_touches(tab, prev_start, prev_end) if tab else (0, 0)
        auto_rep = planned_repeat_touches(tab, ws, we) if tab else 0

        downline = info.get("downline") or []
        store = info["store"]
        existing_week_plans = store.get_weekly_plans(ws.isoformat())
        down_items, down_total = aggregate_downline_plans(existing_week_plans, downline)

        ctx.user_data["plan_state"] = {
            "partner": info["partner"],
            "tab_url": info.get("tab_url") or "",
            "week_start": ws.isoformat(),
            "week_end": we.isoformat(),
            "products": info.get("products") or DEFAULT_PRODUCTS,
            "auto_repeat": auto_rep,
            "downline": downline,
            "downline_items": down_items,
            "downline_total": down_total,
            "first_touches": 0,
            "repeat_touches": auto_rep,
            "personal_sales": [],
            "network_sales": list(down_items),
            "picked_idx": None,
        }

        hint = f" Для ориентира: на прошлой неделе было {prev_first}." if prev_first else ""
        await ctx.bot.send_message(
            chat.id,
            f"<b>План на неделю ({week_label(ws, we)})</b>\n"
            f"Отчётный период: с субботы по пятницу.\n\n"
            f"Шаг 1 из 4. <b>{FIRST}</b>: со сколькими новыми людьми планируешь первый контакт на этой неделе?{hint}\n"
            f"Напиши число (для выхода можно нажать /cancel).",
            parse_mode=ParseMode.HTML,
        )
        return FIRST_TOUCHES

    async def on_first_touches(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
        n = parse_int(update.effective_message.text)
        if n is None:
            await update.effective_message.reply_text("Пожалуйста, введи целое число (например, 5).")
            return FIRST_TOUCHES
        st = ctx.user_data["plan_state"]
        st["first_touches"] = n
        auto = st["auto_repeat"]
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton(f"Оставить {auto}", callback_data=f"plan:rep:{auto}")],
            [InlineKeyboardButton("Отмена", callback_data="plan:cancel")],
        ])
        await update.effective_message.reply_text(
            f"Шаг 2 из 4. <b>{REPEAT}</b>: сколько повторных касаний планируешь на неделю?\n\n"
            f"По датам «Следующий шаг» на твоей вкладке уже запланировано: <b>{auto}</b>.\n"
            f"Подтверди это число кнопкой или напиши своё.",
            parse_mode=ParseMode.HTML,
            reply_markup=kb,
        )
        return REPEAT_TOUCHES

    async def _ask_personal_sales(chat_id: int, ctx: ContextTypes.DEFAULT_TYPE) -> int:
        st = ctx.user_data["plan_state"]
        items = st["personal_sales"]
        lines = ["Шаг 3 из 4. <b>План личных продаж</b>: выбери продукт (можно добавить несколько позиций)."]
        if items:
            tot = sum(x["total"] for x in items)
            lines.append("Уже в плане:")
            for it in items:
                lines.append(f"  - {_e(it['product'])}: {it['count']} шт ({fmt_rub(it['total'])})")
            lines.append(f"Итого по личным продажам: <b>{fmt_rub(tot)}</b>")
        await ctx.bot.send_message(
            chat_id,
            "\n".join(lines),
            parse_mode=ParseMode.HTML,
            reply_markup=_products_keyboard(st["products"], "ps", bool(items)),
        )
        return PERSONAL_PICK

    async def on_repeat_cb(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
        q = update.callback_query
        await q.answer()
        st = ctx.user_data["plan_state"]
        st["repeat_touches"] = int(q.data.split(":")[-1])
        return await _ask_personal_sales(update.effective_chat.id, ctx)

    async def on_repeat_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
        n = parse_int(update.effective_message.text)
        if n is None:
            await update.effective_message.reply_text("Пожалуйста, введи целое число (например, 5) или нажми кнопку выше.")
            return REPEAT_TOUCHES
        ctx.user_data["plan_state"]["repeat_touches"] = n
        return await _ask_personal_sales(update.effective_chat.id, ctx)

    async def _ask_network_or_confirm(chat_id: int, ctx: ContextTypes.DEFAULT_TYPE) -> int:
        st = ctx.user_data["plan_state"]
        if not st["downline"]:
            return await _ask_confirm(chat_id, ctx)
        items = st["network_sales"]
        lines = [
            f"Шаг 4 из 4. <b>План продаж в твоей сетке</b> (участников в ветке: {len(st['downline'])}).",
        ]
        if items:
            tot = sum(x["total"] for x in items)
            lines.append("По уже сданным планам твоей команды / выбранным позициям:")
            for it in items:
                lines.append(f"  - {_e(it['product'])}: {it['count']} шт ({fmt_rub(it['total'])})")
            lines.append(f"Итого по сетке: <b>{fmt_rub(tot)}</b>")
        else:
            lines.append("Участники твоей ветки ещё не зафиксировали планы на эту неделю. "
                         "Можешь задать ориентир по продуктам вручную или пропустить этот шаг.")
        await ctx.bot.send_message(
            chat_id,
            "\n".join(lines),
            parse_mode=ParseMode.HTML,
            reply_markup=_products_keyboard(st["products"], "ns", bool(items)),
        )
        return NETWORK_PICK

    async def _ask_confirm(chat_id: int, ctx: ContextTypes.DEFAULT_TYPE) -> int:
        st = ctx.user_data["plan_state"]
        plan = {
            "week_start": st["week_start"],
            "week_end": st["week_end"],
            "partner": st["partner"],
            "first_touches": st["first_touches"],
            "repeat_touches": st["repeat_touches"],
            "personal_sales": st["personal_sales"],
            "personal_total": sum(x["total"] for x in st["personal_sales"]),
            "network_sales": st["network_sales"],
            "network_total": sum(x["total"] for x in st["network_sales"]),
        }
        st["draft"] = plan
        preview = render_plan_message(plan, has_network=bool(st["downline"]))
        await ctx.bot.send_message(
            chat_id,
            "Проверь свой план перед сохранением:\n\n" + preview,
            parse_mode=ParseMode.HTML,
            reply_markup=_confirm_keyboard(),
        )
        return CONFIRM

    async def on_sales_pick(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
        q = update.callback_query
        await q.answer()
        prefix, action, *rest = q.data.split(":")
        st = ctx.user_data["plan_state"]
        key = "personal_sales" if prefix == "ps" else "network_sales"
        if action == "done":
            if prefix == "ps":
                return await _ask_network_or_confirm(update.effective_chat.id, ctx)
            return await _ask_confirm(update.effective_chat.id, ctx)
        if action == "clear":
            st[key] = []
            if prefix == "ps":
                return await _ask_personal_sales(update.effective_chat.id, ctx)
            return await _ask_network_or_confirm(update.effective_chat.id, ctx)
        if action == "pick":
            idx = int(rest[0])
            st["picked_idx"] = idx
            name, price = st["products"][idx]
            await ctx.bot.send_message(
                update.effective_chat.id,
                f"Сколько продаж продукта <b>{_e(name)}</b> ({fmt_rub(price)}) планируешь на неделю?\n"
                f"Выбери вариант или напиши число.",
                parse_mode=ParseMode.HTML,
                reply_markup=_qty_keyboard(prefix),
            )
            return PERSONAL_QTY if prefix == "ps" else NETWORK_QTY
        return PERSONAL_PICK if prefix == "ps" else NETWORK_PICK

    async def _add_qty(chat_id: int, ctx: ContextTypes.DEFAULT_TYPE, prefix: str, qty: int) -> int:
        st = ctx.user_data["plan_state"]
        key = "personal_sales" if prefix == "ps" else "network_sales"
        name, price = st["products"][st["picked_idx"]]
        existing = next((x for x in st[key] if x["product"] == name), None)
        if existing:
            existing["count"] += qty
            existing["total"] = existing["count"] * price
        else:
            st[key].append({"product": name, "count": qty, "price": price, "total": qty * price})
        if prefix == "ps":
            return await _ask_personal_sales(chat_id, ctx)
        return await _ask_network_or_confirm(chat_id, ctx)

    async def on_qty_cb(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
        q = update.callback_query
        await q.answer()
        prefix, action, *rest = q.data.split(":")
        if action == "back":
            if prefix == "ps":
                return await _ask_personal_sales(update.effective_chat.id, ctx)
            return await _ask_network_or_confirm(update.effective_chat.id, ctx)
        return await _add_qty(update.effective_chat.id, ctx, prefix, int(rest[0]))

    def on_qty_text(prefix: str):
        async def _handler(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
            n = parse_int(update.effective_message.text)
            if not n or n <= 0:
                await update.effective_message.reply_text("Пожалуйста, введи целое число (например, 5).")
                return PERSONAL_QTY if prefix == "ps" else NETWORK_QTY
            return await _add_qty(update.effective_chat.id, ctx, prefix, n)
        return _handler

    async def on_confirm(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
        q = update.callback_query
        await q.answer()
        action = q.data.split(":")[-1]
        if action == "restart":
            return await start(update, ctx)
        if action == "save":
            st = ctx.user_data["plan_state"]
            plan = st["draft"]
            cfg = ctx.application.bot_data["cfg"]
            store = ctx.application.bot_data["store"]
            plan["updated_at"] = datetime.now(cfg.tz).strftime("%d.%m.%Y %H:%M")
            store.save_weekly_plan(plan)
            all_plans = store.get_weekly_plans()
            try:
                await asyncio.to_thread(save_sheet_fn, ctx, all_plans)
            except Exception:
                log.exception("Не удалось записать лист «Планы на неделю»")
            final_text = render_plan_message(plan, has_network=bool(st["downline"]))
            await ctx.bot.send_message(
                update.effective_chat.id,
                "План сохранён и добавлен на лист «Планы на неделю». Ниже готовое сообщение, которое можно сразу "
                "переслать в чат «План/факт»."
                + (f'\n\n<a href="{html.escape(st["tab_url"])}">Открыть свою вкладку</a>' if st.get("tab_url") else ""),
                parse_mode=ParseMode.HTML, disable_web_page_preview=True,
            )
            await ctx.bot.send_message(update.effective_chat.id, final_text, parse_mode=ParseMode.HTML)
            ctx.user_data.pop("plan_state", None)
            return ConversationHandler.END
        return CONFIRM

    async def cancel(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
        if update.callback_query:
            await update.callback_query.answer()
        ctx.user_data.pop("plan_state", None)
        await ctx.bot.send_message(
            update.effective_chat.id,
            "Заполнение плана остановлено. Вернуться к нему можно в любой момент командой /plan.",
        )
        return ConversationHandler.END

    return ConversationHandler(
        entry_points=[
            CommandHandler("plan", start),
            CallbackQueryHandler(start, pattern=r"^plan:start$"),
        ],
        states={
            FIRST_TOUCHES: [MessageHandler(filters.ChatType.PRIVATE & filters.TEXT & ~filters.COMMAND, on_first_touches)],
            REPEAT_TOUCHES: [
                CallbackQueryHandler(on_repeat_cb, pattern=r"^plan:rep:\d+$"),
                MessageHandler(filters.ChatType.PRIVATE & filters.TEXT & ~filters.COMMAND, on_repeat_text),
            ],
            PERSONAL_PICK: [CallbackQueryHandler(on_sales_pick, pattern=r"^ps:(pick:\d+|done|clear)$")],
            PERSONAL_QTY: [
                CallbackQueryHandler(on_qty_cb, pattern=r"^ps:(qty:\d+|back)$"),
                MessageHandler(filters.ChatType.PRIVATE & filters.TEXT & ~filters.COMMAND, on_qty_text("ps")),
            ],
            NETWORK_PICK: [CallbackQueryHandler(on_sales_pick, pattern=r"^ns:(pick:\d+|done|clear)$")],
            NETWORK_QTY: [
                CallbackQueryHandler(on_qty_cb, pattern=r"^ns:(qty:\d+|back)$"),
                MessageHandler(filters.ChatType.PRIVATE & filters.TEXT & ~filters.COMMAND, on_qty_text("ns")),
            ],
            CONFIRM: [CallbackQueryHandler(on_confirm, pattern=r"^plan:(save|restart)$")],
        },
        fallbacks=[
            CommandHandler("cancel", cancel),
            CallbackQueryHandler(cancel, pattern=r"^plan:cancel$"),
        ],
        per_message=False,
    )
