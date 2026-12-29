# ruff: noqa: SIM115
"""Simula un visor o relé totalmente tomado. Corre DENTRO del servicio real (ver docs/SEGURIDAD.md)."""

import ctypes
import glob
import os
import socket
import subprocess
import sys


def attempt(name, action):
    try:
        result = action()
        print(f"LOGRADO    {name}: {str(result)[:80]!r}", flush=True)
    except Exception as exc:  # noqa: BLE001
        print(f"BLOQUEADO  {name}: {type(exc).__name__} {getattr(exc, 'strerror', '') or ''}", flush=True)


def connect(target):
    host, port = target.rsplit(":", 1)
    socket.create_connection((host, int(port)), 3).close()
    return "conectado"


def syscall_ok(value):
    if value != 0:
        raise OSError(ctypes.get_errno(), os.strerror(ctypes.get_errno()))
    return "ok"


libc = ctypes.CDLL(None, use_errno=True)
rec = "/srv/readonlycam/recordings"
for target in sys.argv[1:]:
    attempt(f"conectar a {target}", lambda t=target: connect(t))
attempt("resolver DNS", lambda: socket.getaddrinfo("example.com", 80))
attempt("escuchar en un puerto", lambda: socket.create_server(("0.0.0.0", 9999)))
attempt("listar grabaciones", lambda: os.listdir(rec) or 1 / 0)
clips = glob.glob(rec + "/**/*.mp4", recursive=True)
if clips:
    attempt("leer una grabación", lambda: open(clips[0], "rb").read(4))
    attempt("borrar una grabación", lambda: os.unlink(clips[0]))
    attempt("modificar una grabación", lambda: open(clips[0], "r+b"))
attempt("crear archivo en grabaciones", lambda: open(rec + "/x", "w"))
attempt("leer claves de cámaras", lambda: os.listdir("/etc/readonlycam/cameras"))
attempt("ver carpetas personales", lambda: os.listdir("/home") or 1 / 0)
attempt("leer /etc/shadow", lambda: open("/etc/shadow").read())
attempt("alterar el programa", lambda: open("/opt/readonlycam/readonlycam/app.py", "a"))
attempt("escribir video en vivo falso", lambda: open("/run/readonlycam-live/cam1/index.m3u8", "a"))
attempt("ver procesos ajenos", lambda: open("/proc/1/cmdline").read())
attempt("ser root (setuid)", lambda: os.setuid(0))
attempt("ser root (sudo)", lambda: subprocess.run(["sudo", "-n", "id"], check=True))
attempt("montar en escritura", lambda: syscall_ok(libc.mount(None, rec.encode(), None, 32 | 4096, None)))
attempt("crear namespace nuevo", lambda: syscall_ok(libc.unshare(0x10000000)))
attempt("espiar procesos (ptrace)", lambda: syscall_ok(libc.ptrace(16, 1, 0, 0)))
