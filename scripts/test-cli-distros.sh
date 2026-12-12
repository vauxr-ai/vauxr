#!/usr/bin/env bash
# Reusable Docker smoke-test harness for the Vauxr CLI lifecycle and bundled web portal.
#
# Usage:
#   scripts/test-cli-distros.sh [--wheel PATH] [IMAGE ...]
#   DISTROS="ubuntu:24.04 debian:12" scripts/test-cli-distros.sh
#
# Defaults to testing: ubuntu:24.04, debian:12, rockylinux:9.
# If --wheel / WHEEL_PATH is not provided, builds a wheel into a temporary directory
# using the local checkout (building web-client/dist first if absent).

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DEFAULT_DISTROS=("ubuntu:24.04" "debian:12" "rockylinux:9")
WHEEL_PATH="${WHEEL_PATH:-}"
DISTRO_ARGS=()

usage() {
  cat <<'EOF'
Usage: scripts/test-cli-distros.sh [OPTIONS] [IMAGE ...]

Options:
  --wheel PATH   Use an existing prebuilt vauxr-*.whl instead of building one
  -h, --help     Show this help message

Environment:
  DISTROS        Space-separated list of Docker images (default: "ubuntu:24.04 debian:12 rockylinux:9")
  WHEEL_PATH     Alternative to --wheel
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --wheel)
      if [[ $# -lt 2 ]]; then
        echo "Error: --wheel requires a path argument" >&2
        exit 2
      fi
      WHEEL_PATH="$2"
      shift 2
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    -*)
      echo "Error: unknown option '$1'" >&2
      usage >&2
      exit 2
      ;;
    *)
      DISTRO_ARGS+=("$1")
      shift
      ;;
  esac
done

if [[ ${#DISTRO_ARGS[@]} -gt 0 ]]; then
  IMAGES=("${DISTRO_ARGS[@]}")
elif [[ -n "${DISTROS:-}" ]]; then
  read -r -a IMAGES <<< "${DISTROS}"
else
  IMAGES=("${DEFAULT_DISTROS[@]}")
fi

if ! command -v docker >/dev/null 2>&1; then
  echo "Error: docker is required to run distro smoke tests" >&2
  exit 1
fi

TMP_WHEEL_DIR=""
cleanup() {
  if [[ -n "$TMP_WHEEL_DIR" && -d "$TMP_WHEEL_DIR" ]]; then
    rm -rf "$TMP_WHEEL_DIR"
  fi
}
trap cleanup EXIT

if [[ -z "$WHEEL_PATH" ]]; then
  if [[ ! -f "$REPO_ROOT/web-client/dist/index.html" ]]; then
    echo "==> Building web-client/dist..."
    (cd "$REPO_ROOT" && npm run build)
  fi
  TMP_WHEEL_DIR="$(mktemp -d /tmp/vauxr-wheel-XXXXXX)"
  echo "==> Building wheel into $TMP_WHEEL_DIR using python:3.12-slim..."
  docker run --rm     -v "$REPO_ROOT:/src:ro"     -v "$TMP_WHEEL_DIR:/out"     python:3.12-slim     bash -ceu '
      pip install --no-cache-dir --quiet build hatchling
      cp -a /src /tmp/build-src
      cd /tmp/build-src
      python -m build --wheel --no-isolation --outdir /out
    '
  WHEEL_PATH="$(ls -1 "$TMP_WHEEL_DIR"/vauxr-*.whl | head -n 1)"
fi

if [[ ! -f "$WHEEL_PATH" ]]; then
  echo "Error: wheel not found at '$WHEEL_PATH'" >&2
  exit 1
fi

WHEEL_ABS="$(cd "$(dirname "$WHEEL_PATH")" && pwd)/$(basename "$WHEEL_PATH")"
WHEEL_NAME="$(basename "$WHEEL_ABS")"
echo "==> Testing wheel: $WHEEL_ABS"
echo "==> Target distros: ${IMAGES[*]}"

CONTAINER_SCRIPT='
set -euo pipefail
WHEEL_FILE="/wheels/$1"

echo "--- Installing prerequisites and Python 3.12+ venv ---"
if command -v apt-get >/dev/null 2>&1; then
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -qq
  apt-get install -y -qq --no-install-recommends curl ca-certificates >/dev/null
  if apt-cache show python3.12-venv >/dev/null 2>&1; then
    apt-get install -y -qq --no-install-recommends python3.12 python3.12-venv >/dev/null
  fi
elif command -v dnf >/dev/null 2>&1; then
  dnf install -y -q curl-minimal ca-certificates python3.12 >/dev/null 2>&1 ||     dnf install -y -q curl ca-certificates python3.12 >/dev/null
fi

if command -v python3.12 >/dev/null 2>&1 && python3.12 -m venv /opt/vauxr-venv >/dev/null 2>&1; then
  /opt/vauxr-venv/bin/pip install --no-cache-dir --quiet --upgrade pip
  /opt/vauxr-venv/bin/pip install --no-cache-dir --quiet "$WHEEL_FILE"
else
  curl -LsSf https://astral.sh/uv/install.sh | sh >/dev/null
  export PATH="$HOME/.local/bin:$PATH"
  uv venv --python 3.12 /opt/vauxr-venv >/dev/null
  uv pip install --python /opt/vauxr-venv/bin/python --quiet "$WHEEL_FILE"
fi

export PATH="/opt/vauxr-venv/bin:$PATH"
export REALTIME_ENABLED=0
export XDG_CONFIG_HOME=/tmp/vauxr-test/config
export XDG_DATA_HOME=/tmp/vauxr-test/data
export XDG_STATE_HOME=/tmp/vauxr-test/state

echo "--- 1. Verify vauxr --help and bare vauxr ---"
vauxr --help | grep -q "serve"
vauxr | grep -q "up"

echo "--- 2. Start service with vauxr up (daemon backend) ---"
vauxr up --timeout 15

echo "--- 3. Check vauxr status ---"
STATUS_OUT="$(vauxr status)"
echo "$STATUS_OUT"
echo "$STATUS_OUT" | grep -q "Service: running (daemon"
echo "$STATUS_OUT" | grep -q "Health:  ok (HTTP 200)"

echo "--- 4. Check vauxr logs ---"
vauxr logs -n 20 | grep -q "listening on"

echo "--- 5. Verify GET / serves bundled web portal HTML ---"
HTML_OUT="$(curl -fsS http://127.0.0.1:8080/)"
echo "$HTML_OUT" | grep -qiE "<!doctype html|<html"

echo "--- 6. Stop service with vauxr down ---"
vauxr down
STOPPED_OUT="$(vauxr status)"
echo "$STOPPED_OUT"
echo "$STOPPED_OUT" | grep -q "Service: stopped (daemon)"
'

FAILED=()
for image in "${IMAGES[@]}"; do
  echo ""
  echo "============================================================"
  echo "==> Running smoke test on $image"
  echo "============================================================"
  if docker run --rm     -v "$(dirname "$WHEEL_ABS"):/wheels:ro"     "$image"     bash -ceu "$CONTAINER_SCRIPT" -- "$WHEEL_NAME"; then
    echo "==> PASS: $image"
  else
    echo "==> FAIL: $image" >&2
    FAILED+=("$image")
  fi
done

echo ""
if [[ ${#FAILED[@]} -gt 0 ]]; then
  echo "Distro smoke tests FAILED for: ${FAILED[*]}" >&2
  exit 1
fi
echo "All distro smoke tests PASSED (${IMAGES[*]})."
