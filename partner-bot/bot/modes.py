"""Режимы партнёров и архив вкладок.

Режим берётся из таблицы планирования партнёров (колонки «Партнёр» и «Режим») и попадает
в лист «Партнёры» (колонка «Режим») и в заголовок вкладки. В отчёты для руководителей идут
только партнёры в режимах «Профессиональный» и «Бизнес-хобби»; вкладки остальных живут как раньше.

«Архив» в колонке «Режим» листа «Партнёры» ставят руками: бот прячет вкладку и переименовывает её
в «_архив · Имя» — так её не считают отчёты и не трогают напоминания. Данные остаются; вернуть —
поставить другой режим, бот вернёт вкладке имя и покажет её.
"""
from __future__ import annotations

import re

from .partners import _key

PROF = "Профессиональный 5×5"
HOBBY = "Бизнес-хобби 3×3"
NO_MODE = "Без режима"
ARCHIVE = "Архив"
MODES = [PROF, HOBBY, NO_MODE, ARCHIVE]
REPORTING = {PROF, HOBBY}
ARCHIVE_PREFIX = "_архив · "
MODE_HEADER = "Режим"


def normalize_mode(text: str) -> str:
    """«Профессиональный бизнес 5×5», «Бизнес- хобби 3*3», «Организовать МК\\nБизнес-хобби» → режим."""
    t = (text or "").lower()
    if "архив" in t:
        return ARCHIVE
    if "проф" in t or re.search(r"5\s*[×x*х]\s*5", t):
        return PROF
    if "хобби" in t or re.search(r"3\s*[×x*х]\s*3", t):
        return HOBBY
    return ""


def _variants(name: str) -> list[str]:
    """«Ирина Смирнова (Ира Смит)» → ключи полного имени и имени в скобках."""
    base = re.sub(r"\(.*?\)", " ", name or "")
    inner = re.findall(r"\((.*?)\)", name or "")
    return [k for k in [_key(base), *(_key(x) for x in inner)] if k]


def parse_plan(values: list[list]) -> dict[str, str]:
    """Таблица планирования: ключ имени → режим (только распознанные)."""
    head_i = next((i for i, r in enumerate(values[:5])
                   if any(str(c).strip().lower().startswith("партн") for c in r)
                   and any(str(c).strip().lower().startswith("режим") for c in r)), None)
    if head_i is None:
        return {}
    head = [str(c).strip().lower() for c in values[head_i]]
    c_name = next(i for i, h in enumerate(head) if h.startswith("партн"))
    c_mode = next(i for i, h in enumerate(head) if h.startswith("режим"))
    out = {}
    for r in values[head_i + 1:]:
        name = str(r[c_name]).strip() if c_name < len(r) else ""
        mode = normalize_mode(str(r[c_mode]) if c_mode < len(r) else "")
        if not name:
            continue
        for k in _variants(name):
            out.setdefault(k, mode or NO_MODE)
    return out


def parse_plan_names(values: list[list]) -> list[str]:
    """Имена из колонки «Партнёр» таблицы планирования (как там написаны)."""
    head_i = next((i for i, r in enumerate(values[:5])
                   if any(str(c).strip().lower().startswith("партн") for c in r)), None)
    if head_i is None:
        return []
    c = next(i for i, h in enumerate(values[head_i]) if str(h).strip().lower().startswith("партн"))
    out = []
    for r in values[head_i + 1:]:
        if any(str(x).strip().lower().startswith("следующ") for x in r):
            break                                   # ниже — «Следующие шаги», это уже не партнёры
        n = str(r[c]).strip() if c < len(r) else ""
        if n and not re.match(r"^\d+$", n):
            out.append(n)
    return out


def plan_mode(partner, plan: dict[str, str]) -> str | None:
    """Режим партнёра по таблице планирования; None — в таблице его нет."""
    for v in [partner.name, *partner.aliases]:
        for k in _variants(v):
            if k in plan:
                return plan[k]
    return None


def mode_updates(partners: list, plan: dict[str, str]) -> dict[str, str]:
    """Что записать в колонку «Режим» листа «Партнёры»: имя → режим.
    «Архив» не трогаем (его ставят руками), остальное — по таблице планирования."""
    out = {}
    for p in partners:
        if p.mode == ARCHIVE:
            continue
        m = plan_mode(p, plan)
        want = m if m is not None else (p.mode or NO_MODE)
        if want != p.mode:
            out[p.name] = want
    return out


def reporting_names(partners: list) -> set[str] | None:
    """Кого включать в отчёты руководителям. None — режимы ещё не заданы, берём всех."""
    if not any(p.mode for p in partners):
        return None
    return {p.name for p in partners if p.mode in REPORTING}


def archive_requests(partners: list, tabs: dict[str, int]) -> list[dict]:
    """Прячет вкладки архивных партнёров и возвращает тех, кого из архива вернули."""
    reqs = []
    for p in partners:
        hidden = ARCHIVE_PREFIX + p.name
        if p.mode == ARCHIVE and p.name in tabs and hidden not in tabs:
            reqs.append({"updateSheetProperties": {
                "properties": {"sheetId": tabs[p.name], "title": hidden, "hidden": True},
                "fields": "title,hidden"}})
        elif p.mode != ARCHIVE and hidden in tabs and p.name not in tabs:
            reqs.append({"updateSheetProperties": {
                "properties": {"sheetId": tabs[hidden], "title": p.name, "hidden": False},
                "fields": "title,hidden"}})
    return reqs


def tab_title(name: str, mode: str) -> str:
    """Заголовок вкладки (A1): «Клиенты — Петрова Анна · режим: Профессиональный 5×5»."""
    return f"Клиенты — {name}" + (f" · режим: {mode}" if mode in REPORTING else "")
