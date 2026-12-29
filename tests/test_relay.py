import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time

import pytest
from fake_camera import FakeCamera

from readonlycam import relay

PASSWORD = "Ab_1*'c@d:9/#"  # solo para pruebas


def base(**change):
    return {"host": "192.168.50.10", "port": 554, "path": "/live/ch00_1", "user": "admin", "password": PASSWORD, **change}


def test_clave_con_simbolos_se_codifica():
    url = relay.build_url(base())
    assert url == "rtsp://admin:Ab_1%2A%27c%40d%3A9%2F%23@192.168.50.10:554/live/ch00_1"


@pytest.mark.parametrize("change", [
    {"host": "8.8.8.8"}, {"host": "127.0.0.1"}, {"host": "cam.local"}, {"port": 0},
    {"path": "/x' \nfile '/etc/passwd"}, {"path": "sin-barra"},
])
def test_origen_peligroso(change):
    with pytest.raises(ValueError):
        relay.build_url(base(**change))


def test_errores_sin_clave():
    url = relay.build_url(base())
    line = relay.redact(f"Impossible to open '{url}' {PASSWORD}", [PASSWORD])
    assert "Ab_1" not in line and "***@192.168.50.10" in line


def pipe_to(path, port):
    """Sustituto de systemd-socket-proxyd para la prueba."""
    server = socket.socket(socket.AF_UNIX)
    server.bind(path)
    server.listen()

    def copy(a, b):
        try:
            while data := a.recv(65536):
                b.sendall(data)
        except OSError:
            pass

    def accept():
        while True:
            client, _ = server.accept()
            camera = socket.create_connection(("127.0.0.1", port))
            threading.Thread(target=copy, args=(client, camera), daemon=True).start()
            threading.Thread(target=copy, args=(camera, client), daemon=True).start()

    threading.Thread(target=accept, daemon=True).start()


def test_camara_simulada_de_extremo_a_extremo(tmp_path):
    camera = FakeCamera("127.0.0.1", "admin", PASSWORD)
    pipe_to(str(tmp_path / "cam.sock"), camera.port)
    (tmp_path / "source.json").write_text(json.dumps(base()))
    live = tmp_path / "live"
    live.mkdir()
    env = {**os.environ, "CREDENTIALS_DIRECTORY": str(tmp_path), "READONLYCAM_LIVE": str(live),
           "READONLYCAM_BRIDGE": str(tmp_path / "cam.sock")}
    process = subprocess.Popen([sys.executable, "-m", "readonlycam.relay", "cam1"], env=env, stdout=subprocess.PIPE, text=True)
    index = live / "cam1" / "index.m3u8"
    try:
        limit = time.time() + 30
        while time.time() < limit and not (index.exists() and index.read_text().count(".m4s") >= 2):
            time.sleep(0.3)
        assert index.exists(), "la cámara simulada no produjo video"
        assert 'URI="init.mp4"' in index.read_text()
        shown = subprocess.run(["ps", "-ww", "-eo", "args"], capture_output=True, text=True, check=True).stdout
        assert "-i pipe:" in shown and "rtsp://" not in shown, "la clave aparece en la lista de procesos"
        info = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_name", "-of", "csv=p=0", str(index)],
                              capture_output=True, text=True, check=True).stdout
        assert "h264" in info
    finally:
        process.send_signal(signal.SIGTERM)
        out, _ = process.communicate(timeout=15)
        camera.close()
    assert "Ab_1" not in out
    assert not list((live / "cam1").iterdir()), "no debe quedar video viejo"
