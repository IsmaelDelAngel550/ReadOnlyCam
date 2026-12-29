# ReadOnlyCam

Mira tus cámaras y grabaciones desde el celular, **sin poder borrar ni cambiar nada**, sin abrir puertos en tu router y sin pagar una suscripción.

ReadOnlyCam no reemplaza tu grabador. Toma el video en vivo directo de tus cámaras RTSP y lee la carpeta donde tu programa ya guarda los videos. Funciona con las carpetas de Agent DVR, pero es un proyecto independiente, sin relación con iSpyConnect.

> **Úsalo solo detrás de Tailscale.** No lo publiques en internet, no abras puertos y no actives Tailscale Funnel.

- [Qué necesitas](#qué-necesitas)
- [Guía de instalación](#guía-de-instalación)
- [Uso diario](#uso-diario)
- [Si algo falla](#si-algo-falla)
- [Cómo protege tu red](#cómo-protege-tu-red)

## Qué necesitas

- Un equipo con **Debian 12 o posterior** que se quede encendido, normalmente el mismo que graba.
- Cámaras con **RTSP** y una IP fija en tu red. Necesitas su IP, usuario, contraseña y ruta RTSP.
- Una cuenta gratuita de [Tailscale](https://tailscale.com) con **verificación en dos pasos**.
- Una app de códigos en el celular, como Google Authenticator o Aegis.

La ruta RTSP cambia según la marca. Búscala en tu grabador o en el manual de la cámara. Ejemplos: `/live/ch00_1`, `/stream1`, `/Streaming/Channels/102`.

## Guía de instalación

Sigue el orden. Las reglas de Tailscale van **antes** de instalar.

### 1. Prepara tu red

1. Cambia las contraseñas de fábrica de tus cámaras y actualízalas en tu grabador.
2. En el router, reserva una IP fija para cada cámara y para el servidor.
3. Revisa que el router **no** tenga puertos redirigidos.
4. Recomendado: bloquea la salida a internet de las cámaras. Si pierden la hora, configúrales un servidor NTP de tu red.

### 2. Crea las reglas en Tailscale

Puedes hacerlo desde el celular en [login.tailscale.com](https://login.tailscale.com).

1. Inicia sesión y ve a **Access controls → JSON editor**.
2. Borra **todo** el contenido, pega esto con tu cuenta y presiona **Save**:

```json
{
  "tagOwners": {
    "tag:readonlycam": ["autogroup:admin"]
  },
  "grants": [
    {
      "src": ["TU-CUENTA@example.com"],
      "dst": ["tag:readonlycam"],
      "ip": ["tcp:443"]
    }
  ]
}
```

3. Recarga la página y confirma que se guardó y que ya no existe la regla `"src": ["*"], "dst": ["*"]`.
4. En **DNS**, activa **MagicDNS** y **HTTPS Certificates**.

Si ya usas Tailscale para otras cosas, combina las reglas con cuidado: lo que no aparezca queda bloqueado.

El nombre del equipo quedará en un registro público de certificados. Usa uno que no diga nada, no `camaras-casa`.

### 3. Conecta el servidor

```bash
sudo apt update && \
sudo apt install -y curl git && \
curl -fsSL https://tailscale.com/install.sh | sh && \
sudo tailscale up --qr --advertise-tags=tag:readonlycam
```

Escanea el QR con la cámara del celular e inicia sesión. Así tu cuenta no queda abierta en el servidor.

No uses `--ssh`, `--advertise-routes` ni `--advertise-exit-node`.

### 4. Instala ReadOnlyCam

```bash
git clone https://github.com/IsmaelDelAngel550/ReadOnlyCam && \
cd ReadOnlyCam && \
sudo bash install.sh
```

El asistente pregunta, en este orden:

| Pregunta | Qué responder |
|---|---|
| Nombre completo en Tailscale | Enter si ya aparece, por ejemplo `equipo.tailXXXX.ts.net` |
| Cuentas autorizadas | La misma cuenta que pusiste en las reglas |
| Contraseña nueva | Una nueva, de 12 caracteres o más |
| Código de 6 dígitos | Escanea el QR con tu app de códigos |
| Datos de cada cámara | Nombre, IP, puerto, ruta, usuario y contraseña. Se prueban al momento |
| Carpeta de grabaciones | La carpeta de los videos, no toda tu carpeta personal |
| Nombre visible de cada carpeta | El nombre de la cámara que graba ahí |

Las contraseñas no se ven al escribirlas. **No fotografíes el QR ni la clave de la app de códigos:** no caducan.

### 5. Actívalo en tu red privada

```bash
sudo tailscale serve --bg --https=443 http://127.0.0.1:8787 && \
sleep 10 && \
sudo readonlycam-check
```

Todo debe decir `BIEN`. Si algo dice `FALLA`, corrígelo antes de usarlo fuera de casa.

### 6. Entra desde el celular

1. Instala Tailscale en el celular e inicia sesión con la cuenta autorizada.
2. **Apaga el Wi-Fi** para probar como si estuvieras fuera.
3. Abre `https://EQUIPO.TAILNET.ts.net` y entra con tu contraseña y el código.
4. Comprueba que con Tailscale apagado la página **no** abre.
5. Opcional: en Chrome, **⋮ → Agregar a pantalla principal**.

Por último, reinicia el servidor y ejecuta `sudo readonlycam-check` para confirmar que todo vuelve solo.

## Uso diario

| Comando | Para qué |
|---|---|
| `sudo readonlycam-setup` | Cambiar contraseña, cámaras o carpeta |
| `sudo readonlycam-check` | Comprobar todas las barreras |
| `sudo journalctl -u readonlycam-web -o cat` | Ver quién entró y qué vio |
| `git pull && sudo bash install.sh` | Actualizar sin perder la configuración |
| `sudo bash uninstall.sh` | Quitarlo sin tocar tus grabaciones |

**Si pierdes el celular:** elimínalo en **Machines** dentro de Tailscale, ejecuta `sudo systemctl restart readonlycam-web.service` y cambia la contraseña y el código con `sudo readonlycam-setup`.

## Si algo falla

| Síntoma | Solución |
|---|---|
| `./install.sh: command not found` | Se perdió el permiso al copiar los archivos. Usa `sudo bash install.sh` |
| `requested tags ... are invalid or not permitted` | Las reglas del paso 2 no se guardaron |
| Error 404 al abrir el enlace de Tailscale | Venció o tiene un error. Repite `tailscale up` con `--qr --force-reauth` |
| `No hubo video` al agregar una cámara | Revisa contraseña, IP y ruta RTSP. No insistas muchas veces: algunas cámaras se bloquean |
| «Cuenta no autorizada» | La cuenta del celular debe estar en `readonlycam-setup` |
| «Host no permitido» | Abre el nombre completo `.ts.net`, no la IP |
| «Sin señal» | `sudo journalctl -u readonlycam-relay@cam1 -o cat` |
| El código de 6 dígitos nunca funciona | Revisa la hora del servidor con `timedatectl` |
| No aparecen grabaciones | Ejecuta `readonlycam-setup`, elige de nuevo la carpeta y acepta el permiso de lectura |

### Formatos

El visor entrega los archivos tal como están, así que depende del celular. MP4 con H.264 es lo más compatible. En Chrome para Android se han probado bien H.265, MP4 y MKV, aunque varía según el equipo. El iPhone no reproduce MKV: configura tu grabador para guardar en MP4.

## Cómo protege tu red

```
Celular ──Tailscale──▶ servidor (solo puerto 443)
                          │
                          ▼
                 Visor web · SIN RED · solo lectura
                    │                    │
        Grabaciones (solo lectura)   Video en vivo (memoria)
                                         ▲
                              ffmpeg · SIN RED · uno por cámara
                                         │  socket privado
                              Tubo fijo ─▶ una IP, un puerto
```

| Si alguien… | Lo detiene |
|---|---|
| escanea tu IP pública | No hay puertos abiertos |
| entra a tu red de Tailscale con otra cuenta | Las reglas de Tailscale y la lista de cuentas autorizadas |
| roba tu contraseña | El código de 6 dígitos y el dispositivo de Tailscale |
| roba tu celular desbloqueado | Solo puede mirar. La sesión vence y puedes revocar el equipo |
| **toma control total del visor** | El proceso no tiene red: no alcanza router, cámaras, SSH ni internet, y no puede borrar grabaciones |
| toma control de una cámara y ataca a ffmpeg | Ese proceso tampoco tiene red ni ve grabaciones |

Ningún sistema es 100 % seguro. Lo que **no** cubre está en [docs/SEGURIDAD.md](docs/SEGURIDAD.md). Tus claves se guardan solo en tu servidor, en `/etc/readonlycam`, legibles únicamente por root.

## Límites actuales

- Sin audio en vivo.
- El vivo lleva unos segundos de retraso (HLS).
- Una sola contraseña para todas las cuentas autorizadas.

## Uso responsable

Úsalo solo con cámaras y grabaciones tuyas o que tengas permiso de ver, y respeta las leyes de privacidad de tu país.

## Desarrollo

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install --require-hashes -r requirements.txt
pip install -r requirements-dev.txt
pytest
```

Las pruebas necesitan `ffmpeg` y no usan cámaras reales. Para reportar una vulnerabilidad, lee [SECURITY.md](SECURITY.md).

## Licencia

MIT. Incluye [hls.js](https://github.com/video-dev/hls.js) 1.7.5 (Apache-2.0, ver `docs/hls.js-LICENSE.txt`).
