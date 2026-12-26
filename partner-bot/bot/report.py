"""Загрузка сети из таблиц (основная + песочница новичков) и сборка отчётов.

Без Телеграма, чтобы проверить таблицу:
    python -m bot.report [--date 2026-11-04] [--file сеть.xlsx]
"""
from __future__ import annotations

import argparse
import logging
import re
from dataclasses import dataclass, field
from datetime import date, datetime

from .config import Config, load_config
from .network import (PartnerStats, compute_network, render_morning, render_weekly,
                      summary_rows)
from .partners import Directory
from .setup_sheet import (Sheet, align_client_area, backfill_history, expand_clients, extend_days, bot_guide_is_current, ensure_event_status,
                          ensure_far_step_color, ensure_filter_views, ensure_pause_status,
                          refresh_status_lists, migrate_statuses, header_note_requests,
                          ensure_structure, expand_history, fix_touch_columns, guide_is_current,
                          refresh_stage_criteria, repair_month_block, rewrite_bot_guide,
                          rewrite_guide, sync_modes, upgrade_contact, write_summary, write_week_sheet)
from .setup_sheet import SUMMARY as SUMMARY_TAB
from .sheets import fetch_xlsx, google_session, parse_partners
from .workbook import CLIENT_ROWS, HEADER_ROW, parse_partner_tabs

log = logging.getLogger(__name__)


def sheet_url(sheet_id: str, gid: int | None = None) -> str:
    return f"https://docs.google.com/spreadsheets/d/{sheet_id}/edit" + (f"#gid={gid}" if gid is not None else "")


@dataclass
class Book:
    sheet_id: str
    sandbox: bool
    directory: Directory
    gids: dict[str, int] = field(default_factory=dict)
    tabs: list = field(default_factory=list)          # PartnerTab этой таблицы


@dataclass
class Network:
    today: date
    stats: list[PartnerStats] = field(default_factory=list)
    books: list[Book] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def directory(self) -> Directory:
        return Directory([p for b in self.books for p in b.directory.partners])

    def tab_url(self, partner: str) -> str:
        for b in self.books:
            if partner in b.gids:
                return sheet_url(b.sheet_id, b.gids[partner])
        return ""

    def tab_ref(self, partner: str) -> tuple[str, int | None, object | None]:
        """(sheet_id, gid, PartnerTab) для партнёра."""
        for b in self.books:
            tab = next((t for t in b.tabs if t.name == partner), None)
            if tab is not None or partner in b.gids:
                return b.sheet_id, b.gids.get(partner), tab
        return "", None, None

    @property
    def reporting(self) -> list[PartnerStats]:
        """Партнёры для отчётов руководителям: режимы «Профессиональный» и «Бизнес-хобби».
        Пока режимов нет ни у кого — все. Песочница — всегда (там новички без режима)."""
        from .modes import reporting_names
        main = next((b for b in self.books if not b.sandbox), None)
        names = reporting_names(main.directory.partners) if main else None
        return [s for s in self.stats if names is None or s.sandbox or s.name in names]

    def main_url(self) -> str:
        main = next((b for b in self.books if not b.sandbox), None)
        return sheet_url(main.sheet_id) if main else ""

    def summary_url(self) -> str:
        """Лист «Сводка» основной таблицы; если его gid неизвестен, сама таблица."""
        main = next((b for b in self.books if not b.sandbox), None)
        return sheet_url(main.sheet_id, main.gids.get(SUMMARY_TAB)) if main else ""


def load_network(cfg: Config, today: date, session=None, local_xlsx: bytes | None = None,
                 with_gids: bool = True) -> Network:
    net = Network(today)
    sources = [(cfg.sheet_id, False), (cfg.sandbox_id, True)]
    tabs = []
    for sid, sandbox in sources:
        if not sid and not (local_xlsx and not sandbox):
            continue
        try:
            if local_xlsx is not None and not sandbox:
                data = local_xlsx
            else:
                session = session or google_session(cfg.service_account_file)
                data, _ = fetch_xlsx(sid, cfg.service_account_file, session)
            book = Book(sid, sandbox, Directory.from_records(parse_partners(data) or []))
            if with_gids and session is not None and sid:
                book.gids = Sheet(session, sid).tabs()
            net.books.append(book)
            book.tabs = parse_partner_tabs(data, sandbox=sandbox)
            tabs += book.tabs
        except Exception as exc:
            log.exception("Не удалось прочитать таблицу %s", sid)
            what = "песочницу" if sandbox else "основную таблицу"
            net.errors.append(f"Не удалось прочитать {what}: {exc.__class__.__name__}: {exc}")
    net.stats = compute_network(tabs, today)
    return net


_CLIENT_AREA: dict[tuple[str, str], int] = {}  # (таблица, вкладка) → до какой строки клиентов всё дотянуто
_CRITERIA_DONE: set[tuple[str, str]] = set()   # (таблица, вкладка) — формулы факта уже обновлены
_GUIDE_CHECKED: set[str] = set()                # таблицы, где «Инструкцию» уже сверили с кодом


