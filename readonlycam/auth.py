"""Contraseña (scrypt), código TOTP, sesiones en memoria y freno a intentos.

Solo biblioteca estándar: menos dependencias, menos superficie de ataque.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import secrets
import struct
import time
from collections import OrderedDict, deque
from collections.abc import Callable
from dataclasses import dataclass

_N, _R, _P = 2**15, 8, 1
_MAXMEM = 64 * 1024 * 1024
MIN_PASSWORD = 12
MAX_PASSWORD = 256


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    key = hashlib.scrypt(password.encode(), salt=salt, n=_N, r=_R, p=_P, maxmem=_MAXMEM, dklen=32)
    return f"scrypt${salt.hex()}${key.hex()}"


def _split(stored: str) -> tuple[bytes, bytes]:
    kind, salt, key = stored.split("$")
    if kind != "scrypt":
        raise ValueError
    return bytes.fromhex(salt), bytes.fromhex(key)


def valid_hash(stored: object) -> bool:
    try:
        salt, key = _split(stored)  # type: ignore[arg-type]
        return len(salt) == 16 and len(key) == 32
    except (ValueError, AttributeError):
        return False


def check_password(password: str, stored: str) -> bool:
    salt, key = _split(stored)
    guess = hashlib.scrypt(password.encode(), salt=salt, n=_N, r=_R, p=_P, maxmem=_MAXMEM, dklen=32)
    return hmac.compare_digest(guess, key)


def new_totp_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode()


def valid_totp_secret(secret: object) -> bool:
    try:
        return len(base64.b32decode(secret)) >= 20  # type: ignore[arg-type]
    except (TypeError, ValueError, binascii.Error):
        return False


def totp(secret: str, step: int) -> str:
    """RFC 6238: SHA-1, 6 dígitos, 30 segundos (lo que usan las apps comunes)."""
    mac = hmac.new(base64.b32decode(secret), struct.pack(">Q", step), hashlib.sha1).digest()
    at = mac[-1] & 0x0F
    number = struct.unpack(">I", mac[at : at + 4])[0] & 0x7FFFFFFF
    return f"{number % 1_000_000:06d}"


class Totp:
    """Acepta un paso de desfase y nunca el mismo código dos veces."""

    def __init__(self, secret: str, now: Callable[[], float] = time.time):
        self._secret, self._now, self._last = secret, now, -1

    def match(self, code: str) -> int | None:
        current = int(self._now()) // 30
        found = None
        for step in (current - 1, current, current + 1):
            same = hmac.compare_digest(totp(self._secret, step).encode(), code.encode())
            if same and step > self._last:
                found = step
        return found

    def consume(self, step: int) -> None:
        self._last = max(self._last, step)


class Throttle:
    """Bloqueo creciente por identidad, más un tope global."""

    FREE, BASE, CEILING = 5, 30, 15 * 60
    GLOBAL_LIMIT, GLOBAL_WINDOW = 30, 15 * 60

    def __init__(self, now: Callable[[], float] = time.monotonic):
        self._now = now
        self._fails: dict[str, tuple[int, float]] = {}
        self._recent: deque[float] = deque()

    def wait(self, who: str) -> int:
        now = self._now()
        while self._recent and self._recent[0] <= now - self.GLOBAL_WINDOW:
            self._recent.popleft()
        until = self._fails.get(who, (0, 0.0))[1]
        if len(self._recent) >= self.GLOBAL_LIMIT:
            until = max(until, self._recent[0] + self.GLOBAL_WINDOW)
        return max(0, int(until - now + 0.999))

    def fail(self, who: str) -> None:
        now = self._now()
        count = self._fails.get(who, (0, 0.0))[0] + 1
        lock = min(self.CEILING, self.BASE * 2 ** min(count - self.FREE, 10)) if count >= self.FREE else 0
        self._fails[who] = (count, now + lock)
        self._recent.append(now)

    def clear(self, who: str) -> int:
        return self._fails.pop(who, (0, 0.0))[0]


@dataclass
class Session:
    login: str
    created: float
    seen: float
    streams: int = 0


class Sessions:
    """El navegador guarda el token; el servidor solo su huella, en memoria."""

    LIMIT = 8

    def __init__(self, idle: int, longest: int, now: Callable[[], float] = time.monotonic):
        self._idle, self._longest, self._now = idle, longest, now
        self._items: OrderedDict[bytes, Session] = OrderedDict()

    @staticmethod
    def _key(token: str) -> bytes:
        return hashlib.sha256(token.encode()).digest()

    def create(self, login: str) -> str:
        now = self._now()
        for key in [k for k, s in self._items.items() if self._expired(s, now)]:
            del self._items[key]
        while len(self._items) >= self.LIMIT:
            self._items.popitem(last=False)
        token = secrets.token_urlsafe(32)
        self._items[self._key(token)] = Session(login, now, now)
        return token

    def _expired(self, s: Session, now: float) -> bool:
        return now - s.seen > self._idle or now - s.created > self._longest

    def get(self, token: str, login: str) -> Session | None:
        key = self._key(token)
        session = self._items.get(key)
        if session is None:
            return None
        now = self._now()
        if self._expired(session, now):
            del self._items[key]
            return None
        # Una cookie robada no sirve desde otra cuenta de Tailscale.
        if not hmac.compare_digest(session.login.encode(), login.encode()):
            return None
        session.seen = now
        return session

    def drop(self, token: str) -> None:
        self._items.pop(self._key(token), None)
