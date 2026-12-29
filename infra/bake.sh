#!/bin/bash
# Only the temporary public builder needs a package repository.
set -euo pipefail
trap 'shutdown -h now' EXIT
dnf install -y python3.12 python3.12-pip
python3.12 -m venv /opt/runtime
cat >/tmp/requirements.txt <<'PACKAGES'
__PACKAGES__
PACKAGES
/opt/runtime/bin/pip install --only-binary=:all: -r /tmp/requirements.txt
/opt/runtime/bin/python -c 'import flask, gunicorn, boto3, bcrypt, PIL'
command -v aws
useradd --system --no-create-home --shell /sbin/nologin folio
cat >/etc/systemd/system/folio.service <<'UNIT'
[Unit]
Description=Folio catalogue
After=network-online.target

[Service]
WorkingDirectory=/opt/folio
User=folio
Group=folio
EnvironmentFile=/etc/folio.env
ExecStart=/opt/runtime/bin/gunicorn --bind 0.0.0.0:8080 --workers 2 --threads 3 --timeout 45 "app:create_app()"
Restart=on-failure
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true

[Install]
WantedBy=multi-user.target
UNIT
dnf clean all
cloud-init clean --logs --machine-id
echo FOLIO_IMAGE_READY >/dev/console
