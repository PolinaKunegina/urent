"""Настройки читаются из переменных окружения (файл .env на сервере)."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from datetime import time
from zoneinfo import ZoneInfo


@dataclass
class Config:
    bot_token: str = ""
    service_account_file: str = "secrets/service-account.json"
    sheet_id: str = ""                       # основная таблица сети на Google Drive
    sandbox_id: str = ""                     # песочница новых партнёров (можно задать /setsandbox)
    sheet_tab: str = "Воронка лидов"
    managers: list[str] = field(default_factory=list)   # @username или числовые id
    partners_file: str = "data/partners.json"
    partners_chat_id: int | None = None      # можно не задавать: /bindchat в чате партнёров
    report_time: time = time(8, 0)
    reminder_time: time | None = time(18, 30)
    friday_remind_time: time | None = time(15, 0)     # пятница 15:00: предупреждение о закрытии недели Сб-Пт
    partner_weekly_time: time | None = time(18, 0)    # пятница 18:00: недельный отчёт партнёрам + кнопка /plan
    weekly_day: int | None = 4                        # итоги недели: 4 = пятница (неделя Сб-Пт)
    weekly_time: time = time(19, 0)                   # пятница 19:00: общая сводка руководителям после дедлайна 18:00
    tz: ZoneInfo = ZoneInfo("Europe/Moscow")
    exclude_status_regex: str = r"отказ"
    closed_status_regex: str = r"стал ментором|оплатил пакет|240|280|650"   # сделка закрыта, касание не нужно
    db_path: str = "data/bot.db"
    write_back: bool = True                  # подсветка и лист с часами (нужна Google Таблица)
    hours_tab: str = "Часы из чата"
    helper_header: str = "След. касание (бот)"


def parse_managers(raw: str) -> list[str]:
    """@ник, ник, числовой id или ссылка t.me/ник — всё приводим к нику в нижнем регистре."""
    out = []
    for x in re.split(r"[,;\s]+", raw):
        x = x.strip()
        if not x:
            continue
        m = re.search(r"(?:t\.me|telegram\.me)/@?([A-Za-z0-9_]+)", x)
        out.append((m.group(1) if m else x).lstrip("@").lower())
    return out


def _time(raw: str) -> time | None:
    raw = raw.strip()
    if not raw or raw.lower() in {"off", "нет", "-"}:
        return None
    h, m = raw.split(":")
    return time(int(h), int(m))


def _bool(raw: str) -> bool:
    return raw.strip().lower() not in {"0", "off", "no", "false", "нет", ""}


def load_config() -> Config:
    env = os.environ.get
    partners_chat = env("PARTNERS_CHAT_ID", "").strip()
    weekly = env("WEEKLY_REPORT_DAY", "4").strip()   # 4 = пятница (неделя Сб-Пт)
    return Config(
        bot_token=env("TELEGRAM_BOT_TOKEN", ""),
        service_account_file=env("GOOGLE_SERVICE_ACCOUNT_FILE", "secrets/service-account.json"),
        sheet_id=env("SHEET_ID", "").strip(),
        sandbox_id=env("SANDBOX_SHEET_ID", "").strip(),
        sheet_tab=env("SHEET_TAB", "Воронка лидов"),
        managers=parse_managers(env("MANAGERS", "")),
        partners_file=env("PARTNERS_FILE", "data/partners.json"),
        partners_chat_id=int(partners_chat) if partners_chat else None,
        report_time=_time(env("REPORT_TIME", "08:00")) or time(8, 0),
        reminder_time=_time(env("REMINDER_TIME", "18:30")),
        friday_remind_time=_time(env("FRIDAY_REMIND_TIME", "15:00")),
        partner_weekly_time=_time(env("PARTNER_WEEKLY_TIME", "18:00")),
        weekly_day=None if weekly.lower() in {"off", "-", ""} else int(weekly),
        weekly_time=_time(env("WEEKLY_REPORT_TIME", "19:00")) or time(19, 0),
        tz=ZoneInfo(env("TZ_NAME", "Europe/Moscow")),
        exclude_status_regex=env("EXCLUDE_STATUS_REGEX", r"отказ"),
        closed_status_regex=env("CLOSED_STATUS_REGEX", r"стал ментором|оплатил пакет|240|280|650"),
        db_path=env("DB_PATH", "data/bot.db"),
        write_back=_bool(env("WRITE_BACK", "on")),
        hours_tab=env("HOURS_TAB", "Часы из чата"),
    )
