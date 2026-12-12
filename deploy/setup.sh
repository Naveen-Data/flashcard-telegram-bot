#!/usr/bin/env bash
# One-time setup script — run this once on a fresh Oracle Cloud VM.
# Usage: bash deploy/setup.sh
set -euo pipefail

REPO_DIR="$(cd "$(dirname "$0")/.." && pwd)"

echo "==> Installing system packages..."
if command -v apt-get &>/dev/null; then
  sudo apt-get update -y -q
  sudo apt-get install -y -q python3 python3-pip python3-venv
elif command -v dnf &>/dev/null; then
  sudo dnf install -y -q python3 python3-pip
else
  echo "ERROR: Neither apt-get nor dnf found. Install Python 3 manually." && exit 1
fi

echo "==> Creating virtualenv and installing dependencies..."
python3 -m venv "$REPO_DIR/venv"
"$REPO_DIR/venv/bin/pip" install --quiet -r "$REPO_DIR/requirements.txt"

echo "==> Installing systemd service..."
for service in studybot studybot-mcp; do
  SERVICE_FILE="/etc/systemd/system/${service}.service"
  sudo cp "$REPO_DIR/deploy/${service}.service" "$SERVICE_FILE"
  sudo sed -i "s|USER_PLACEHOLDER|$USER|g" "$SERVICE_FILE"
  sudo sed -i "s|PROJECT_DIR_PLACEHOLDER|$REPO_DIR|g" "$SERVICE_FILE"
done

sudo systemctl daemon-reload
sudo systemctl enable studybot
sudo systemctl restart studybot

if grep -q '^MCP_OAUTH_ISSUER_URL=.' "$REPO_DIR/.env" \
  && grep -q '^MCP_OAUTH_RESOURCE_URL=.' "$REPO_DIR/.env" \
  && grep -q '^STUDYBOT_WEB_URL=.' "$REPO_DIR/.env" \
  && grep -q '^STUDYBOT_WEB_BOOTSTRAP_KEY=.' "$REPO_DIR/.env"; then
  sudo systemctl enable studybot-mcp
  sudo systemctl restart studybot-mcp
else
  sudo systemctl disable --now studybot-mcp || true
  echo "MCP service installed but disabled: configure first-party OAuth values in .env first."
fi

echo ""
echo "Done! Check status with: sudo systemctl status studybot studybot-mcp"
echo "View bot logs with:      sudo journalctl -u studybot -f"
echo "View MCP logs with:      sudo journalctl -u studybot-mcp -f"
