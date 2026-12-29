"""Carga y valida la configuración. Ante cualquier duda, el servicio no arranca."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

CAM_ID = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,30}[a-z0-9])?")
HOSTNAME = re.compile(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+")
LOGIN = re.compile(r"[^\s@]+@[^\s@]+")


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Camera:
    id: str
    name: str


@dataclass(frozen=True)
class Config:
    host: str
    allowed_logins: frozenset[str]
    password_hash: str = field(repr=False)
    totp_secret: str = field(repr=False)
    cameras: tuple[Camera, ...]
    recordings: Path
    live: Path
    folder_names: dict[str, str]
    idle_seconds: int = 30 * 60
    max_seconds: int = 8 * 60 * 60


def _need(ok: bool, message: str) -> None:
    if not ok:
        raise ConfigError(message)


def parse(raw: dict) -> Config:
    from .auth import valid_hash, valid_totp_secret

    host = str(raw.get("host", "")).lower()
    _need(bool(HOSTNAME.fullmatch(host)), "host: falta o no es un nombre completo (equipo.red.ts.net)")

    logins = raw.get("allowed_logins")
    _need(isinstance(logins, list) and bool(logins), "allowed_logins: indica al menos una cuenta de Tailscale")
    _need(all(isinstance(x, str) and LOGIN.fullmatch(x) for x in logins), "allowed_logins: cuenta inválida")

    _need(valid_hash(raw.get("password_hash")), "password_hash: ejecuta readonlycam-setup")
    _need(valid_totp_secret(raw.get("totp_secret")), "totp_secret: ejecuta readonlycam-setup")

    cameras = []
    for item in raw.get("cameras", []):
        _need(isinstance(item, dict) and bool(CAM_ID.fullmatch(str(item.get("id", "")))), "cameras: id inválido")
        cameras.append(Camera(item["id"], str(item.get("name") or item["id"])[:80]))
    _need(len({c.id for c in cameras}) == len(cameras), "cameras: id repetido")

    folders = raw.get("folder_names", {})
    _need(isinstance(folders, dict), "folder_names: debe ser un objeto")

    idle = raw.get("idle_minutes", 30)
    longest = raw.get("max_hours", 8)
    _need(type(idle) is int and 1 <= idle <= 240, "idle_minutes: usa de 1 a 240")
    _need(type(longest) is int and 1 <= longest <= 24, "max_hours: usa de 1 a 24")

    return Config(
        host=host,
        allowed_logins=frozenset(x.lower() for x in logins),
        password_hash=raw["password_hash"],
        totp_secret=raw["totp_secret"],
        cameras=tuple(cameras),
        recordings=Path(raw.get("recordings", "/srv/readonlycam/recordings")),
        live=Path(raw.get("live", "/run/readonlycam-live")),
        folder_names={str(k): str(v)[:80] for k, v in folders.items()},
        idle_seconds=idle * 60,
        max_seconds=longest * 3600,
    )


def load() -> Config:
    """Lee la credencial que systemd entrega solo a este servicio."""
    base = os.environ.get("CREDENTIALS_DIRECTORY")
    path = Path(base, "web.json") if base else Path(os.environ.get("READONLYCAM_CONFIG", "web.json"))
    try:
        return parse(json.loads(path.read_text("utf-8")))
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigError(f"No se pudo leer la configuración: {type(exc).__name__}") from None