def sync(cfg: Config, net: Network, session=None, plan_id: str | None = None) -> list[str]:
    """Создаёт вкладки новым партнёрам и обновляет «Сводку». Возвращает предупреждения."""
    warnings = []
    session = session or google_session(cfg.service_account_file)
    stamp = datetime.now(cfg.tz).strftime("%d.%m.%Y %H:%M")
    plan_values = None
    if plan_id:
        try:
            plan_values = Sheet(session, plan_id).get_values("A1:Z300")
        except Exception as exc:
            log.exception("Не удалось прочитать таблицу планирования")
            warnings.append(f"Таблица планирования не читается ({exc.__class__.__name__}): дайте боту доступ «Читатель»")
    for b in net.books:
        try:
            sh = Sheet(session, b.sheet_id)
            toc_stale = False
            if not b.sandbox:
                try:                                # режимы из планирования, архив, подписи вкладок
                    for line in sync_modes(sh, b.directory, plan_values, sh.tabs()):
                        log.info("Режимы: %s", line)
                        toc_stale = toc_stale or line.startswith("архив")   # оглавление — без архивных
                except Exception:
                    log.exception("Не удалось обновить режимы партнёров")
            created = ensure_structure(session, b.sheet_id, b.directory, net.today, sandbox=b.sandbox,
                                       force_toc=toc_stale or b.sheet_id not in _GUIDE_CHECKED)
            upgraded = 0
            moved: set[str] = set()                 # вкладки, где колонки сдвинулись в этом прогоне
            for t in b.tabs:
                if t.name not in b.gids:
                    continue
                try:
                    if upgrade_contact(sh, t, b.gids[t.name]):   # «Контакт (по желанию)» после имени
                        upgraded += 1
                        moved.add(t.name)
                        continue
                except Exception as exc:
                    log.exception("Не удалось добавить колонку контакта на вкладку %s", t.name)
                    warnings.append(f"Вкладка {t.name}: не добавилась колонка контакта ({exc.__class__.__name__})")
                    continue
                try:
                    repair_month_block(sh, t, b.gids[t.name], net.today)
                except Exception:
                    log.exception("Не удалось собрать «Мой месяц» на вкладке %s", t.name)
                if (b.sheet_id, t.name) not in _CRITERIA_DONE:
                    try:
                        refresh_stage_criteria(sh, t)
                        fix_touch_columns(sh, t, b.gids[t.name])
                        _CRITERIA_DONE.add((b.sheet_id, t.name))
                    except Exception:
                        log.exception("Не удалось обновить формулы факта на вкладке %s", t.name)
                if t.history_full_soon():      # колонки касаний заканчиваются — добавляем новые
                    expand_history(sh, t, b.gids[t.name])
                    continue                   # колонки сдвинулись: строки проверим в следующий прогон
                try:                           # строки под клиентов: добавить новые, дотянуть формулы факта
                    if t.clients_full_soon():
                        expand_clients(sh, t, b.gids[t.name])
                    elif t.client_end > _CLIENT_AREA.get((b.sheet_id, t.name), HEADER_ROW + CLIENT_ROWS):
                        align_client_area(sh, t, b.gids[t.name])
                    _CLIENT_AREA[(b.sheet_id, t.name)] = t.client_end
                except Exception as exc:
                    log.exception("Не удалось добавить строки клиентов на вкладке %s", t.name)
                    warnings.append(f"Вкладка {t.name}: не добавились строки под клиентов ({exc.__class__.__name__})")
                try:                           # дни в блоке часов: до конца следующего месяца
                    extend_days(sh, t, b.gids[t.name], net.today)
                except Exception as exc:
                    log.exception("Не удалось добавить дни на вкладке %s", t.name)
                    warnings.append(f"Вкладка {t.name}: не добавились дни в блок часов ({exc.__class__.__name__})")
            try:                                    # страховка к скрипту: шаги, не попавшие в историю
                backfill_history(sh, [t for t in b.tabs if t.time_col is not None and t.name not in moved],
                                 net.today)
            except Exception:
                log.exception("Не удалось дописать пропущенные шаги в историю %s", b.sheet_id)
            try:                                    # режим фильтрации «Без отказов» на каждой вкладке
                ensure_filter_views(sh, b.tabs, b.gids)
            except Exception:
                log.exception("Не удалось добавить режим фильтрации в таблицу %s", b.sheet_id)
            if b.sheet_id not in _GUIDE_CHECKED:     # статус «Событие (не клиент)» на старых вкладках
                try:
                    ensure_event_status(sh, b.tabs, b.gids)
                except Exception:
                    log.exception("Не удалось добавить статус «Событие» в таблицу %s", b.sheet_id)
                try:
                    migrate_statuses(sh, [t for t in b.tabs if t.name not in moved])
                    sh.batch([r for t in b.tabs if t.name not in moved and t.name in b.gids
                              for r in header_note_requests(t, b.gids[t.name])])    # подсказки к колонкам
                except Exception:
                    log.exception("Не удалось обновить статусы и подсказки в таблице %s", b.sheet_id)
                try:
                    refresh_status_lists(sh, [t for t in b.tabs if t.name not in moved], b.gids)
                except Exception:
                    log.exception("Не удалось обновить списки статусов в таблице %s", b.sheet_id)
                try:
                    ensure_pause_status(sh, [t for t in b.tabs if t.name not in moved], b.gids)
                except Exception:
                    log.exception("Не удалось добавить статус «Лид на паузе» в таблицу %s", b.sheet_id)
                try:
                    ensure_far_step_color(sh, [t for t in b.tabs if t.name not in moved], b.gids)
                except Exception:
                    log.exception("Не удалось обновить цвета подсветки шага в таблице %s", b.sheet_id)
            if upgraded or (b.sheet_id not in _GUIDE_CHECKED and not guide_is_current(sh, b.sandbox)):
                rewrite_guide(sh, sandbox=b.sandbox)   # инструкция — под новые колонки и новый текст
            if b.sheet_id not in _GUIDE_CHECKED and not bot_guide_is_current(sh):
                try:
                    rewrite_bot_guide(sh)
                except Exception:
                    log.exception("Не удалось обновить лист «Инструкция-бот» в таблице %s", b.sheet_id)
            _GUIDE_CHECKED.add(b.sheet_id)
            if created:
                log.info("Новые вкладки: %s", created)
            mine = [s for s in net.reporting if s.sandbox == b.sandbox]
            write_summary(session, b.sheet_id, summary_rows(mine), stamp)
        except Exception as exc:
            log.exception("Не удалось обновить таблицу %s", b.sheet_id)
            code = getattr(getattr(exc, "response", None), "status_code", None)
            warnings.append("Боту нужен доступ «Редактор» к таблице." if code == 403
                            else f"Не удалось обновить таблицу: {exc.__class__.__name__}")
    return warnings


