#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"
PORT="${IPTV_PORT:-8099}"

echo "[1/4] Building & starting iptv-gdlt Docker container ($(uname -m))..."
if docker compose version >/dev/null 2>&1; then
  docker compose up -d --build --force-recreate
else
  docker-compose up -d --build --force-recreate
fi

echo "[2/4] Waiting for http://127.0.0.1:${PORT}/health ..."
for i in $(seq 1 30); do
  if curl -fsS "http://127.0.0.1:${PORT}/health" >/dev/null 2>&1; then
    echo "      Health OK: $(curl -fsS http://127.0.0.1:${PORT}/health)"
    break
  fi
  sleep 1
done

echo "[3/4] Refreshing fallback sources, pruning dead streams & syncing fused XMLTV EPG..."
curl -fsS -X POST "http://127.0.0.1:${PORT}/api/fallbacks/refresh" -H "Content-Type: application/json" -d '{}' | head -c 400
echo ""
curl -fsS -X POST "http://127.0.0.1:${PORT}/api/fallbacks/prune" -H "Content-Type: application/json" -d '{}' | head -c 400
echo ""
curl -fsS -X POST "http://127.0.0.1:${PORT}/api/epg/refresh" -H "Content-Type: application/json" -d '{}'
echo ""

echo "[4/4] Verifying CCTV-1 live MPEG-TS & endpoints..."
curl -fsS "http://127.0.0.1:${PORT}/api/verify/G_CCTV-1-CQ"
echo ""
curl -fsS "http://127.0.0.1:${PORT}/tvbox.json"
echo ""

HOST_IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
HOST_IP="${HOST_IP:-127.0.0.1}"
echo ""
echo "Deployment complete!"
echo "  Web Console:  http://${HOST_IP}:${PORT}/"
echo "  TVBox Fused:  http://${HOST_IP}:${PORT}/tvbox.json"
echo "  M3U Playlist: http://${HOST_IP}:${PORT}/iptv.m3u"
echo "  TXT Playlist: http://${HOST_IP}:${PORT}/iptv.txt"
echo "  XMLTV EPG:    http://${HOST_IP}:${PORT}/epg.xml"
echo "  XMLTV GZ:     http://${HOST_IP}:${PORT}/epg.xml.gz"
echo "  DIYP EPG:     http://${HOST_IP}:${PORT}/epg"
