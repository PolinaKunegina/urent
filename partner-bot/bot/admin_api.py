"""Оплаты из админки HomoAuthenticus (тот же API, что у её собственного сайта).

Бот входит отдельной учётной записью только с правами на чтение: почту и пароль руководитель
передаёт командой /setadmin в личке бота, бот хранит их у себя на сервере и сразу удаляет сообщение.
Вход: POST /api/auth/login {email, password} → accessToken + refreshToken; дальше Bearer.
Оплаты: GET /api/purchases?page=N&per=200 → {items, total}.
Кто пригласил покупателя, в списке оплат нет: берём из сети — GET /api/network?email=… → {referrer: {name, email}}.
"""
from __future__ import annotations

import logging
import re
import time
from datetime import date, datetime, timedelta, timezone

import requests

from .money import WAITING, Cash

log = logging.getLogger(__name__)
BASE = "https://admin.homauth.ru/api"
MSK = timezone(timedelta(hours=3))
STATUS = {"paid": "оплачена", "pending": "ждёт оплаты", "failed": "не прошла", "refunded": "возвращена"}


class AdminError(Exception):
    pass


NET_TRIES = 3                           # админка иногда не отвечает: чтение повторяем, прежде чем сдаться
NET_PAUSE = 3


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
        for n in range(1, NET_TRIES + 1):
            try:
                return self._get(path, **query)
            except (requests.Timeout, requests.ConnectionError):
                if n == NET_TRIES:
                    raise
                log.warning("Админка не ответила на %s, попытка %d из %d", path, n, NET_TRIES)
                time.sleep(NET_PAUSE * n)

    def _get(self, path: str, **query):
        if not self.access:
            self.login()
        for attempt in range(2):
            r = self.s.get(f"{BASE}{path}", params=query, headers={"Authorization": f"Bearer {self.access}",
                                                                   "Accept": "application/json"}, timeout=30)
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


    def pending_refunds(self) -> list[dict]:
        """«Ждут возврата» со страницы мероприятий: [{purchaseId, amount, name, email, eventTitle}]."""
        res = self.get("/advisor/event-board/refunds")
        return res.get("items", []) if isinstance(res, dict) else res or []

    def referrer(self, email: str) -> dict | None:
        """Кто пригласил человека (его «апline» в сети админки). None — никто или не узнали."""
        res = self.get("/network", email=email)
        if not (isinstance(res, dict) and "referrer" in res):
            res = self.get("/network-graph", email=email)          # дерево сети: {root, referrer}
        ref = res.get("referrer") if isinstance(res, dict) else None
        return ref if isinstance(ref, dict) and (ref.get("name") or ref.get("email")) else None


_LAST_WAITING: dict[str, float] = {}      # прошлый ответ: если список не прочитался, возврат не должен стать продажей


def waiting_refunds(admin: "Admin") -> dict[str, float]:
    """Отменённые записи, по которым деньги ещё не вернули: {номер оплаты: сумма}. Пока возврат не сделан,
    в списке оплат такая покупка стоит как «оплачена»."""
    try:
        got = {str(x["purchaseId"]): _money(x.get("amount")) for x in admin.pending_refunds() if x.get("purchaseId")}
    except Exception as exc:
        log.warning("Админка: список возвратов не прочитан (%s), беру прошлый", exc)
        return dict(_LAST_WAITING)
    _LAST_WAITING.clear()
    _LAST_WAITING.update(got)
    return got


_REF_CACHE: dict[str, tuple[dict | None, datetime]] = {}
REF_TTL = timedelta(minutes=30)         # короткий кэш, чтобы подхватывать ручные переносы клиентов в админке
REF_DAYS = 120                          # реферера ищем только у свежих оплат — старые уже посчитаны


def clear_ref_cache() -> None:
    _REF_CACHE.clear()


def lookup_referrers(admin: "Admin", emails: set[str], now: datetime | None = None,
                     fresh: bool = False) -> dict[str, dict | None]:
    """Рефереры по почтам покупателей, с коротким кэшем (30 мин) или принудительной перепроверкой (fresh=True)."""
    now = now or datetime.now(MSK)
    out = {}
    for e in sorted(emails):
        hit = None if fresh else _REF_CACHE.get(e)
        if hit and now - hit[1] < REF_TTL:
            out[e] = hit[0]
            continue
        try:
            ref = admin.referrer(e)
        except AdminError:
            log.warning("Админка: нет прав на сеть, рефереров не узнать")
            break
        except Exception:
            log.exception("Админка: реферер %s не получен", e)
            if hit:
                out[e] = hit[0]                 # прошлый ответ лучше пустого: без партнёра продажа задвоится
            continue
        _REF_CACHE[e] = (ref, now)
        out[e] = ref
    return out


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


def purchase_to_cash(item: dict, directory=None, waiting: dict[str, float] | None = None) -> Cash | None:
    """Одна оплата админки → строка кассы. Партнёр — реферер покупателя, если админка его отдаёт.
    waiting: оплаты, которые ждут возврата; ещё один признак это пометка «ждёт возврата» в комментарии к оплате."""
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
    label = STATUS.get(status, status)
    pid = str(item.get("id") or "")
    if status == "paid" and not refund and price > 0 and (
            pid in (waiting or {}) or re.search(r"жд[её]т возврат", item.get("comment") or "", re.I)):
        refund = min((waiting or {}).get(pid) or price, price)     # сумма неизвестна: ждёт возврата вся оплата
        points = min(points, price - refund)
        label = f"{WAITING} {refund:,.0f} ₽".replace(",", " ")
    partner = ""
    pname, pemail = _person(item.get("partner") or item.get("referrer"))
    if directory is not None and (pname or pemail):
        hit = next((p for p in directory.partners if pemail and pemail in [e.lower() for e in p.emails]), None)
        if hit:
            partner = hit.name
        elif pname:
            got, known = directory.resolve(pname)
            partner = got if known else ""          # пригласил не партнёр (клиент клиента) — не в зачёт партнёрам
    elif pname:
        partner = pname
    number = str(item.get("numberLabel") or item.get("number") or item.get("id") or "")
    return Cash(day, name or email or "без аккаунта", email, title, price - refund, price - refund - points, points,
                label, number.lstrip("№"), partner, "админка", product=title)


def admin_cash(admin: Admin, directory=None, since: date | None = None, today: date | None = None,
               fresh_refs: bool = False) -> list[Cash]:
    items = admin.purchases()
    today = today or datetime.now(MSK).date()
    need = set()
    for it in items:
        day = _when(it.get("paidAt"))
        _, email = _person(it.get("client"))
        if day and today - day <= timedelta(days=REF_DAYS) and email and not (it.get("partner") or it.get("referrer")):
            need.add(email)
    refs = lookup_referrers(admin, need, fresh=fresh_refs) if need else {}
    waiting = waiting_refunds(admin)
    out = []
    for it in items:
        _, email = _person(it.get("client"))
        if refs.get(email) and not (it.get("partner") or it.get("referrer")):
            it = {**it, "referrer": refs[email]}
        c = purchase_to_cash(it, directory, waiting)
        if c and (since is None or c.day >= since):
            out.append(c)
    return out
