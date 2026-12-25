#!/bin/bash
# EC2 user data for Amazon Linux 2023 (Learner Lab). Paste into the launch template.
# Before use: upload the repo zip to S3 (aws s3 cp logistics-tracker.zip s3://<bucket>/app/) and set the values below.
# The instance profile must be LabInstanceProfile (it gives the server LabRole), so that it can read from S3.
set -euxo pipefail

APP_BUCKET="logistics-poc-imports"          # bucket holding app/logistics-tracker.zip
DATABASE_URL="mysql+pymysql://admin:CHANGE_ME@CHANGE_ME.rds.amazonaws.com:3306/logistics?ssl_ca=/opt/logitrack/rds-ca.pem"
DEMO_PASSWORD="CHANGE_ME"                   # first password of operator1, cs1 and admin1 (8+ characters)
# Signs the login cookies. Derived from DATABASE_URL so that every instance behind the ALB has the same key.
SECRET_KEY="$(printf 'logitrack-session:%s' "$DATABASE_URL" | sha256sum | cut -d' ' -f1)"

dnf upgrade -y --security --releasever=latest || true
dnf install -y python3.13 unzip cronie
systemctl enable --now crond

mkdir -p /opt/logitrack && cd /opt/logitrack
aws s3 cp "s3://${APP_BUCKET}/app/logistics-tracker.zip" app.zip
unzip -o app.zip && rm app.zip
python3.13 -m venv .venv
.venv/bin/pip install -r requirements.txt
# Amazon's certificates for RDS, so the app only talks to the real database, over TLS
curl -fsS --retry 5 -o rds-ca.pem https://truststore.pki.rds.amazonaws.com/global/global-bundle.pem

cat > .env <<ENV
DATABASE_URL=${DATABASE_URL}
SECRET_KEY=${SECRET_KEY}
ENV

# Create the demo users and seed synthetic data once (skips what already exists)
DEMO_PASSWORD="$DEMO_PASSWORD" .venv/bin/flask --app run seed || true

cat > /etc/systemd/system/logitrack.service <<'UNIT'
[Unit]
Description=LogiTrack shipment tracking prototype
After=network-online.target

[Service]
WorkingDirectory=/opt/logitrack
ExecStartPre=/bin/rm -f /run/logitrack-leaving
# A server that is shut down says so on /health and works on for 20 s. The ALB needs about 10 s to notice (R14). After a crash it starts again at once.
ExecStop=/bin/sh -c 'if [ -n "$MAINPID" ]; then touch /run/logitrack-leaving; sleep 20; fi'
ExecStart=/opt/logitrack/.venv/bin/gunicorn -w 2 --threads 4 --keep-alive 130 --timeout 120 -b 0.0.0.0:80 --access-logfile /var/log/logitrack-access.log --error-logfile /var/log/logitrack-error.log run:app
Restart=always

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable --now logitrack

# Retry worker every minute (application-level queue fallback)
echo "* * * * * root cd /opt/logitrack && .venv/bin/flask --app run retry-worker >> /var/log/logitrack-retry.log 2>&1" > /etc/cron.d/logitrack-retry
