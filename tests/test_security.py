"""Cada prueba es un ataque que debe fracasar."""

import json
import os

import pytest
from conftest import GOOD, HOST, ME, PASSWORD, SECRET, code, sign_in
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from readonlycam import auth
from readonlycam.app import COOKIE, PUBLIC, create_app, parse_range
from readonlycam.config import ConfigError, parse

PRIVATE = ["/api/state", "/api/recordings?folder=" + "0" * 32, "/media/clip/" + "0" * 32, "/media/live/cam1/index.m3u8"]


def first_clip(c):
    folder = c.get("/api/state").json()["folders"][0]["id"]
    return c.get(f"/api/recordings?folder={folder}").json()["clips"][0]


# --- Quién puede llegar ---
@pytest.mark.parametrize("url", PRIVATE)
def test_sin_sesion_no_hay_nada(client, url):
    assert client.get(url).status_code == 401


@pytest.mark.parametrize("url", ["/", "/api/state", "/nada"])
def test_otra_cuenta_de_tailscale(client, url):
    assert client.get(url, headers={"tailscale-user-login": "otro@example.com"}).status_code == 403


def test_sin_identidad(config):
    c = TestClient(create_app(config), base_url=f"https://{HOST}")
    assert c.get("/").status_code == 403


def test_identidad_duplicada(config):
    c = TestClient(create_app(config), base_url=f"https://{HOST}")
    headers = [("tailscale-user-login", ME), ("tailscale-user-login", "otro@example.com")]
    assert c.get("/", headers=headers).status_code == 403


def test_funnel_rechazado_aun_con_identidad(inside):
    assert inside.get("/api/state", headers={"tailscale-funnel-request": "?1"}).status_code == 403


@pytest.mark.parametrize("host", ["evil.example", "127.0.0.1:8787", f"{HOST}.evil.example", f"{HOST}:8090", ""])
def test_dns_rebinding(inside, host):
    assert inside.get("/api/state", headers={"host": host}).status_code == 421


# --- Solo lectura ---
@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE", "PATCH", "OPTIONS", "TRACE", "MOVE", "PROPFIND"])
def test_ningun_metodo_de_escritura(inside, world, method):
    clip = first_clip(inside)
    for url in [f"/media/clip/{clip['id']}", "/api/state", "/", "/media/live/cam1/index.m3u8"]:
        assert inside.request(method, url).status_code == 405
    assert len(list((world / "rec").rglob("*.mp4"))) == 1


def test_websocket_cerrado(inside):
    with pytest.raises(WebSocketDisconnect), inside.websocket_connect("/api/state"):
        pass


# --- Acceso ---
def test_login_correcto_y_cookie(client):
    cookie = sign_in(client).headers["set-cookie"].lower()
    assert cookie.startswith(COOKIE.lower())
    for flag in ("httponly", "secure", "samesite=strict", "path=/"):
        assert flag in cookie
    assert "domain" not in cookie


@pytest.mark.parametrize("password,number", [("incorrecta-pero-larga", None), (PASSWORD, "000000"), (PASSWORD, "١٢٣٤٥٦"), ("", "abc")])
def test_login_incorrecto_no_dice_que_fallo(client, password, number):
    r = client.post("/api/login", json={"password": password, "code": number or code()}, headers={"origin": f"https://{HOST}"})
    assert r.status_code == 401 and r.json()["error"] == "Contraseña o código incorrectos"


def test_codigo_no_se_reutiliza(client):
    number = code()
    assert sign_in(client, number=number).status_code == 200
    assert sign_in(client, number=number).status_code == 401


def test_fuerza_bruta_se_frena(client):
    results = [sign_in(client, "clave-equivocada-1").status_code for _ in range(8)]
    assert results[:5] == [401] * 5 and set(results[5:]) == {429}
    assert sign_in(client).status_code == 429  # ni con la clave correcta


@pytest.mark.parametrize("origin", ["https://evil.example", "null", f"http://{HOST}", ""])
def test_csrf(client, origin):
    assert sign_in(client, origin=origin).status_code == 403


