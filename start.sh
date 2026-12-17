#!/usr/bin/env bash
# Restart or start the domain-checker process via PM2.
set -euo pipefail

DEPLOY_DIR="/home/pc-user/nv-dashboard/domain-checker"
APP_URL="http://192.168.10.90:3055"

cd "$DEPLOY_DIR"
mkdir -p logs

if pm2 describe domain-checker >/dev/null 2>&1; then
  echo "==> Restarting domain-checker..."
  pm2 restart ecosystem.config.js --update-env
else
  echo "==> Starting domain-checker for the first time..."
  pm2 start ecosystem.config.js
fi

pm2 save

echo ""
echo "Domain Checker running at ${APP_URL}"
pm2 logs domain-checker --lines 20 --nostream