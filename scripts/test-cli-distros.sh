#!/usr/bin/env bash
# Reusable Docker smoke-test harness for install.sh, Vauxr CLI lifecycle, and bundled web portal.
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
      echo "Error: unknown option: $1" >&2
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
  docker run --rm \
    -v "$REPO_ROOT:/src:ro" \
    -v "$TMP_WHEEL_DIR:/out" \
    python:3.12-slim \
    bash -ceu '
      pip install --no-cache-dir --quiet build hatchling hatch-vcs
      cp -a /src /tmp/build-src
      cd /tmp/build-src
      python -m build --wheel --no-isolation --outdir /out
    '
  WHEEL_PATH="$(ls -1 "$TMP_WHEEL_DIR"/vauxr-*.whl | head -n 1)"
fi

if [[ ! -f "$WHEEL_PATH" ]]; then
  echo "Error: wheel not found at $WHEEL_PATH" >&2
  exit 1
fi

WHEEL_ABS="$(cd "$(dirname "$WHEEL_PATH")" && pwd)/$(basename "$WHEEL_PATH")"
WHEEL_NAME="$(basename "$WHEEL_ABS")"
echo "==> Testing wheel: $WHEEL_ABS"
echo "==> Target distros: ${IMAGES[*]}"

CONTAINER_SCRIPT='
set -euo pipefail
WHEEL_FILE="/wheels/$1"

echo "--- Installing minimal container prerequisites (curl, ca-certificates) ---"
if command -v apt-get >/dev/null 2>&1; then
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -qq
  apt-get install -y -qq --no-install-recommends curl ca-certificates >/dev/null
elif command -v dnf >/dev/null 2>&1; then
  dnf install -y -q curl-minimal ca-certificates >/dev/null 2>&1 || \
    dnf install -y -q curl ca-certificates >/dev/null
fi

export HOME=/tmp/vauxr-home
export SHELL=/bin/bash
mkdir -p "$HOME"

echo "--- 1. Run install.sh --package $WHEEL_FILE --lite ---"
INSTALL_OUT="$(NO_COLOR=1 sh /installer/install.sh --package "$WHEEL_FILE" --lite)"
echo "$INSTALL_OUT"
test -d "$HOME/.local/share/vauxr/venv"
test -L "$HOME/.local/bin/vauxr"
echo "$INSTALL_OUT" | grep -q "Updated $HOME/.bashrc"
echo "$INSTALL_OUT" | grep -q "Installed!"

export PATH="$HOME/.local/bin:$PATH"
export REALTIME_ENABLED=0

echo "--- 2. Verify vauxr --help and bare vauxr ---"
vauxr --help | grep -q "serve"
vauxr | grep -q "up"

echo "--- 3. Start service with vauxr up (daemon backend) ---"
vauxr up --timeout 20

echo "--- 4. Check vauxr status ---"
STATUS_OUT="$(vauxr status)"
echo "$STATUS_OUT"
echo "$STATUS_OUT" | grep -q "Service: running (daemon"
echo "$STATUS_OUT" | grep -q "Health:  ok (HTTP 200)"

echo "--- 5. Check vauxr logs ---"
vauxr logs -n 20 | grep -q "listening on"

echo "--- 6. Verify GET / serves bundled web portal HTML ---"
HTML_OUT="$(curl -fsS http://127.0.0.1:8080/)"
echo "$HTML_OUT" | grep -qiE "<!doctype html|<html"

echo "--- 7. Verify owner onboarding flow from /tmp without VAUXR_DATA_DIR ---"
unset VAUXR_DATA_DIR VAUXR_CONFIG_DIR VAUXR_CONFIG_FILE
"$HOME/.local/share/vauxr/venv/bin/python" - <<PYEOF
import http.client
import http.cookies
import json
import os
import pty
import subprocess
from pathlib import Path

env = dict(os.environ)
for key in ("VAUXR_DATA_DIR", "VAUXR_CONFIG_DIR", "VAUXR_CONFIG_FILE"):
    env.pop(key, None)
env["NO_COLOR"] = "1"