def test_peticion_desde_otro_sitio(inside):
    assert inside.get("/api/state", headers={"sec-fetch-site": "cross-site"}).status_code == 403


@pytest.mark.parametrize("body", [b"", b"[]", b"null", b"{}", b'{"password":1,"code":2}', b"\xff\xfe", b'{"password":"\\ud800","code":"123456"}', b"[" * 2000])
def test_login_malformado(client, body):
    assert client.post("/api/login", content=body, headers={"origin": f"https://{HOST}"}).status_code == 400


def test_login_enorme(client):
    assert client.post("/api/login", content=b"x" * 5000, headers={"origin": f"https://{HOST}"}).status_code == 413


def test_cookie_robada_no_sirve_en_otra_cuenta(world):
    cfg = parse({"host": HOST, "allowed_logins": [ME, "otro@example.com"], "password_hash": auth.hash_password(PASSWORD),
                 "totp_secret": SECRET, "recordings": str(world / "rec"), "live": str(world / "live")})
    c = TestClient(create_app(cfg), base_url=f"https://{HOST}", headers=GOOD)
    sign_in(c)
    assert c.get("/api/state").status_code == 200
    assert c.get("/api/state", headers={"tailscale-user-login": "otro@example.com"}).status_code == 401


def test_logout_invalida_en_el_servidor(inside):
    token = inside.cookies.get(COOKIE)
    assert inside.post("/api/logout", headers={"origin": f"https://{HOST}"}).status_code == 200
    assert inside.get("/api/state", headers={"cookie": f"{COOKIE}={token}"}).status_code == 401


def test_sesion_caduca():
    now = [0.0]
    s = auth.Sessions(60, 300, lambda: now[0])
    token = s.create(ME)
    now[0] = 59
    assert s.get(token, ME)
    now[0] = 120
    assert s.get(token, ME) is None
    token = s.create(ME)
    for _ in range(6):
        now[0] += 50
        s.get(token, ME)
    now[0] += 50
    assert s.get(token, ME) is None  # tope absoluto aunque haya actividad


# --- Archivos ---
@pytest.mark.parametrize("path", [
    "/media/clip/../../secreto.txt", "/media/clip/..%2f..%2fsecreto.txt", "/media/clip/%2e%2e%2f%2e%2e%2fsecreto.txt",
    "/media/clip//etc/passwd", "/media/live/cam1/..%2f..%2fsecreto.txt", "/media/live/..%2f/secreto.txt",
    "/media/live/cam2/index.m3u8", "/media/live/cam1/source.json", "/media/live/cam1/index.m3u8%00",
    "/media/live/cam1/index.m3u8%0a", "/static/../app.py", "/static/..%2fapp.py",
])
def test_recorrido_de_rutas(inside, path):
    r = inside.get(path)
    assert r.status_code in (403, 404) and "SECRETO" not in r.text


def test_enlaces_simbolicos_no_salen_de_la_carpeta(client, world):
    base = world / "rec" / "video" / "PUERTA"
    (base / "trampa.mp4").symlink_to(world / "secreto.txt")
    (world / "rec" / "todo").symlink_to(world, target_is_directory=True)
    os.mkfifo(base / "tubo.mp4")
    sign_in(client)
    state = client.get("/api/state").json()
    assert len(state["folders"]) == 1
    folder = state["folders"][0]["id"]
    assert len(client.get(f"/api/recordings?folder={folder}").json()["clips"]) == 1


def test_archivo_cambiado_por_enlace_tras_indexar(inside, world):
    clip = first_clip(inside)
    target = next((world / "rec").rglob("*.mp4"))
    target.unlink()
    target.symlink_to(world / "secreto.txt")
    assert inside.get(f"/media/clip/{clip['id']}").status_code == 404


def test_carpeta_cambiada_por_enlace_tras_indexar(inside, world):
    clip = first_clip(inside)
    (world / "fuera").mkdir()
    (world / "fuera" / "1_2026-05-04_10-00-00_001.mp4").write_text("SECRETO")
    (world / "rec" / "video" / "PUERTA").rename(world / "vieja")
    (world / "rec" / "video" / "PUERTA").symlink_to(world / "fuera")
    assert inside.get(f"/media/clip/{clip['id']}").status_code == 404


