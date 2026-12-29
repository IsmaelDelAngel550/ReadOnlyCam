import os
import time

import pytest
from starlette.testclient import TestClient

from readonlycam import auth
from readonlycam.app import create_app
from readonlycam.config import parse

HOST = "nvr.example.ts.net"
ME = "yo@example.com"
PASSWORD = "una-clave-larga-de-prueba"
SECRET = auth.new_totp_secret()
HASH = auth.hash_password(PASSWORD)
GOOD = {"host": HOST, "tailscale-user-login": ME}


@pytest.fixture
def world(tmp_path):
    rec, live = tmp_path / "rec", tmp_path / "live"
    (rec / "video" / "PUERTA").mkdir(parents=True)
    (live / "cam1").mkdir(parents=True)
    clip = rec / "video" / "PUERTA" / "1_2026-05-04_10-00-00_001.mp4"
    clip.write_bytes(bytes(range(256)) * 40)
    stamp = time.mktime((2026, 5, 4, 11, 0, 0, 0, 0, -1))
    os.utime(clip, (stamp, stamp))
    (live / "cam1" / "index.m3u8").write_text("#EXTM3U\n")
    (tmp_path / "secreto.txt").write_text("SECRETO")
    return tmp_path


@pytest.fixture
def config(world):
    return parse({
        "host": HOST, "allowed_logins": [ME], "password_hash": HASH, "totp_secret": SECRET,
        "cameras": [{"id": "cam1", "name": "Puerta"}],
        "recordings": str(world / "rec"), "live": str(world / "live"),
    })


@pytest.fixture
def client(config):
    return TestClient(create_app(config), base_url=f"https://{HOST}", headers=GOOD, raise_server_exceptions=False)


def code(offset=0):
    return auth.totp(SECRET, int(time.time()) // 30 + offset)


def sign_in(client, password=PASSWORD, number=None, **headers):
    return client.post("/api/login", json={"password": password, "code": number or code()},
                       headers={"origin": f"https://{HOST}", **headers})


@pytest.fixture
def inside(client):
    assert sign_in(client).status_code == 200
    return client
