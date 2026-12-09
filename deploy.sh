#!/bin/bash
set -e

echo "================================================"
echo "  F-Index Deploy Script"
echo "================================================"

# 1. Check Docker is installed
if ! command -v docker &> /dev/null; then
    echo "[1/5] Docker not found. Installing..."
    curl -fsSL https://get.docker.com | sh
    sudo usermod -aG docker $USER
    echo "      Docker installed. You may need to log out and back in."
else
    echo "[1/5] Docker already installed: $(docker --version)"
fi

# 2. Check Docker Compose is available
if ! docker compose version &> /dev/null; then
    echo "[2/5] Docker Compose plugin not found. Installing..."
    sudo apt-get update && sudo apt-get install -y docker-compose-plugin
else
    echo "[2/5] Docker Compose available: $(docker compose version)"
fi

# 3. Create data folder if missing
echo "[3/5] Ensuring data/ folder exists..."
mkdir -p data

# 4. Stop any existing container
echo "[4/5] Stopping any existing F-Index container..."
docker compose down --remove-orphans 2>/dev/null || true

# 5. Build and start
echo "[5/5] Building and starting F-Index..."
docker compose up -d --build

echo ""
echo "================================================"
echo "  Done!"
echo "  Your site is live at: http://$(hostname -I | awk '{print $1}')"
echo "  Logs: docker compose logs -f"
echo "  Stop: docker compose down"
echo "================================================"
