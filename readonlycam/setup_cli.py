"""Asistente de configuración (root). Las claves se escriben sin mostrarse."""

from __future__ import annotations

import getpass
import ipaddress
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from . import auth, relay
from .config import CAM_ID, HOSTNAME, LOGIN, parse
from .library import TYPES

ETC = Path("/etc/readonlycam")
UNITS = Path("/etc/systemd/system")
SAFE_DIR = re.compile(r"/[\w./+@-]+")


def ask(text: str, default: str = "", valid=lambda v: bool(v)) -> str:
    while True:
        value = input(f"{text}{f' [{default}]' if default else ''}: ").strip() or default
        try:
            if valid(value):
                return value
        except ValueError:
            pass
        print("  Valor no válido, intenta de nuevo.")


def yes(text: str, default: bool = True) -> bool:
    reply = input(f"{text} [{'S/n' if default else 's/N'}]: ").strip().lower()
    return default if not reply else reply[0] in "sy"


def write_private(path: Path, text: str, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.new")
    temp.unlink(missing_ok=True)
    with os.fdopen(os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode), "w") as file:
        file.write(text)
    os.chmod(temp, mode)
    os.replace(temp, path)


def tailscale() -> tuple[str, str]:
    """Nombre de este equipo y cuenta con la que se inició sesión, si se conocen."""
    try:
        out = subprocess.run(["tailscale", "status", "--json"], capture_output=True, timeout=10, check=True).stdout
        data = json.loads(out)
        me = data["Self"]
        login = data.get("User", {}).get(str(me.get("UserID")), {}).get("LoginName", "")
        return me["DNSName"].rstrip(".").lower(), login if LOGIN.fullmatch(login) else ""
    except (OSError, subprocess.SubprocessError, ValueError, KeyError):
        return "", ""


def new_access(raw: dict) -> None:
    print("\n— Acceso al visor (distinto de tus claves de cámaras y de Tailscale)")
    while True:
        password = getpass.getpass(f"Contraseña nueva (mínimo {auth.MIN_PASSWORD} caracteres): ")
        if not auth.MIN_PASSWORD <= len(password) <= auth.MAX_PASSWORD:
            print("  Longitud no válida.")
        elif password != getpass.getpass("Repítela: "):
            print("  No coinciden.")
        else:
            break
    raw["password_hash"] = auth.hash_password(password)
    secret = auth.new_totp_secret()
    uri = f"otpauth://totp/ReadOnlyCam?secret={secret}&issuer=ReadOnlyCam"
    print("\nEscanea este código con tu app de autenticación:")
    if shutil.which("qrencode"):
        subprocess.run(["qrencode", "-t", "ANSIUTF8"], input=uri.encode(), check=False)
    print(f"Si no puedes escanearlo, escribe esta clave: {secret}")
    check = auth.Totp(secret)
    ask("Código de 6 dígitos que muestra la app", valid=lambda v: v.isascii() and check.match(v) is not None)
    raw["totp_secret"] = secret


def probe(source: dict) -> str:
    """Prueba la cámara. Devuelve el códec, o '' si no responde."""
    reader, writer = os.pipe()
    os.write(writer, relay.playlist(relay.build_url(source)))
    os.close(writer)
    try:
        run = subprocess.run(
            ["ffprobe", "-v", "error", "-protocol_whitelist", "pipe,rtsp,rtp,tcp", "-f", "concat", "-safe", "0",
             "-select_streams", "v:0", "-show_entries", "stream=codec_name,width,height", "-of", "json", f"pipe:{reader}"],
            pass_fds=[reader], capture_output=True, text=True, timeout=30, check=False,
            user="readonlycam-relay", group="readonlycam-relay", extra_groups=[],
        )
        stream = json.loads(run.stdout or "{}").get("streams", [{}])[0]
        print(f"  Responde: {stream['codec_name']} {stream.get('width')}x{stream.get('height')}")
        return stream["codec_name"]
    except (subprocess.TimeoutExpired, ValueError, KeyError, IndexError):
        return ""
    finally:
        os.close(reader)


def private_ip(value: str) -> bool:
    ip = ipaddress.IPv4Address(value)
    return ip.is_private and not ip.is_loopback


