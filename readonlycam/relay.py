"""Toma UNA cámara RTSP y la deja como HLS en memoria (/run), sin recodificar.

Corre como otro usuario que el visor, uno por cámara y SIN RED (PrivateNetwork).
Su única salida es un socket Unix que systemd conecta a una sola IP y puerto,
así que una cámara o un ffmpeg comprometidos no alcanzan el resto de la red.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.parse import quote

from .config import CAM_ID

STALL = 25
PATH = re.compile(r"/[A-Za-z0-9._~/?=&%+-]*")


def build_url(source: dict, port_override: int | None = None) -> str:
    """Valida el origen. Con port_override apunta al puente local."""
    host = ipaddress.IPv4Address(source["host"])
    if not host.is_private or host.is_loopback:
        raise ValueError("la cámara debe tener una IP privada de tu red")
    port = int(source.get("port", 554))
    if not 1 <= port <= 65535 or not PATH.fullmatch(source["path"]):
        raise ValueError("puerto o ruta RTSP inválidos")
    user, password = quote(source.get("user", ""), safe=""), quote(source.get("password", ""), safe="")
    login = f"{user}:{password}@" if user else ""
    target = f"127.0.0.1:{port_override}" if port_override else f"{host}:{port}"
    return f"rtsp://{login}{target}{source['path']}"


def bridge(path: str) -> int:
    """ffmpeg solo sabe hablar TCP: une un puerto interno con el socket Unix."""
    server = socket.create_server(("127.0.0.1", 0))

    def copy(source: socket.socket, target: socket.socket) -> None:
        try:
            while data := source.recv(65536):
                target.sendall(data)
        except OSError:
            pass
        for sock in (source, target):
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def serve(client: socket.socket) -> None:
        with client, socket.socket(socket.AF_UNIX) as camera:
            try:
                camera.connect(path)
            except OSError as exc:
                print(f"Sin puente hacia la cámara: {exc.strerror}", flush=True)
                return
            back = threading.Thread(target=copy, args=(camera, client), daemon=True)
            back.start()
            copy(client, camera)
            back.join()

    def accept() -> None:
        while True:
            client, _ = server.accept()
            threading.Thread(target=serve, args=(client,), daemon=True).start()

    threading.Thread(target=accept, daemon=True).start()
    return server.getsockname()[1]


def playlist(url: str) -> bytes:
    """ffmpeg recibe la URL por una tubería: la clave no aparece en `ps`."""
    return (
        f"ffconcat version 1.0\nfile '{url}'\n"
        "option rtsp_transport tcp\noption timeout 10000000\n"
    ).encode()


def redact(line: str, secrets: list[str]) -> str:
    line = re.sub(r"(rtsp://)[^\s'\"]*@", r"\1***@", line)
    for secret in secrets:
        if secret:
            line = line.replace(secret, "***")
    return line


def command(fd: int, out: Path, codec: str) -> list[str]:
    tag = ["-tag:v", "hvc1"] if codec == "hevc" else []  # iPhone exige hvc1
    return [
        "ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error",
        "-protocol_whitelist", "pipe,rtsp,rtp,tcp", "-f", "concat", "-safe", "0", "-i", f"pipe:{fd}",
        "-map", "0:v:0", "-an", "-sn", "-dn", "-c:v", "copy", *tag,
        "-f", "hls", "-hls_time", "2", "-hls_list_size", "8", "-hls_segment_type", "fmp4",
        "-hls_flags", "delete_segments+independent_segments+temp_file", "-hls_start_number_source", "epoch",
        "-hls_fmp4_init_filename", "init.mp4", "-hls_segment_filename", str(out / "seg_%d.m4s"),
        str(out / "index.m3u8"),
    ]


def clean(out: Path) -> None:
    for item in out.iterdir():
        item.unlink()


def run_once(url: str, secrets: list[str], out: Path, codec: str, stop: threading.Event) -> float:
    clean(out)
    reader, writer = os.pipe()
    child = subprocess.Popen(command(reader, out, codec), pass_fds=[reader], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.PIPE, text=True, errors="replace")
    os.close(reader)
    with os.fdopen(writer, "wb") as pipe:
        pipe.write(playlist(url))

    def log() -> None:
        last, at = "", 0.0
        for line in child.stderr or ():
            line = redact(line.strip(), secrets)[:300]
            if line and (line != last or time.monotonic() - at > 60):
                print(line, flush=True)
                last, at = line, time.monotonic()

    logger = threading.Thread(target=log, daemon=True)
    logger.start()
    began = time.monotonic()
    index = out / "index.m3u8"
    while child.poll() is None and not stop.wait(1):
        try:
            idle = time.time() - index.stat().st_mtime
        except FileNotFoundError:
            idle = time.monotonic() - began
        if idle > STALL:
            print("Sin video nuevo; se reinicia la conexión.", flush=True)
            break
    if child.poll() is None:
        child.terminate()
        try:
            child.wait(5)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()
    logger.join(2)
    clean(out)  # nunca dejar imagen vieja disponible
    return time.monotonic() - began


def main() -> int:
    cam = sys.argv[1] if len(sys.argv) == 2 else ""
    if not CAM_ID.fullmatch(cam) or not shutil.which("ffmpeg"):
        print("Uso: relay CAMARA (requiere ffmpeg)", file=sys.stderr)
        return 78
    try:
        source = json.loads(Path(os.environ["CREDENTIALS_DIRECTORY"], "source.json").read_text())
        build_url(source)
        url = build_url(source, bridge(os.environ.get("READONLYCAM_BRIDGE", f"/run/readonlycam-cam/{cam}.sock")))
    except (KeyError, ValueError, OSError) as exc:
        print(f"Configuración de cámara inválida: {type(exc).__name__}", file=sys.stderr)
        return 78
    os.umask(0o027)
    out = Path(os.environ.get("READONLYCAM_LIVE", "/run/readonlycam-live"), cam)
    out.mkdir(mode=0o750, exist_ok=True)
    secrets = [source.get("password", ""), quote(source.get("password", ""), safe="")]

    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    pause = 2
    while not stop.is_set():
        lasted = run_once(url, secrets, out, source.get("codec", "h264"), stop)
        pause = 2 if lasted > 60 else min(pause * 2, 60)  # espera creciente
        stop.wait(pause)
    return 0


if __name__ == "__main__":
    sys.exit(main())