master_fd, slave_fd = pty.openpty()
proc = subprocess.Popen(
    ["vauxr", "owner", "claim"],
    cwd="/tmp",
    stdin=slave_fd,
    stdout=slave_fd,
    stderr=slave_fd,
    close_fds=True,
    env=env,
)
os.close(slave_fd)
chunks = []
try:
    while True:
        try:
            data = os.read(master_fd, 4096)
        except OSError:
            break
        if not data:
            break
        chunks.append(data)
finally:
    os.close(master_fd)

rc = proc.wait(timeout=15)
assert rc == 0, f"vauxr owner claim exited with {rc}"
output = b"".join(chunks).decode("utf-8", errors="replace")
lines = [line.strip() for line in output.splitlines() if line.strip()]
assert lines, "vauxr owner claim produced no output"
claim_code = lines[-1]
assert len(claim_code) >= 20, "unexpected claim code length"
assert not Path("/tmp/data/authz.json").exists(), "authz.json leaked into /tmp/data"

base_headers = {
    "Host": "localhost:8080",
    "Origin": "http://localhost:8080",
    "Content-Type": "application/json",
}

def request_json(method, path, payload=None, extra_headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", 8080, timeout=10)
    try:
        headers = dict(base_headers)
        if extra_headers:
            headers.update(extra_headers)
        body = None if payload is None else json.dumps(payload).encode("utf-8")
        conn.request(method, path, body=body, headers=headers)
        resp = conn.getresponse()
        raw = resp.read()
        return resp.status, resp.getheaders(), json.loads(raw.decode("utf-8"))
    finally:
        conn.close()

status, _, claim_body = request_json("POST", "/api/auth/claim", {"code": claim_code})
assert status == 200, f"POST /api/auth/claim returned {status}"
operator_token = claim_body.get("operator_token")
save_ack = claim_body.get("save_acknowledgement")
assert isinstance(operator_token, str) and operator_token.startswith("vx_op_")
assert isinstance(save_ack, str) and len(save_ack) > 0

status, _, _ = request_json(
    "POST",
    "/api/auth/save",
    {"saved": True, "save_acknowledgement": save_ack},
)
assert status == 200, f"POST /api/auth/save returned {status}"

status, headers, _ = request_json(
    "POST",
    "/api/auth/login",
    {"operator_token": operator_token},
)
assert status == 200, f"POST /api/auth/login returned {status}"

cookies = http.cookies.SimpleCookie()
for k, v in headers:
    if k.lower() == "set-cookie":
        cookies.load(v)
assert "vauxr_owner" in cookies and cookies["vauxr_owner"].value
cookie_header = "vauxr_owner=" + cookies["vauxr_owner"].value

status, _, session_body = request_json(
    "GET",
    "/api/auth/session",
    extra_headers={"Cookie": cookie_header},
)
assert status == 200, f"GET /api/auth/session returned {status}"
assert isinstance(session_body.get("csrf_token"), str) and session_body["csrf_token"]
print("Owner onboarding smoke passed (claim -> save -> login -> session).")
PYEOF

echo "--- 8. Stop service with vauxr down ---"
vauxr down
STOPPED_OUT="$(vauxr status)"
echo "$STOPPED_OUT"
echo "$STOPPED_OUT" | grep -q "Service: stopped (daemon)"

echo "--- 9. Verify install.sh --uninstall removes venv/symlink and preserves config/data ---"
UNINSTALL_OUT="$(NO_COLOR=1 sh /installer/install.sh --uninstall)"
echo "$UNINSTALL_OUT"
test ! -e "$HOME/.local/bin/vauxr"
test ! -d "$HOME/.local/share/vauxr/venv"
test -d "$HOME/.config/vauxr"
test -d "$HOME/.local/share/vauxr/data"
'

FAILED=()
for image in "${IMAGES[@]}"; do
  echo ""
  echo "============================================================"
  echo "==> Running smoke test on $image"
  echo "============================================================"
  if docker run --rm \
    -v "$(dirname "$WHEEL_ABS"):/wheels:ro" \
    -v "$REPO_ROOT/install.sh:/installer/install.sh:ro" \
    "$image" \
    bash -ceu "$CONTAINER_SCRIPT" -- "$WHEEL_NAME"; then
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