def test_no_se_filtran_rutas_ni_errores(inside):
    text = json.dumps([inside.get("/api/state").json(), first_clip(inside)])
    assert "PUERTA/" not in text and "/rec" not in text and ".mp4" not in text
    assert inside.get("/nada").json() == {"error": "No encontrado"}


def test_reproduccion_por_rangos(inside, world):
    data = next((world / "rec").rglob("*.mp4")).read_bytes()
    clip = first_clip(inside)
    assert (clip["start"], clip["end"]) == (36000, 39600)
    url = f"/media/clip/{clip['id']}"
    assert inside.get(url).content == data
    r = inside.get(url, headers={"range": "bytes=100-199"})
    assert r.status_code == 206 and r.content == data[100:200] and r.headers["content-range"] == f"bytes 100-199/{len(data)}"
    assert inside.get(url, headers={"range": "bytes=-10"}).content == data[-10:]
    head = inside.head(url)
    assert head.content == b"" and head.headers["content-length"] == str(len(data))


@pytest.mark.parametrize("value", ["bytes=5-2", "bytes=99999999-", "bytes=0-1,3-4", "bytes=-0", "bytes=-", "x", "bytes=" + "9" * 40 + "-"])
def test_rangos_abusivos(value):
    assert parse_range(value, 1000) is None


def test_descriptores_se_cierran(inside):
    url = f"/media/clip/{first_clip(inside)['id']}"
    before = len(os.listdir("/proc/self/fd"))
    for header in ("bytes=0-10", "bytes=9-1"):
        for _ in range(20):
            inside.get(url, headers={"range": header})
            inside.head(url)
    assert len(os.listdir("/proc/self/fd")) <= before + 2


# --- Vivo ---
def test_en_vivo_no_muestra_imagen_vieja(inside, world):
    index = world / "live" / "cam1" / "index.m3u8"
    assert inside.get("/media/live/cam1/index.m3u8").status_code == 200
    os.utime(index, (1, 1))
    assert inside.get("/media/live/cam1/index.m3u8").status_code == 404


# --- Navegador ---
@pytest.mark.parametrize("url", ["/", "/nada", "/api/state", "/static/app.js"])
def test_cabeceras_en_toda_respuesta(client, url):
    h = client.get(url).headers
    assert h["cache-control"] == "no-store" and h["x-frame-options"] == "DENY"
    assert "default-src 'none'" in h["content-security-policy"] and "unsafe" not in h["content-security-policy"]
    assert "access-control-allow-origin" not in h


def test_archivos_publicos_no_incluyen_datos(client):
    for url in PUBLIC:
        r = client.get(url)
        assert r.status_code == 200 and b"Puerta" not in r.content


def test_registro_sin_secretos_ni_lineas_inyectadas(client, capsys):
    sign_in(client, "clave-que-no-debe-salir")
    client.get("/", headers={"tailscale-user-login": 'x"}\\n{"event":"login'})
    sign_in(client)
    out = capsys.readouterr().out
    assert "clave-que-no-debe-salir" not in out and PASSWORD not in out
    for line in out.splitlines():
        json.loads(line)


# --- Configuración ---
def test_configuracion_insegura_no_arranca(config):
    base = {"host": HOST, "allowed_logins": [ME], "password_hash": config.password_hash, "totp_secret": SECRET}
    parse(base)
    for change in ({"allowed_logins": []}, {"allowed_logins": ["*"]}, {"password_hash": ""}, {"password_hash": "texto"},
                   {"totp_secret": ""}, {"totp_secret": "ABCD"}, {"host": ""}, {"host": "*"}, {"cameras": [{"id": "../x"}]}):
        with pytest.raises(ConfigError):
            parse({**base, **change})
    assert config.password_hash not in repr(config) and SECRET not in repr(config)


def test_totp_rfc6238():
    secret = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
    assert auth.totp(secret, 59 // 30) == "287082" and auth.totp(secret, 1111111109 // 30) == "081804"
