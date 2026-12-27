"""Пароли (argon2), сессии, CSRF, простая защита от подбора пароля."""
from __future__ import annotations
import hashlib
import hmac
import secrets
import time
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError, InvalidHashError
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

_ph = PasswordHasher()
EMAIL_MAX = 254


def hash_password(pw: str) -> str:
    return _ph.hash(pw)


def verify_password(pw: str, hashed: str) -> bool:
    try:
        return _ph.verify(hashed, pw)
    except (VerifyMismatchError, InvalidHashError):
        return False


def normalize_email(email: str) -> str:
    return (email or "").strip().lower()


DISPOSABLE_DOMAINS = {
    "mailinator.com", "guerrillamail.com", "guerrillamail.net", "guerrillamail.org", "sharklasers.com", "10minutemail.com", "10minutemail.net",
    "temp-mail.org", "tempmail.com", "tempmail.net", "temp-mail.io", "tempail.com", "yopmail.com", "yopmail.net", "trashmail.com", "trashmail.net",
    "getnada.com", "nada.email", "dispostable.com", "maildrop.cc", "throwawaymail.com", "fakeinbox.com", "mailnesia.com", "mohmal.com",
    "emailondeck.com", "mintemail.com", "spamgourmet.com", "mytemp.email", "tmpmail.org", "tmpmail.net", "burnermail.io", "moakt.com",
    "discard.email", "inboxkitten.com", "tempinbox.com", "mailcatch.com", "33mail.com", "anonbox.net", "1secmail.com", "1secmail.net",
    "dropmail.me", "emlhub.com", "tempr.email", "luxusmail.org",
}
_GMAIL = {"gmail.com", "googlemail.com"}
_YANDEX = {"yandex.ru", "ya.ru", "yandex.com", "yandex.kz", "yandex.by", "yandex.ua"}


def email_domain(email: str) -> str:
    return normalize_email(email).rsplit("@", 1)[-1]


def is_disposable(email: str) -> bool:
    return email_domain(email) in DISPOSABLE_DOMAINS


def canonical_email(email: str) -> str:
    """Один человек - одна почта: убираем метки «+что-то», у Gmail точки, сводим синонимы доменов Gmail и Яндекса."""
    e = normalize_email(email)
    local, _, dom = e.rpartition("@")
    local = local.split("+", 1)[0]
    if dom in _GMAIL:
        local, dom = local.replace(".", ""), "gmail.com"
    elif dom in _YANDEX:
        local, dom = local.replace(".", "-"), "yandex.ru"
    return f"{local}@{dom}"


def valid_email(email: str) -> bool:
    e = normalize_email(email)
    return 3 <= len(e) <= EMAIL_MAX and "@" in e and "." in e.rsplit("@", 1)[-1] and " " not in e


def csrf_token(session: dict) -> str:
    tok = session.get("csrf")
    if not tok:
        tok = session["csrf"] = secrets.token_urlsafe(24)
    return tok


def csrf_ok(session: dict, given: str | None) -> bool:
    tok = session.get("csrf")
    return bool(tok and given and secrets.compare_digest(tok, given))


class LoginLimiter:
    """5 неудачных входов с одного адреса/почты - пауза на 5 минут (в памяти процесса)."""
    def __init__(self, limit: int = 5, window: float = 300.0, max_keys: int = 2000):
        self.limit, self.window, self.max_keys, self.fails = limit, window, max_keys, {}

    def _evict(self, ts: float) -> None:
        if len(self.fails) <= self.max_keys:
            return
        expired = [k for k, (_, t) in self.fails.items() if ts - t >= self.window]
        for k in expired:
            self.fails.pop(k, None)
        if len(self.fails) > self.max_keys:
            oldest = sorted(self.fails.items(), key=lambda kv: kv[1][1])[: len(self.fails) // 2]
            for k, _ in oldest:
                self.fails.pop(k, None)

    def blocked(self, key: str) -> bool:
        n, t = self.fails.get(key, (0, 0.0))
        if n >= self.limit and time.time() - t < self.window:
            return True
        if n >= self.limit:
            self.fails.pop(key, None)
        return False

    def fail(self, key: str):
        ts = time.time()
        n, t = self.fails.get(key, (0, 0.0))
        if ts - t >= self.window:
            n = 0
        self.fails[key] = (n + 1, ts)
        self._evict(ts)

    def ok(self, key: str):
        self.fails.pop(key, None)


def password_tag(password_hash: str) -> str:
    return hashlib.sha256(password_hash.encode("utf-8")).hexdigest()[:16]


def tag_matches(expected: str, given: str) -> bool:
    return bool(expected and given and hmac.compare_digest(expected, given))


def make_reset_token(secret_key: str, user_id: int, password_hash: str) -> str:
    return URLSafeTimedSerializer(secret_key, salt="pw-reset").dumps({"uid": int(user_id), "ph": password_tag(password_hash)})


def parse_reset_token(secret_key: str, token: str, max_age: int = 3600) -> tuple[int, str] | None:
    try:
        data = URLSafeTimedSerializer(secret_key, salt="pw-reset").loads(token, max_age=max_age)
    except (BadSignature, SignatureExpired, TypeError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("uid"), int) or not isinstance(data.get("ph"), str):
        return None
    return data["uid"], data["ph"]


def make_verify_token(secret_key: str, user_id: int, email: str) -> str:
    return URLSafeTimedSerializer(secret_key, salt="email-verify").dumps({"uid": int(user_id), "em": normalize_email(email)})


def parse_verify_token(secret_key: str, token: str, max_age: int = 7 * 86400) -> tuple[int, str] | None:
    try:
        data = URLSafeTimedSerializer(secret_key, salt="email-verify").loads(token, max_age=max_age)
    except (BadSignature, SignatureExpired, TypeError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("uid"), int) or not isinstance(data.get("em"), str):
        return None
    return data["uid"], data["em"]

