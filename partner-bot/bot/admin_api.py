"""Оплаты из админки HomoAuthenticus (тот же API, что у её собственного сайта).

Бот входит отдельной учётной записью только с правами на чтение: почту и пароль руководитель
передаёт командой /setadmin в личке бота, бот хранит их у себя на сервере и сразу удаляет сообщение.
Вход: POST /api/auth/login {email, password} → accessToken + refreshToken; дальше Bearer.
Оплаты: GET /api/purchases?page=N&per=200 → {items, total}.
"""
from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone

import requests

from .money import Cash

log = logging.getLogger(__name__)
BASE = "https://admin.homauth.ru/api"
MSK = timezone(timedelta(hours=3))
STATUS = {"paid": "оплачена", "pending": "ждёт оплаты", "failed": "не прошла", "refunded": "возвращена"}


class AdminError(Exception):
    pass


class Admin:
    def __init__(self, email: str, password: str, session=None):
        self.email, self.password = email, password
        self.s = session or requests.Session()
        self.access = self.refresh = None

    def login(self) -> None:
        r = self.s.post(f"{BASE}/auth/login", json={"email": self.email, "password": self.password}, timeout=30)
        if r.status_code in (400, 401, 403):
            raise AdminError("админка не пустила: проверьте почту и пароль (/setadmin)")
        r.raise_for_status()
        t = r.json()
        self.access, self.refresh = t.get("accessToken"), t.get("refreshToken")

    def _renew(self) -> None:
        if self.refresh:
            r = self.s.post(f"{BASE}/auth/refresh", json={"refreshToken": self.refresh}, timeout=30)
            if r.ok:
                t = r.json()
                self.access, self.refresh = t.get("accessToken"), t.get("refreshToken", self.refresh)
                return
        self.login()

    def get(self, path: str, **query):
        if not self.access:
            self.login()
        for attempt in range(2):
            r = self.s.get(f"{BASE}{path}", params=query, headers={"Authorization": f"Bearer {self.access}",
                                                                   "Accept": "application/json"}, timeout=60)
            if r.status_code == 401 and attempt == 0:
                self._renew()
                continue
            if r.status_code == 403:
                raise AdminError(f"у учётной записи бота нет прав на {path}")
            r.raise_for_status()
            return r.json()

    def purchases(self, limit: int = 5000) -> list[dict]:
        out, page = [], 1
        while True:
            res = self.get("/purchases", page=page, per=200)
            items = res.get("items", []) if isinstance(res, dict) else res
            out += items
            total = res.get("total", len(out)) if isinstance(res, dict) else len(out)
            if not items or len(out) >= total or len(out) >= limit:
                return out
            page += 1


def _money(x) -> float:
    try:
        return float(str(x).replace(" ", "").replace(",", ".")) if x not in (None, "") else 0.0
    except ValueError:
        return 0.0


def _when(x) -> date | None:
    if not x:
        return None
    try:
        return datetime.fromisoformat(str(x).replace("Z", "+00:00")).astimezone(MSK).date()
    except ValueError:
        return None


def _person(p) -> tuple[str, str]:
    if not isinstance(p, dict):
        return (str(p or ""), "")
    return (p.get("name") or "", (p.get("email") or "").lower())


def purchase_to_cash(item: dict, directory=None) -> Cash | None:
    """Одна оплата админки → строка кассы. Партнёр — реферер покупателя, если админка его отдаёт."""
    day = _when(item.get("paidAt"))
    status = item.get("paymentStatus") or ""
    if not day or status not in ("paid", "refunded"):
        return None
    name, email = _person(item.get("client"))
    if not email and item.get("payerEmail"):
        email = str(item["payerEmail"]).lower()
    prod = item.get("product") or {}
    title = (prod.get("title") or prod.get("slug") or "") if isinstance(prod, dict) else str(prod)
    price = _money(item.get("price"))
    refund = _money(item.get("refundAmount")) if item.get("refundedAt") else 0.0
    points = _money(item.get("bonusSpent"))
    partner = ""
    pname, pemail = _person(item.get("partner") or item.get("referrer"))
    if directory is not None and (pname or pemail):
        hit = next((p for p in directory.partners if pemail and pemail in [e.lower() for e in p.emails]), None)
        partner = hit.name if hit else directory.resolve(pname)[0] if pname else ""
    number = str(item.get("numberLabel") or item.get("number") or item.get("id") or "")
    return Cash(day, name or email or "без аккаунта", email, title, price - refund, price - refund - points, points,
                STATUS.get(status, status), number.lstrip("№"), partner, "админка", product=title)


def admin_cash(admin: Admin, directory=None, since: date | None = None) -> list[Cash]:
    out = []
    for it in admin.purchases():
        c = purchase_to_cash(it, directory)
        if c and (since is None or c.day >= since):
            out.append(c)
    return out
