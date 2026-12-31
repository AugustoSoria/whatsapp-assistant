#!/bin/bash
# Installs or updates the app on the instance. Idempotent: run it again to deploy a new version.
#   Run it with Session Manager (or: aws ssm send-command ... AWS-RunShellScript), as root.
set -euo pipefail
exec > >(tee -a /var/log/whatsapp-assistant-setup.log) 2>&1
echo "=== $(date -Is) setup"

REPO_URL=${REPO_URL:-https://github.com/AugustoSoria/whatsapp-assistant.git}
BRANCH=${BRANCH:-master}
DIR=/opt/whatsapp-assistant
REGION=${AWS_REGION:-us-east-1}

if [ -d "$DIR/.git" ]; then
  git -C "$DIR" fetch --depth 1 origin "$BRANCH"
  git -C "$DIR" reset --hard "origin/$BRANCH"
else
  git clone --depth 1 --branch "$BRANCH" "$REPO_URL" "$DIR"
fi

# Writes .env from Parameter Store on every start: change the parameter and restart the service.
cat > /usr/local/bin/whatsapp-assistant-env <<SCRIPT
#!/bin/bash
set -euo pipefail
umask 077
/snap/bin/aws ssm get-parameter --region "$REGION" --name /whatsapp-assistant/env --with-decryption \
  --query Parameter.Value --output text > "$DIR/.env"
SCRIPT
chmod 755 /usr/local/bin/whatsapp-assistant-env

cat > /etc/systemd/system/whatsapp-assistant.service <<UNIT
[Unit]
Description=WhatsApp assistant demo (docker compose)
Requires=docker.service
After=docker.service network-online.target
Wants=network-online.target

[Service]
Type=oneshot
RemainAfterExit=yes
WorkingDirectory=$DIR
ExecStartPre=/usr/local/bin/whatsapp-assistant-env
ExecStart=/usr/bin/docker compose -p whatsapp-assistant up -d --build --remove-orphans
ExecStop=/usr/bin/docker compose -p whatsapp-assistant down
TimeoutStartSec=0

[Install]
WantedBy=multi-user.target
UNIT

systemctl daemon-reload
systemctl enable whatsapp-assistant
systemctl restart whatsapp-assistant
curl -sf --retry 40 --retry-delay 3 --retry-all-errors http://localhost:8080/api/health
echo
# Old images of this app only. Docker's build cache is shared with the other app on the instance and has
# no per-project filter, so it is left alone.
docker image prune -f --filter label=app=whatsapp-assistant
echo "=== done"
