#!/usr/bin/env bash
# deploy.sh - deploy Homey Wood di SATU server (web1-dmz atau web2-dmz).
#
# Cara pakai (di server, dari folder mana pun):
#   bash ~/PBL_RKS_307/deploy.sh            # deploy kalau ada commit baru
#   bash ~/PBL_RKS_307/deploy.sh --paksa    # build ulang walau tidak ada commit baru
#
# Urutan yang benar: jalankan di web1-dmz dulu, pastikan sehat, baru web2-dmz.
# Skrip ini TIDAK menjalankan migration database (lihat peringatan di bawah).

set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"   # akar repo (tempat docker-compose.yml)
BRANCH="${BRANCH:-main}"
SERVICE="${SERVICE:-web}"                                   # nama service di docker-compose.yml
HEALTH_URL="${HEALTH_URL:-http://localhost:8080/health}"
TRIES="${TRIES:-30}"                                        # 30 x 2 detik = maks 60 detik menunggu sehat
SLEEP="${SLEEP:-2}"
FORCE=0
[ "${1:-}" = "--paksa" ] && FORCE=1

log()  { printf '\n[deploy] %s\n' "$*"; }
fail() { printf '\n[deploy] GAGAL: %s\n' "$*" >&2; exit 1; }

wait_healthy() {
  local i
  for i in $(seq 1 "$TRIES"); do
    if curl -fsS --max-time 3 "$HEALTH_URL" >/dev/null 2>&1; then
      return 0
    fi
    sleep "$SLEEP"
  done
  return 1
}

cd "$REPO_DIR"
log "Server: $(hostname)  |  Folder: $REPO_DIR"

# 1. Pastikan konfigurasi compose valid dan tidak ada perubahan lokal yang akan bentrok
docker compose config -q || fail "docker-compose.yml tidak valid atau tidak ditemukan di $REPO_DIR"
if ! git diff --quiet || ! git diff --cached --quiet; then
  git status --short
  fail "ada perubahan lokal yang belum di-commit di server. Rapikan dulu supaya git pull tidak bentrok."
fi

OLD="$(git rev-parse HEAD)"
log "Versi sekarang: $(git log -1 --format='%h %s')"

# 2. Lihat apa yang akan masuk
git fetch origin "$BRANCH"
INCOMING="$(git log --oneline "HEAD..origin/$BRANCH")"
if [ -z "$INCOMING" ] && [ "$FORCE" -eq 0 ]; then
  log "Sudah versi terbaru, tidak ada yang perlu di-deploy. (Pakai --paksa untuk build ulang.)"
  exit 0
fi
if [ -n "$INCOMING" ]; then
  log "Commit yang akan masuk:"
  echo "$INCOMING"
fi

# 3. Tarik kode (ff-only: tidak membuat commit merge, gagal kalau riwayat bercabang)
git pull --ff-only origin "$BRANCH" || fail "git pull gagal. Tidak ada perubahan yang diterapkan ke container."
NEW="$(git rev-parse HEAD)"

if git diff --name-only "$OLD" "$NEW" | grep -Eq 'migrations/|app/models\.py'; then
  printf '\n[deploy] PERINGATAN: ada perubahan skema database (migrations/ atau models.py).\n'
  printf '[deploy] Migration TIDAK dijalankan otomatis. Jalankan manual dan hati-hati sebelum/sesudah ini.\n'
fi

# 4. Build ulang dan nyalakan container
log "Build dan jalankan ulang service '$SERVICE'..."
if docker compose up -d --build "$SERVICE" && wait_healthy; then
  log "BERHASIL. Versi sekarang: $(git log -1 --format='%h %s')"
  docker compose ps
  exit 0
fi

# 5. Gagal: kembalikan ke versi sebelumnya
printf '\n[deploy] Health check GAGAL setelah deploy. Mengembalikan ke %s ...\n' "${OLD:0:7}"
docker compose logs --tail 30 "$SERVICE" || true
git reset --hard "$OLD"
docker compose up -d --build "$SERVICE" || true
if wait_healthy; then
  fail "deploy dibatalkan dan server sudah dikembalikan ke versi ${OLD:0:7} (sehat). Periksa log di atas."
fi
fail "rollback ke ${OLD:0:7} selesai tapi health check MASIH gagal. Periksa server ini sekarang (docker compose logs $SERVICE)."