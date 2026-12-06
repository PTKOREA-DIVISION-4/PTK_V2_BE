#!/usr/bin/env bash
set -euo pipefail

NEW_IMAGE="$1"
SVC_DIR="${SVC_DIR:-/opt/ptk-v2}"
HERE="$(cd "$(dirname "$0")" && pwd)"

cp "$HERE/docker-compose.prod.yml" "$SVC_DIR/docker-compose.yml"
cd "$SVC_DIR"
[ -f .env ] || { echo "missing $SVC_DIR/.env" >&2; exit 1; }

compose() {
  API_IMAGE="$1" docker compose "${@:2}"
}

PREV_IMAGE="$(cat current_image 2>/dev/null || true)"

# .env 의 API_HOST_PORT (없으면 8000) 로 헬스체크한다
API_HOST_PORT="$(grep -E '^API_HOST_PORT=' .env | tail -1 | cut -d= -f2 || true)"
API_HOST_PORT="${API_HOST_PORT:-8000}"

healthy() {
  for _ in $(seq 1 60); do
    curl -fsS "http://127.0.0.1:${API_HOST_PORT}/health" >/dev/null 2>&1 && return 0
    sleep 3
  done
  return 1
}

compose "$NEW_IMAGE" pull api

# 기본 네트워크 MTU 가 설정과 다르면 볼륨은 그대로 두고 네트워크만 다시 만든다 (#91)
WANT_MTU="$(grep -E '^DOCKER_NETWORK_MTU=' .env | tail -1 | cut -d= -f2 || true)"
WANT_MTU="${WANT_MTU:-1442}"
HAVE_MTU="$(docker network inspect ptk-v2_default \
  --format '{{index .Options "com.docker.network.driver.mtu"}}' 2>/dev/null || true)"
if docker network inspect ptk-v2_default >/dev/null 2>&1 && [ "$HAVE_MTU" != "$WANT_MTU" ]; then
  echo "network MTU '${HAVE_MTU:-default}' -> '$WANT_MTU': recreating network"
  compose "$NEW_IMAGE" down --remove-orphans
fi

compose "$NEW_IMAGE" up -d --remove-orphans

if healthy; then
  echo "$NEW_IMAGE" > current_image
  docker image prune -f >/dev/null || true
  echo "deployed $NEW_IMAGE"
  exit 0
fi

echo "unhealthy; logs:" >&2
compose "$NEW_IMAGE" logs --tail 80 api >&2 || true

if [ -n "$PREV_IMAGE" ]; then
  echo "rollback to $PREV_IMAGE" >&2
  compose "$PREV_IMAGE" up -d api
  healthy && echo "rollback ok" >&2
fi

exit 1
