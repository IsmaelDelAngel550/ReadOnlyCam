# Modelo de seguridad

**Principio:** se asume que alguna capa va a fallar. Ninguna, por sí sola, debe dar acceso a la red local ni permitir borrar grabaciones.

## Piezas

| Servicio | Red | Ve grabaciones | Ve claves de cámaras |
|---|---|---|---|
| `readonlycam-web` | Ninguna | Solo lectura | No |
| `readonlycam-relay@cam` | Ninguna | No | Solo la suya |
| `readonlycam-cam@cam` | Una IP y un puerto fijos | No | No |

- **Entrada.** systemd abre `127.0.0.1:8787` y le pasa la conexión al visor, que corre con `PrivateNetwork=yes`.
- **Cada petición** pasa, en orden, por: no venir de Funnel, nombre de host exacto, método permitido, cuenta de Tailscale autorizada y sesión. Solo existen dos rutas `POST`: entrar y salir.
- **Acceso.** Contraseña con scrypt y TOTP de un solo uso. Bloqueo creciente desde el quinto fallo.
- **Sesión.** Token de 256 bits en cookie `__Host-`, `HttpOnly`, `Secure`, `SameSite=Strict`. Vence a los 30 minutos sin uso u 8 horas en total, y solo sirve para la cuenta que la creó.
- **Archivos.** El celular recibe identificadores opacos. El servidor abre cada tramo con `O_NOFOLLOW`, sin seguir enlaces simbólicos.
- **Claves de cámaras.** Nunca llegan al visor ni aparecen en `ps`; se ocultan en los registros.

## Por qué no basta con UFW

Tailscale agrega sus reglas al inicio del firewall y acepta el tráfico de su interfaz antes que UFW. El límite para el celular es la **política de Tailscale**. UFW sigue siendo útil para tu red local.

`IPAddressDeny=` de systemd es solo un refuerzo aquí: si el kernel no lo soporta, systemd lo ignora con un aviso. Por eso el aislamiento se apoya en espacios de red separados.

## Lo que NO cubre

- **Alguien con root en el servidor** o con el usuario dueño de las grabaciones.
- **Tu cuenta de Tailscale o de tu proveedor de identidad comprometida.** Podrían cambiar la política. Usa passkey; para no depender de Tailscale al agregar equipos, activa Tailnet Lock.
- **Otras puertas.** Agent DVR, SSH o las cámaras siguen visibles dentro de tu casa. Quien entre a tu Wi-Fi puede intentarlo ahí.
- **Capturas de pantalla** o descargas de quien ya tiene acceso legítimo: poder ver implica poder copiar.
- **Un visor comprometido puede leer las grabaciones** mientras siga activo. No tiene red propia, pero respondería a quien lo esté consultando.
- **Pérdida de las grabaciones** por robo o fallo del disco. Es otro problema: haz copias.

## Si pierdes el celular

1. Elimina el dispositivo en la consola de Tailscale. Eso corta el acceso de inmediato.
2. `sudo systemctl restart readonlycam-web.service` cierra todas las sesiones.
3. `sudo readonlycam-setup` y cambia la contraseña y el código.

## Comprobarlo tú mismo

- `pytest`: ataques a la aplicación (rutas, enlaces, CSRF, fuerza bruta, métodos, sesiones).
- `sudo readonlycam-check`: barreras en el servidor real.
- `tests/intruso.py`: actúa como un atacante que ya controla un servicio. Se ejecuta sustituyendo temporalmente `ExecStart` con `systemctl edit`.
