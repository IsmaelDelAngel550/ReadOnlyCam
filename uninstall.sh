#!/usr/bin/env bash
# Quita ReadOnlyCam. Tus grabaciones no se tocan.
set -euo pipefail
[[ $EUID -eq 0 ]] || { echo "Ejecuta: sudo ./uninstall.sh" >&2; exit 1; }
folder=$(sed -n 's/^BindReadOnlyPaths=\(.*\):\/srv.*/\1/p' /etc/systemd/system/readonlycam-web.service.d/grabaciones.conf 2>/dev/null || true)
tailscale serve --https=443 off 2>/dev/null || true
systemctl disable --now readonlycam-web.socket readonlycam-web.service 2>/dev/null || true
for file in /etc/readonlycam/cameras/*.json; do
  [[ -e $file ]] || continue
  cam=$(basename "$file" .json)
  systemctl disable --now "readonlycam-relay@$cam.service" "readonlycam-cam@$cam.socket" || true
  systemctl stop "readonlycam-cam@$cam.service" || true
done
if [[ -n $folder && -d $folder ]]; then
  setfacl -R -x u:readonlycam-web -- "$folder" || true
  setfacl -R -d -x u:readonlycam-web -- "$folder" || true
fi
rm -rf /etc/systemd/system/readonlycam-* /opt/readonlycam /etc/readonlycam /run/readonlycam-live /run/readonlycam-cam \
  /usr/local/sbin/readonlycam-setup /usr/local/sbin/readonlycam-check
rmdir /srv/readonlycam/recordings /srv/readonlycam 2>/dev/null || true
systemctl daemon-reload
userdel readonlycam-web 2>/dev/null || true
userdel readonlycam-relay 2>/dev/null || true
groupdel readonlycam-live 2>/dev/null || true
echo "ReadOnlyCam eliminado."
