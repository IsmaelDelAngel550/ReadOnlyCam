"""Servidor web de solo lectura.

Orden de las comprobaciones, todas del lado del servidor:
  Funnel apagado > Host > método > identidad de Tailscale > sesión > ruta.
Lo que no está permitido explícitamente se rechaza.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import time
from pathlib import Path

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect, Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from .auth import MAX_PASSWORD, Session, Sessions, Throttle, Totp, check_password
from .config import Config
from .library import Library, open_beneath

COOKIE = "__Host-readonlycam"
LIVE_FILE = re.compile(r"index\.m3u8|init\.mp4|seg_\d{1,12}\.m4s")
CLIP_ID = re.compile(r"[0-9a-f]{32}")
DAY = re.compile(r"\d{4}-\d\d-\d\d")
RANGE = re.compile(r"bytes=(\d{0,18})-(\d{0,18})")
CHUNK = 256 * 1024
MAX_BODY = 2048
MAX_STREAMS = 6
STATIC = Path(__file__).parent / "static"

HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
        "media-src 'self' blob:; connect-src 'self'; manifest-src 'self'; "
        "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), display-capture=()",
    "Referrer-Policy": "no-referrer",
    "Strict-Transport-Security": "max-age=31536000",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "X-Robots-Tag": "noindex, nofollow",
}
_RAW_HEADERS = [(k.lower().encode(), v.encode()) for k, v in HEADERS.items()]
_OURS = {k for k, _ in _RAW_HEADERS}

# Únicos archivos públicos (aun así, solo para cuentas autorizadas de Tailscale).
PUBLIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/static/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/static/app.css": ("app.css", "text/css; charset=utf-8"),
    "/static/hls.light.min.js": ("hls.light.min.js", "text/javascript; charset=utf-8"),
    "/static/icon.svg": ("icon.svg", "image/svg+xml"),
    "/static/icon-192.png": ("icon-192.png", "image/png"),
    "/static/icon-512.png": ("icon-512.png", "image/png"),
    "/manifest.webmanifest": ("manifest.webmanifest", "application/manifest+json"),
}


def audit(event: str, **data: object) -> None:
    """Una línea JSON por evento; json.dumps neutraliza saltos de línea inyectados."""
    print(json.dumps({"event": event, **data}), file=sys.stdout, flush=True)


def deny(status: int, message: str, **headers: str) -> JSONResponse:
    return JSONResponse({"error": message}, status, headers=headers)


class Guard:
    """Filtro que envuelve toda la aplicación, incluidas las rutas inexistentes."""

    def __init__(self, app, config: Config, sessions: Sessions):
        self.app, self.config, self.sessions = app, config, sessions
        self._noted: dict[str, float] = {}

    def _note(self, reason: str, who: str) -> None:
        now = time.monotonic()
        if now - self._noted.get(reason, float("-inf")) > 10:  # evita inundar el registro
            self._noted[reason] = now
            audit("rechazado", motivo=reason, cuenta=who[:120])

    def _check(self, scope) -> Response | None:
        headers: dict[bytes, list[bytes]] = {}
        for key, value in scope["headers"]:
            headers.setdefault(key, []).append(value)

        def one(name: bytes) -> str:
            values = headers.get(name, [])
            return values[0].decode("latin-1") if len(values) == 1 else ""

        who = one(b"tailscale-user-login").lower()
        if b"tailscale-funnel-request" in headers:
            self._note("funnel", who)
            return deny(403, "Acceso público deshabilitado")
        if one(b"host").lower() not in (self.config.host, f"{self.config.host}:443"):
            self._note("host", who)
            return deny(421, "Host no permitido")

        method, path = scope["method"], scope["path"]
        writes = path in ("/api/login", "/api/logout")
        if method not in (("POST",) if writes else ("GET", "HEAD")):
            self._note("metodo", who)
            return deny(405, "Solo lectura", Allow="POST" if writes else "GET, HEAD")
        if who not in self.config.allowed_logins:
            self._note("cuenta", who)
            return deny(403, "Cuenta no autorizada")
        if writes and one(b"origin") != f"https://{self.config.host}":
            self._note("origen", who)
            return deny(403, "Origen no permitido")

        scope["state"]["login"] = who
        if path in PUBLIC or path == "/api/login":
            return None
        if one(b"sec-fetch-site") not in ("", "same-origin", "none"):
            return deny(403, "Origen no permitido")
        token = Request(scope).cookies.get(COOKIE, "")
        session = self.sessions.get(token, who) if token else None
        if session is None:
            return deny(401, "Inicia sesión")
        scope["state"]["session"], scope["state"]["token"] = session, token
        return None

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            return await self.app(scope, receive, send)
        if scope["type"] != "http":  # WebSocket u otros: no se usan
            if scope["type"] == "websocket":
                await receive()
                await send({"type": "websocket.close", "code": 1008})
            return
        scope.setdefault("state", {})

        async def secure_send(message):
            if message["type"] == "http.response.start":
                kept = [(k, v) for k, v in message.get("headers", []) if k.lower() not in _OURS]
                message = {**message, "headers": kept + _RAW_HEADERS}
            await send(message)

        refusal = self._check(scope)
        await (refusal or self.app)(scope, receive, secure_send)


class FileStream(StreamingResponse):
    """Transmite un descriptor ya abierto y siempre lo cierra."""

    def __init__(self, fd: int, start: int, length: int, session: Session, **kwargs):
        self._fd, self._session = fd, session
        super().__init__(self._read(start, length), **kwargs)

    async def _read(self, at: int, left: int):
        while left > 0:
            data = await run_in_threadpool(os.pread, self._fd, min(CHUNK, left), at)
            if not data:
                return
            at, left = at + len(data), left - len(data)
            yield data

    async def __call__(self, scope, receive, send):
        self._session.streams += 1
        try:
            if scope["method"] == "HEAD":
                await Response(status_code=self.status_code, headers=dict(self.headers))(scope, receive, send)
            else:
                await super().__call__(scope, receive, send)
        except (ClientDisconnect, OSError):
            pass
        finally:
            self._session.streams -= 1
            os.close(self._fd)


def parse_range(header: str | None, size: int) -> tuple[int, int] | None:
    """Devuelve (inicio, largo), o None si el rango no es válido."""
    if header is None:
        return 0, size
    found = RANGE.fullmatch(header.strip())
    if not found or found.groups() == ("", ""):
        return None
    first, last = found.groups()
    if not first:
        length = min(int(last), size)
        return (size - length, length) if length else None
    start = int(first)
    end = min(int(last), size - 1) if last else size - 1
    return (start, end - start + 1) if start <= end else None


def create_app(config: Config):
    sessions = Sessions(config.idle_seconds, config.max_seconds)
    throttle = Throttle()
    code_check = Totp(config.totp_secret)
    library = Library(config.recordings)
    cameras = {c.id: c for c in config.cameras}
    login_lock = asyncio.Lock()
    last: dict[str, int] = {}
    files = {url: ((STATIC / name).read_bytes(), mime) for url, (name, mime) in PUBLIC.items()}

    async def public(request: Request) -> Response:
        body, mime = files[request.url.path]
        return Response(body, media_type=mime)

    async def login(request: Request) -> Response:
        who = request.state.login
        body = b""
        async for chunk in request.stream():
            body += chunk
            if len(body) > MAX_BODY:
                return deny(413, "Solicitud demasiado grande")
        try:
            data = json.loads(body)
            password, code = data["password"], data["code"]
            if not (isinstance(password, str) and isinstance(code, str)):
                raise TypeError
            password.encode()
        except (ValueError, KeyError, TypeError, RecursionError):
            return deny(400, "Solicitud inválida")

        async with login_lock:  # en serie: los intentos paralelos no esquivan el freno
            wait = throttle.wait(who)
            if wait:
                return deny(429, f"Demasiados intentos. Espera {wait} s.", **{"Retry-After": str(wait)})
            right = await run_in_threadpool(check_password, password[:MAX_PASSWORD + 1], config.password_hash)
            step = code_check.match(code) if re.fullmatch(r"[0-9]{6}", code) else None
            if not right or step is None:
                throttle.fail(who)
                audit("login_fallido", cuenta=who)
                return deny(401, "Contraseña o código incorrectos")
            code_check.consume(step)
            failures = throttle.clear(who)

        token = sessions.create(who)
        audit("login", cuenta=who, fallos_previos=failures)
        response = JSONResponse({"previous": last.get(who), "failures": failures})
        last[who] = int(time.time())
        response.set_cookie(COOKIE, token, max_age=config.max_seconds, path="/",
                            secure=True, httponly=True, samesite="strict")
        return response

    async def logout(request: Request) -> Response:
        sessions.drop(request.state.token)
        audit("logout", cuenta=request.state.login)
        response = JSONResponse({"ok": True})
        response.delete_cookie(COOKIE, path="/", secure=True, httponly=True, samesite="strict")
        return response

    async def state(request: Request) -> Response:
        folders = await run_in_threadpool(library.folders, config.folder_names)
        return JSONResponse({
            "cameras": [{"id": c.id, "name": c.name} for c in config.cameras],
            "folders": folders, "unreadable": library.unreadable,
            "today": time.strftime("%Y-%m-%d"),
        })

    async def recordings(request: Request) -> Response:
        folder = request.query_params.get("folder", "")
        day = request.query_params.get("day", "")
        if not CLIP_ID.fullmatch(folder) or (day and not DAY.fullmatch(day)):
            return deny(400, "Solicitud inválida")
        days = await run_in_threadpool(library.days, folder)
        day = day or (days[0] if days else "")
        clips = await run_in_threadpool(library.clips, folder, day)
        return JSONResponse({"day": day, "days": days, "clips": clips})

    async def clip(request: Request) -> Response:
        clip_id = request.path_params["clip_id"]
        session = request.state.session
        if not CLIP_ID.fullmatch(clip_id):
            return deny(404, "No encontrado")
        if session.streams >= MAX_STREAMS:
            return deny(429, "Demasiados videos abiertos")
        opened = await run_in_threadpool(library.open, clip_id)
        if opened is None:
            return deny(404, "No encontrado")
        fd, info, item = opened
        header = request.headers.get("range")
        span = parse_range(header, info.st_size)
        if span is None:
            os.close(fd)
            return deny(416, "Rango inválido", **{"Content-Range": f"bytes */{info.st_size}"})
        start, length = span
        headers = {"Accept-Ranges": "bytes", "Content-Length": str(length), "Content-Disposition": "inline"}
        if header:
            headers["Content-Range"] = f"bytes {start}-{start + length - 1}/{info.st_size}"
        if start == 0 and request.method == "GET":
            audit("ver_grabacion", cuenta=request.state.login, archivo="/".join(item.parts))
        return FileStream(fd, start, length, session, status_code=206 if header else 200,
                          headers=headers, media_type=item.mime)

    seen_live: dict[tuple[str, str], float] = {}

    async def live(request: Request) -> Response:
        cam, name = request.path_params["cam"], request.path_params["name"]
        if cam not in cameras or not LIVE_FILE.fullmatch(name):
            return deny(404, "No encontrado")

        def read() -> bytes | None:
            try:
                fd = open_beneath(config.live, (cam, name))
            except OSError:
                return None
            with os.fdopen(fd, "rb") as file:
                info = os.fstat(file.fileno())
                if name == "index.m3u8" and time.time() - info.st_mtime > 20:
                    return None  # cámara caída: no mostrar una imagen vieja como si fuera en vivo
                return file.read() if info.st_size <= 32 * 1024 * 1024 else None

        body = await run_in_threadpool(read)
        if body is None:
            return deny(404, "Sin señal")
        if name == "index.m3u8":
            key, now = (request.state.login, cam), time.monotonic()
            if now - seen_live.get(key, float("-inf")) > 60:
                audit("ver_en_vivo", cuenta=key[0], camara=cam)
            seen_live[key] = now
        mime = "application/vnd.apple.mpegurl" if name.endswith("m3u8") else "video/mp4"
        return Response(body, media_type=mime)

    routes = [Route(url, public) for url in PUBLIC]
    routes += [
        Route("/api/login", login, methods=["POST"]),
        Route("/api/logout", logout, methods=["POST"]),
        Route("/api/state", state),
        Route("/api/recordings", recordings),
        Route("/media/clip/{clip_id}", clip),
        Route("/media/live/{cam}/{name}", live),
    ]

    async def failed(request: Request, exc: Exception) -> Response:
        return deny(500, "Error interno")

    app = Starlette(debug=False, routes=routes, exception_handlers={
        404: lambda r, e: deny(404, "No encontrado"), 500: failed,
    })
    app.router.redirect_slashes = False
    return Guard(app, config, sessions)
