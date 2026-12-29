#!/usr/bin/env bash
# Instala ReadOnlyCam en Debian 12 o posterior. No toca Agent DVR, UFW ni el router.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"

[[ $EUID -eq 0 ]] || { echo "Ejecuta: sudo ./install.sh" >&2; exit 1; }
command -v apt-get >/dev/null || { echo "Este instalador es para Debian." >&2; exit 1; }
echo "==> Paquetes de Debian"
apt-get update -qq
apt-get install -y --no-install-recommends python3 python3-venv ffmpeg acl qrencode curl iproute2
/usr/bin/python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))' \
  || { echo "Se necesita Python 3.11 o posterior (Debian 12+)." >&2; exit 1; }

echo "==> Usuarios sin privilegios"
getent group readonlycam-live >/dev/null || groupadd --system readonlycam-live
for name in web relay; do
  id "readonlycam-$name" &>/dev/null || useradd --system --user-group --no-create-home \
    --home-dir /nonexistent --shell /usr/sbin/nologin "readonlycam-$name"
done

echo "==> Programa (propiedad de root; los servicios no pueden modificarlo)"
umask 022
install -d -m 0755 /opt/readonlycam /srv/readonlycam /srv/readonlycam/recordings
install -d -m 0700 /etc/readonlycam /etc/readonlycam/cameras
rm -rf /opt/readonlycam/readonlycam /opt/readonlycam/venv
cp -r --no-preserve=mode,ownership readonlycam /opt/readonlycam/
find /opt/readonlycam/readonlycam -name __pycache__ -prune -exec rm -rf {} +
/usr/bin/python3 -m venv /opt/readonlycam/venv
/opt/readonlycam/venv/bin/pip install --quiet --disable-pip-version-check --require-hashes --only-binary=:all: -r requirements.txt

echo "==> Servicios"
install -m 0644 deploy/*.socket deploy/*.service /etc/systemd/system/
install -m 0755 deploy/readonlycam-check /usr/local/sbin/readonlycam-check
cat > /usr/local/sbin/readonlycam-setup <<'CMD'
#!/bin/sh
cd /opt/readonlycam && exec /opt/readonlycam/venv/bin/python -m readonlycam.setup_cli "$@"
CMD
chmod 0755 /usr/local/sbin/readonlycam-setup
systemctl daemon-reload

if [[ -f /etc/readonlycam/web.json ]]; then
  echo "==> Configuración existente conservada; reiniciando"
  systemctl stop readonlycam-web.service || true
  systemctl restart readonlycam-web.socket
  for file in /etc/readonlycam/cameras/*.json; do
    cam=$(basename "$file" .json)
    systemctl restart "readonlycam-cam@$cam.socket" "readonlycam-relay@$cam.service"
  done
else
  readonlycam-setup
fi

cat <<'MSG'

Listo. Para publicarlo SOLO dentro de tu red privada:

  sudo tailscale serve --bg --https=443 http://127.0.0.1:8787
  sudo readonlycam-check

Nunca uses "tailscale funnel": eso lo abriría a todo internet.
MSG