def weekly_snapshot(cfg: Config, net: Network, session=None) -> None:
    """Снимок недели Сб-Пт на лист «Итоги недели»."""
    from .partner_tree import sat_fri_week, week_label
    session = session or google_session(cfg.service_account_file)
    start, end = sat_fri_week(net.today)
    stamp = datetime.now(cfg.tz).strftime("%d.%m.%Y %H:%M")
    for b in net.books:
        mine = [s for s in net.reporting if s.sandbox == b.sandbox]
        write_summary(session, b.sheet_id, summary_rows(mine), stamp, tab="Итоги недели",
                      title=f"Итоги недели {week_label(start, end)} (снимок)")


def week_sheet(cfg: Config, net: Network, plans_by_partner: dict, money_items: list, tree, session=None) -> None:
    """Живой лист «Итоги недели, новый» в основной таблице: текущая неделя Сб-Пт, план и факт по этапам,
    стрелки к прошлой неделе. Пишется вместе со «Сводкой». Старые «Сводка» и «Итоги недели» не меняются.
    Новички из песочницы идут сюда же, с ростком в имени."""
    from .partner_tree import WEEK_COLUMNS, WEEK_MAIN, sat_fri_week, week_label, week_sheet_rows
    from .workbook import WEEK_TAB
    main = next((b for b in net.books if not b.sandbox), None)
    if main is None:
        return
    session = session or google_session(cfg.service_account_file)
    start, end = sat_fri_week(net.today)
    tabs_by_name = {t.name: t for b in net.books for t in b.tabs}
    rows = week_sheet_rows(net.reporting, tabs_by_name, start, net.today, plans_by_partner, money_items, tree)
    title = [f"{week_label(start, end)}, день {(net.today - start).days + 1} из 7",
             f"Итоги недели: план и факт · обновлено {datetime.now(cfg.tz):%d.%m.%Y %H:%M} · «К прошлой» сравнивает "
             "факт с теми же днями прошлой недели, число рядом это разница. Конверсия это факт к плану, у сети "
             "по тем, кто сдал план. Общее выполнение только по оплатам в кассе"]
    write_week_sheet(session, main.sheet_id, WEEK_TAB, title, WEEK_COLUMNS, rows, WEEK_MAIN, after="Итоги недели")


def morning_text(net: Network) -> str:
    from .onboarding import SANDBOX_DAYS, due_for_promotion
    text = render_morning(net.reporting, net.today, net.main_url(), net.errors)
    due = [x for b in net.books if b.sandbox for x in due_for_promotion(b.directory, net.today)]
    if due:
        text += (f"\n\n🌱 <b>{SANDBOX_DAYS} дней в песочнице — пора переводить в основную таблицу</b>\n"
                 + "\n".join(f"{n} (с {d:%d.%m}) — /promote {n}" for n, d in due))
    return text


def weekly_text(net: Network) -> str:
    return render_weekly(net.reporting, net.today)


def _strip_html(text: str) -> str:
    return re.sub(r"</?[a-z]+>", "", text).replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--file")
    p.add_argument("--date")
    args = p.parse_args()
    cfg = load_config()
    today = date.fromisoformat(args.date) if args.date else datetime.now(cfg.tz).date()
    local = open(args.file, "rb").read() if args.file else None
    net = load_network(cfg, today, local_xlsx=local, with_gids=not local)
    print(_strip_html(morning_text(net)))
    if today.weekday() == 0:
        print("\n" + _strip_html(weekly_text(net)))


if __name__ == "__main__":
    main()
