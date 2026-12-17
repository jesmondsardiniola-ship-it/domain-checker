#!/usr/bin/env bash
# First-time setup on the server. Run once after uploading files via WinSCP.
set -e

DEPLOY_DIR="/root/nv-dashboard/domain-checker"

echo "==> Creating directories..."
mkdir -p "$DEPLOY_DIR/logs"
mkdir -p "$DEPLOY_DIR/data"
mkdir -p "$DEPLOY_DIR/uploads"

echo "==> Setting up Python virtual environment..."
cd "$DEPLOY_DIR"
python3 -m venv .venv
source .venv/bin/activate

echo "==> Installing dependencies..."
pip install --upgrade pip
pip install -r requirements.txt

echo "==> Registering app with PM2..."
pm2 start ecosystem.config.js
pm2 save
pm2 startup

echo ""
echo "Done! Domain Checker is running at http://192.168.50.60:3055"
