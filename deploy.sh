#!/bin/bash
# Inštalácia alebo aktualizácia findexu na serveri (Linux).
#   curl -fsSL https://raw.githubusercontent.com/kubiceq/findex/main/deploy.sh | bash
# Vytvorí priečinok ~/findex, stiahne docker-compose.yml a spustí findex + Watchtower.
set -e

DIR="${FINDEX_DIR:-$HOME/findex}"
RAW="https://raw.githubusercontent.com/kubiceq/findex/main"

if ! command -v docker &> /dev/null; then
    echo "Docker nie je nainštalovaný, inštalujem..."
    curl -fsSL https://get.docker.com | sh
    sudo usermod -aG docker "$USER"
    echo "Docker nainštalovaný. Odhlás sa, prihlás sa znova a spusti skript ešte raz."
    exit 0
fi

mkdir -p "$DIR/data"
cd "$DIR"
curl -fsSL "$RAW/docker-compose.yml" -o docker-compose.yml

docker compose pull
docker compose up -d --remove-orphans

echo ""
echo "Hotovo. Findex beží na http://$(hostname -I | awk '{print $1}'):8146"
echo "Priečinok: $DIR"
echo "Logy:      cd $DIR && docker compose logs -f findex"
echo "Zastaviť:  cd $DIR && docker compose down"