def new_cameras(raw: dict) -> None:
    print("\n— Cámaras")
    cameras, sources = [], {}
    while True:
        name = ask("Nombre visible de la cámara")
        cam = ask("Identificador (minúsculas, números y guiones)", f"cam{len(cameras) + 1}",
                  lambda v: bool(CAM_ID.fullmatch(v)) and v not in sources)
        source = {"host": str(ipaddress.IPv4Address(ask("IP de la cámara", valid=private_ip))),
                  "port": int(ask("Puerto RTSP", "554", lambda v: 1 <= int(v) <= 65535)),
                  "path": ask("Ruta RTSP", "/live/ch00_1", lambda v: bool(relay.PATH.fullmatch(v))),
                  "user": ask("Usuario de la cámara", "admin"),
                  "password": getpass.getpass("Contraseña de la cámara: ")}
        print("  Probando…")
        codec = probe(source)
        if not codec and not yes("  No hubo video. ¿Guardarla de todos modos?", False):
            continue
        if codec and codec not in ("h264", "hevc"):
            print("  Aviso: el visor necesita H.264 (mejor compatibilidad) o H.265.")
        source["codec"] = codec or "h264"
        cameras.append({"id": cam, "name": name})
        sources[cam] = source
        if not yes("¿Agregar otra cámara?", False):
            break
    old = {p.stem for p in (ETC / "cameras").glob("*.json")}
    for cam in old - sources.keys():
        subprocess.run(["systemctl", "disable", "--now", f"readonlycam-relay@{cam}", f"readonlycam-cam@{cam}.socket"], check=False)
        subprocess.run(["systemctl", "stop", f"readonlycam-cam@{cam}.service"], check=False)
        (ETC / "cameras" / f"{cam}.json").unlink()
        shutil.rmtree(UNITS / f"readonlycam-cam@{cam}.service.d", ignore_errors=True)
    for cam, source in sources.items():
        write_private(ETC / "cameras" / f"{cam}.json", json.dumps(source))
        write_private(UNITS / f"readonlycam-cam@{cam}.service.d" / "camara.conf",
                      f"[Service]\nEnvironment=CAMARA={source['host']}:{source['port']}\nIPAddressAllow={source['host']}\n", 0o644)
    raw["cameras"] = cameras


def new_recordings(raw: dict) -> None:
    print("\n— Grabaciones")
    folder = Path(ask("Carpeta de grabaciones",
                      valid=lambda v: bool(SAFE_DIR.fullmatch(v)) and ".." not in v and Path(v).is_dir()
                      and len(Path(v).resolve().parts) > 3)).resolve()
    if not SAFE_DIR.fullmatch(str(folder)):
        sys.exit("La carpeta real contiene caracteres no admitidos.")
    names, kinds = {}, {}
    for base, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        found = [Path(f).suffix.lower() for f in files if Path(f).suffix.lower() in TYPES]
        for kind in found:
            kinds[kind] = kinds.get(kind, 0) + 1
        if found:
            rel = str(Path(base).relative_to(folder))
            names["" if rel == "." else rel] = len(found)
    print("  Formatos: " + (", ".join(f"{k} ({n})" for k, n in sorted(kinds.items())) or "todavía no hay videos"))
    if kinds.get(".mkv"):
        print("  Aviso: muchos celulares no reproducen MKV. Lee «Formatos» en el README.")
    raw["folder_names"] = {
        rel: ask(f"  Nombre visible para «{rel or folder.name}» ({count} videos)", Path(rel).name or folder.name)
        for rel, count in sorted(names.items())
    }
    if yes("¿Dar al visor permiso de SOLO LECTURA sobre esa carpeta?"):
        for args in (["-R", "-m", "u:readonlycam-web:rX"], ["-R", "-d", "-m", "u:readonlycam-web:rX"]):
            subprocess.run(["setfacl", *args, "--", str(folder)], check=True)
    write_private(UNITS / "readonlycam-web.service.d" / "grabaciones.conf",
                  f"[Service]\nBindReadOnlyPaths={folder}:/srv/readonlycam/recordings\n", 0o644)


def main() -> int:
    if os.geteuid() != 0:
        print("Ejecuta: sudo readonlycam-setup", file=sys.stderr)
        return 1
    path = ETC / "web.json"
    raw = json.loads(path.read_text()) if path.exists() else {}
    first = not raw
    if first or yes("¿Cambiar nombre del equipo y cuentas autorizadas?", False):
        host, login = tailscale()
        print("— Red privada")
        raw["host"] = ask("Nombre completo en Tailscale (equipo.red.ts.net)", raw.get("host") or host,
                          lambda v: bool(HOSTNAME.fullmatch(v.lower()))).lower()
        accounts = ask("Cuentas de Tailscale autorizadas (separadas por coma)",
                       ",".join(raw.get("allowed_logins", [])) or login,
                       lambda v: all(LOGIN.fullmatch(x.strip()) for x in v.split(",")))
        raw["allowed_logins"] = [x.strip().lower() for x in accounts.split(",")]
    if first or yes("¿Cambiar contraseña y código de acceso?", False):
        new_access(raw)
    if first or yes("¿Volver a configurar las cámaras?", False):
        new_cameras(raw)
    if first or yes("¿Volver a configurar la carpeta de grabaciones?", False):
        new_recordings(raw)
    parse(raw)  # valida antes de guardar
    write_private(path, json.dumps(raw, ensure_ascii=False, indent=2))
    subprocess.run(["systemctl", "daemon-reload"], check=True)
    subprocess.run(["systemctl", "enable", "readonlycam-web.socket"], check=True)
    subprocess.run(["systemctl", "stop", "readonlycam-web.service"], check=False)
    subprocess.run(["systemctl", "restart", "readonlycam-web.socket"], check=True)
    for cam in raw["cameras"]:
        bridge, video = f"readonlycam-cam@{cam['id']}", f"readonlycam-relay@{cam['id']}.service"
        subprocess.run(["systemctl", "enable", f"{bridge}.socket", video], check=True)
        subprocess.run(["systemctl", "stop", video, f"{bridge}.socket", f"{bridge}.service"], check=False)
        subprocess.run(["systemctl", "start", f"{bridge}.socket", video], check=True)
    print("\nConfiguración guardada. Revisa todo con: sudo readonlycam-check")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (KeyboardInterrupt, EOFError):
        print("\nCancelado.")
        sys.exit(130)
