"""Маленькая база бота (SQLite): кто писал боту и настройки, заданные из Telegram."""
from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    user_id INTEGER PRIMARY KEY,
    username TEXT,
    full_name TEXT,
    private_ok INTEGER DEFAULT 0   -- написал боту /start, значит можно писать в личку
);
CREATE TABLE IF NOT EXISTS status_seen (   -- последний виденный статус клиента
    book TEXT, tab TEXT, client TEXT, status TEXT, PRIMARY KEY (book, tab, client)
);
CREATE TABLE IF NOT EXISTS results (       -- засчитанные результаты (смена статуса)
    book TEXT, tab TEXT, client TEXT, cat TEXT, day TEXT
);
CREATE TABLE IF NOT EXISTS goals_archive ( -- цели и результаты прошлых месяцев
    book TEXT, tab TEXT, month TEXT, cat TEXT, goal REAL, result REAL
);
CREATE TABLE IF NOT EXISTS invitations (    -- журнал приглашений на мероприятия
    book TEXT, tab TEXT, client TEXT, event TEXT,
    contact TEXT DEFAULT '', attended INTEGER DEFAULT 0, registered INTEGER DEFAULT 0,
    status_at_event TEXT,           -- статус клиента в день мероприятия (для «дошёл дальше»)
    first_seen TEXT, current INTEGER DEFAULT 1,
    PRIMARY KEY (book, tab, client, event)
);
CREATE TABLE IF NOT EXISTS purchases (      -- покупки клиентов: пара «клиент — продукт», когда увидели
    book TEXT, tab TEXT, client TEXT, product TEXT, day TEXT,
    PRIMARY KEY (book, tab, client, product)
);
CREATE TABLE IF NOT EXISTS weekly_plans (
    week_start TEXT,
    week_end TEXT,
    partner TEXT,
    first_touches INTEGER DEFAULT 0,
    repeat_touches INTEGER DEFAULT 0,
    personal_sales_json TEXT DEFAULT '[]',
    personal_total REAL DEFAULT 0,
    network_sales_json TEXT DEFAULT '[]',
    network_total REAL DEFAULT 0,
    updated_at TEXT,
    source TEXT DEFAULT 'bot',      -- bot: сдан через /plan; chat: разобран из сообщения в чате
    PRIMARY KEY (week_start, partner)
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS questions (     -- вопрос из лички, переданный руководителю: куда нести ответ
    admin_msg_id INTEGER PRIMARY KEY,      -- сообщение бота с вопросом в чате руководителя
    user_id INTEGER,                       -- кто спросил
    user_msg_id INTEGER,                   -- его сообщение с вопросом
    who TEXT,
    asked_at TEXT
);
"""


class Store:
    def __init__(self, path: str):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.executescript(SCHEMA)
        if "source" not in {r[1] for r in self.db.execute("PRAGMA table_info(weekly_plans)")}:
            with self.db:                       # база старше планов из чатов: добавляем колонку
                self.db.execute("ALTER TABLE weekly_plans ADD COLUMN source TEXT DEFAULT 'bot'")

    def upsert_user(self, user_id: int, username: str | None, full_name: str,
                    private_ok: bool = False) -> None:
        with self.db:
            self.db.execute(
                "INSERT INTO users(user_id, username, full_name, private_ok) VALUES (?,?,?,?)"
                " ON CONFLICT(user_id) DO UPDATE SET username=excluded.username,"
                " full_name=excluded.full_name, private_ok=MAX(users.private_ok, excluded.private_ok)",
                (user_id, (username or "").lower(), full_name, int(private_ok)))

    def user_by_username(self, username: str) -> tuple[int, bool] | None:
        """(user_id, можно ли писать в личку)."""
        row = self.db.execute("SELECT user_id, private_ok FROM users WHERE username=?",
                              (username.lstrip("@").lower(),)).fetchone()
        return (row[0], bool(row[1])) if row else None

    def get_setting(self, key: str) -> str | None:
        row = self.db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return row[0] if row else None

    def set_setting(self, key: str, value: str) -> None:
        with self.db:
            self.db.execute("INSERT INTO settings(key, value) VALUES (?, ?)"
                            " ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))

    # ---------- вопросы из лички ----------

    def add_question(self, admin_msg_id: int, user_id: int, user_msg_id: int, who: str, asked_at: str) -> None:
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO questions VALUES (?,?,?,?,?)",
                            (admin_msg_id, user_id, user_msg_id, who, asked_at))

    def question(self, admin_msg_id: int) -> tuple[int, int, str] | None:
        """(кто спросил, его сообщение, как его зовут) по сообщению бота с вопросом."""
        row = self.db.execute("SELECT user_id, user_msg_id, who FROM questions WHERE admin_msg_id=?",
                              (admin_msg_id,)).fetchone()
        return (row[0], row[1], row[2] or "") if row else None

    # ---------- результаты месяца ----------

    def seen_statuses(self, book: str) -> dict[tuple[str, str], str]:
        rows = self.db.execute("SELECT tab, client, status FROM status_seen WHERE book=?", (book,)).fetchall()
        return {(t, c): st for t, c, st in rows}

    def save_statuses(self, book: str, seen: dict[tuple[str, str], str]) -> None:
        with self.db:
            self.db.execute("DELETE FROM status_seen WHERE book=?", (book,))
            self.db.executemany("INSERT INTO status_seen VALUES (?,?,?,?)",
                                [(book, t, c, st) for (t, c), st in seen.items()])

    def add_results(self, book: str, items: list[tuple[str, str, str, str]]) -> None:
        with self.db:
            self.db.executemany("INSERT INTO results VALUES (?,?,?,?,?)", [(book, *x) for x in items])

    def month_results(self, book: str, month: str) -> dict[tuple[str, str], int]:
        rows = self.db.execute("SELECT tab, cat, COUNT(*) FROM results WHERE book=? AND day LIKE ? "
                               "GROUP BY tab, cat", (book, f"{month}%")).fetchall()
        return {(t, c): n for t, c, n in rows}

    def archive_goals(self, book: str, month: str, rows: list[tuple[str, str, float, float]]) -> None:
        with self.db:
            self.db.executemany("INSERT INTO goals_archive VALUES (?,?,?,?,?,?)",
                                [(book, t, month, c, g, r) for t, c, g, r in rows])

    def has_result(self, book: str, tab: str, client: str, cat: str, month: str) -> bool:
        return self.db.execute("SELECT 1 FROM results WHERE book=? AND tab=? AND client=? AND cat=? "
                               "AND day LIKE ? LIMIT 1", (book, tab, client, cat, f"{month}%")).fetchone() is not None

    # ---------- журнал приглашений на мероприятия ----------

    def invitations(self) -> list[dict]:
        cols = ["book", "tab", "client", "event", "contact", "attended", "registered",
                "status_at_event", "first_seen", "current"]
        rows = self.db.execute(f"SELECT {', '.join(cols)} FROM invitations").fetchall()
        return [dict(zip(cols, r)) for r in rows]

    def save_invitations(self, rows: list[dict]) -> None:
        with self.db:
            self.db.execute("DELETE FROM invitations")
            self.db.executemany(
                "INSERT INTO invitations VALUES (?,?,?,?,?,?,?,?,?,?)",
                [(r["book"], r["tab"], r["client"], r["event"], r.get("contact", ""), int(bool(r.get("attended"))),
                  int(bool(r.get("registered"))), r.get("status_at_event"), r.get("first_seen"),
                  int(bool(r.get("current")))) for r in rows])

    def purchases(self) -> list[tuple]:
        return self.db.execute("SELECT book, tab, client, product, day FROM purchases").fetchall()

    def add_purchases(self, rows: list[tuple]) -> None:
        with self.db:
            self.db.executemany("INSERT OR IGNORE INTO purchases(book, tab, client, product, day) VALUES (?,?,?,?,?)",
                                rows)

    # ---------- планы на неделю (Сб-Пт) ----------

    def save_weekly_plan(self, plan: dict) -> None:
        import json
        with self.db:
            self.db.execute(
                "INSERT INTO weekly_plans(week_start, week_end, partner, first_touches, repeat_touches, "
                "personal_sales_json, personal_total, network_sales_json, network_total, updated_at, source) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(week_start, partner) DO UPDATE SET "
                "week_end=excluded.week_end, first_touches=excluded.first_touches, "
                "repeat_touches=excluded.repeat_touches, personal_sales_json=excluded.personal_sales_json, "
                "personal_total=excluded.personal_total, network_sales_json=excluded.network_sales_json, "
                "network_total=excluded.network_total, updated_at=excluded.updated_at, source=excluded.source",
                (plan["week_start"], plan["week_end"], plan["partner"],
                 int(plan.get("first_touches", 0)), int(plan.get("repeat_touches", 0)),
                 json.dumps(plan.get("personal_sales", []), ensure_ascii=False),
                 float(plan.get("personal_total", 0)),
                 json.dumps(plan.get("network_sales", []), ensure_ascii=False),
                 float(plan.get("network_total", 0)),
                 plan.get("updated_at", ""), plan.get("source") or "bot"),
            )

    def _row_to_plan(self, r) -> dict:
        import json
        return {
            "week_start": r[0],
            "week_end": r[1],
            "partner": r[2],
            "first_touches": r[3],
            "repeat_touches": r[4],
            "personal_sales": json.loads(r[5] or "[]"),
            "personal_total": r[6],
            "network_sales": json.loads(r[7] or "[]"),
            "network_total": r[8],
            "updated_at": r[9] or "",
            "source": r[10] or "bot",
        }

    def get_weekly_plan(self, week_start: str, partner: str) -> dict | None:
        row = self.db.execute(
            "SELECT week_start, week_end, partner, first_touches, repeat_touches, "
            "personal_sales_json, personal_total, network_sales_json, network_total, updated_at, source "
            "FROM weekly_plans WHERE week_start=? AND partner=?",
            (week_start, partner),
        ).fetchone()
        return self._row_to_plan(row) if row else None

    def month_plans(self, month: str) -> list[dict]:
        """Планы недель, которые начались в этом месяце (month: «2026-12»)."""
        return [p for p in self.get_weekly_plans() if str(p["week_start"]).startswith(month)]

    def get_weekly_plans(self, week_start: str | None = None) -> list[dict]:
        q = ("SELECT week_start, week_end, partner, first_touches, repeat_touches, "
             "personal_sales_json, personal_total, network_sales_json, network_total, updated_at, source "
             "FROM weekly_plans")
        if week_start:
            rows = self.db.execute(q + " WHERE week_start=? ORDER BY partner", (week_start,)).fetchall()
        else:
            rows = self.db.execute(q + " ORDER BY week_start DESC, partner").fetchall()
        return [self._row_to_plan(r) for r in rows]
