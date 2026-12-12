#!/bin/sh
# Vauxr installer — zero-sudo isolated Python 3.12+ installation.
# Usage: curl -fsSL https://vauxr.ai/install.sh | sh

set -eu

# --- ANSI styling (honors NO_COLOR, FORCE_COLOR, and TTY) ---
USE_COLOR=0
if [ -n "${NO_COLOR:-}" ]; then
  USE_COLOR=0
elif [ -n "${FORCE_COLOR:-}" ] && [ "${FORCE_COLOR}" != "0" ]; then
  USE_COLOR=1
elif [ -t 1 ]; then
  USE_COLOR=1
fi

if [ "$USE_COLOR" -eq 1 ]; then
  C_RESET=$(printf '\033[0m')
  C_BOLD=$(printf '\033[1m')
  C_DIM=$(printf '\033[2m')
  C_PURPLE=$(printf '\033[38;5;141m')
  C_CYAN=$(printf '\033[36m')
  C_GREEN=$(printf '\033[32m')
  C_YELLOW=$(printf '\033[33m')
  C_RED=$(printf '\033[31m')
else
  C_RESET=""
  C_BOLD=""
  C_DIM=""
  C_PURPLE=""
  C_CYAN=""
  C_GREEN=""
  C_YELLOW=""
  C_RED=""
fi

print_logo() {
  if [ "$USE_COLOR" -ne 1 ]; then
    return 0
  fi
  printf "%s" "$C_PURPLE$C_BOLD"
  printf '██╗   ██╗ █████╗ ██╗   ██╗██╗  ██╗██████╗\n'
  printf '██║   ██║██╔══██╗██║   ██║╚██╗██╔╝██╔══██╗\n'
  printf '╚██╗ ██╔╝███████║██║   ██║ ╚███╔╝ ██████╔╝\n'
  printf ' ╚████╔╝ ██╔══██║╚██████╔╝ ██╔██╗ ██╔══██╗\n'
  printf '  ╚═══╝  ╚═╝  ╚═╝ ╚═════╝ ╚═╝  ╚═╝╚═╝  ╚═╝\n'
  printf "%s%sopen-source voice gateway%s\n\n" "$C_RESET" "$C_CYAN" "$C_RESET"
}

info() {
  printf "%s==>%s %s\n" "$C_PURPLE$C_BOLD" "$C_RESET" "$1"
}

ok() {
  printf "%s✓%s %s\n" "$C_GREEN$C_BOLD" "$C_RESET" "$1"
}

warn() {
  printf "%s!%s %s\n" "$C_YELLOW$C_BOLD" "$C_RESET" "$1"
}

err() {
  printf "%s✗%s %s\n" "$C_RED$C_BOLD" "$C_RESET" "$1" >&2
}

usage() {
  print_logo
  printf "%sVauxr Installer%s\n\n" "$C_PURPLE$C_BOLD" "$C_RESET"
  printf "Usage: sh install.sh [OPTIONS]\n\n"
  printf "Options:\n"
  printf "  %s--python PATH%s        Use a specific Python 3.12+ interpreter\n" "$C_CYAN" "$C_RESET"
  printf "  %s--lite%s               Install core Vauxr without [realtime] WebRTC extras\n" "$C_CYAN" "$C_RESET"
  printf "  %s--package SPEC%s       Install a specific wheel path, VCS URL, or package spec\n" "$C_CYAN" "$C_RESET"
  printf "  %s--start%s              Run vauxr up automatically after installation\n" "$C_CYAN" "$C_RESET"
  printf "  %s--no-modify-path%s     Do not update shell rc files to add ~/.local/bin to PATH\n" "$C_CYAN" "$C_RESET"
  printf "  %s--uninstall%s          Stop Vauxr and remove the installed binary and venv\n" "$C_CYAN" "$C_RESET"
  printf "  %s-h, --help%s           Show this help message\n" "$C_CYAN" "$C_RESET"
}

# --- Parse flags ---
PYTHON_ARG=""
LITE=0
PACKAGE_ARG=""
AUTO_START=0
MODIFY_PATH=1
UNINSTALL=0

while [ $# -gt 0 ]; do
  case "$1" in
    --python)
      if [ $# -lt 2 ]; then err "--python requires a path argument"; exit 2; fi
      PYTHON_ARG="$2"
      shift 2
      ;;
    --python=*)
      PYTHON_ARG="${1#--python=}"
      shift
      ;;
    --lite)
      LITE=1
      shift
      ;;
    --package)
      if [ $# -lt 2 ]; then err "--package requires a package spec or wheel path"; exit 2; fi
      PACKAGE_ARG="$2"
      shift 2
      ;;
    --package=*)
      PACKAGE_ARG="${1#--package=}"
      shift
      ;;
    --start)
      AUTO_START=1
      shift
      ;;
    --no-modify-path)
      MODIFY_PATH=0
      shift
      ;;
    --uninstall)
      UNINSTALL=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      err "Unknown option: $1"
      usage >&2
      exit 2
      ;;
  esac
done

# --- Resolve XDG paths ---
DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
CONFIG_HOME="${XDG_CONFIG_HOME:-$HOME/.config}"
VAUXR_ROOT="$DATA_HOME/vauxr"
VENV_DIR="$VAUXR_ROOT/venv"
USER_DATA_DIR="$VAUXR_ROOT/data"
USER_CONFIG_DIR="$CONFIG_HOME/vauxr"
BIN_DIR="$HOME/.local/bin"
BIN_LINK="$BIN_DIR/vauxr"

# --- Uninstall flow ---
if [ "$UNINSTALL" -eq 1 ]; then
  info "Uninstalling Vauxr..."
  if [ -x "$BIN_LINK" ]; then
    "$BIN_LINK" down >/dev/null 2>&1 || true
  elif [ -x "$VENV_DIR/bin/vauxr" ]; then
    "$VENV_DIR/bin/vauxr" down >/dev/null 2>&1 || true
  fi
  if [ -L "$BIN_LINK" ] || [ -e "$BIN_LINK" ]; then
    rm -f "$BIN_LINK"
    ok "Removed $BIN_LINK"
  fi
  if [ -d "$VENV_DIR" ]; then
    rm -rf "$VENV_DIR"
    ok "Removed $VENV_DIR"
  fi
  printf "\n%sVauxr has been uninstalled.%s\n" "$C_GREEN$C_BOLD" "$C_RESET"
  printf "%sYour configuration and data were preserved:%s\n" "$C_DIM" "$C_RESET"
  printf "  Config: %s%s%s\n" "$C_CYAN" "$USER_CONFIG_DIR" "$C_RESET"
  printf "  Data:   %s%s%s\n" "$C_CYAN" "$USER_DATA_DIR" "$C_RESET"
  printf "To wipe all user data as well, run:\n  %srm -rf \"%s\" \"%s\"%s\n" "$C_CYAN" "$USER_CONFIG_DIR" "$USER_DATA_DIR" "$C_RESET"
  exit 0
fi

# --- Determine package spec ---
if [ -n "$PACKAGE_ARG" ]; then
  if [ "$LITE" -eq 1 ]; then
    INSTALL_SPEC="$PACKAGE_ARG"
  else
    case "$PACKAGE_ARG" in
      *\[*\]*)
        INSTALL_SPEC="$PACKAGE_ARG"
        ;;
      *)
        INSTALL_SPEC="${PACKAGE_ARG}[realtime]"
        ;;
    esac
  fi
else
  if [ "$LITE" -eq 1 ]; then
    INSTALL_SPEC="vauxr"
  else
    INSTALL_SPEC="vauxr[realtime]"
  fi
fi

# --- Python 3.12+ discovery, uv bootstrap, and distro prerequisite detection ---
python_is_312_plus() {
  "$1" -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 12) else 1)" >/dev/null 2>&1
}

python_has_venv_and_pip() {
  "$1" -c "import venv, ensurepip" >/dev/null 2>&1
}

find_uv() {
  if command -v uv >/dev/null 2>&1; then
    command -v uv
    return 0
  fi
  for uv_cand in "$BIN_DIR/uv" "$HOME/.local/bin/uv" "${XDG_BIN_HOME:-$HOME/.local/bin}/uv" "$HOME/.cargo/bin/uv"; do
    if [ -x "$uv_cand" ]; then
      printf "%s\n" "$uv_cand"
      return 0
    fi
  done
  return 1
}

bootstrap_uv() {
  if UV_BIN="$(find_uv)"; then
    printf "%s\n" "$UV_BIN"
    return 0
  fi
  uv_installer="${TMPDIR:-/tmp}/vauxr-uv-install-$$.sh"
  uv_log="${TMPDIR:-/tmp}/vauxr-uv-install-$$.log"
  if command -v curl >/dev/null 2>&1; then
    info "Bootstrapping uv to install Python 3.12 (no sudo required)..." >&2
    if ! curl -fsSL --retry 3 --retry-delay 2 https://astral.sh/uv/install.sh -o "$uv_installer" 2>"$uv_log"; then
      err "Failed to download uv installer via curl:"
      cat "$uv_log" >&2 || true
      rm -f "$uv_installer" "$uv_log"
      return 1
    fi
  elif command -v wget >/dev/null 2>&1; then
    info "Bootstrapping uv via wget to install Python 3.12 (no sudo required)..." >&2
    if ! wget -qO "$uv_installer" https://astral.sh/uv/install.sh 2>"$uv_log"; then
      err "Failed to download uv installer via wget:"
      cat "$uv_log" >&2 || true
      rm -f "$uv_installer" "$uv_log"
      return 1
    fi
  else
    return 1
  fi
  mkdir -p "$BIN_DIR"
  if ! UV_INSTALL_DIR="$BIN_DIR" UV_NO_MODIFY_PATH=1 sh "$uv_installer" >"$uv_log" 2>&1; then
    err "uv installer failed:"
    cat "$uv_log" >&2 || true
    rm -f "$uv_installer" "$uv_log"
    return 1
  fi
  rm -f "$uv_installer" "$uv_log"
  if ! find_uv; then
    err "uv installer completed, but uv binary was not found in $BIN_DIR."
    return 1
  fi
}

detect_prereq_cmd() {
  PREREQ_CMD=""
  CAN_RUN_PREREQ=0
  SUDO_PREFIX=""
  HAS_ROOT_OR_SUDO=0
  if [ "$(id -u)" -eq 0 ]; then
    HAS_ROOT_OR_SUDO=1
  elif command -v sudo >/dev/null 2>&1; then
    SUDO_PREFIX="sudo "
    HAS_ROOT_OR_SUDO=1
  fi

  if command -v apt-get >/dev/null 2>&1; then
    if command -v apt-cache >/dev/null 2>&1 && apt-cache show python3.12-venv >/dev/null 2>&1; then
      PREREQ_CMD="${SUDO_PREFIX}apt-get update && ${SUDO_PREFIX}apt-get install -y curl ca-certificates python3.12 python3.12-venv"
    else
      PREREQ_CMD="${SUDO_PREFIX}apt-get update && ${SUDO_PREFIX}apt-get install -y curl ca-certificates"
    fi
    CAN_RUN_PREREQ="$HAS_ROOT_OR_SUDO"
  elif command -v dnf >/dev/null 2>&1; then
    PREREQ_CMD="${SUDO_PREFIX}dnf install -y curl ca-certificates python3.12"
    CAN_RUN_PREREQ="$HAS_ROOT_OR_SUDO"
  elif command -v yum >/dev/null 2>&1; then
    PREREQ_CMD="${SUDO_PREFIX}yum install -y curl ca-certificates python3.12"
    CAN_RUN_PREREQ="$HAS_ROOT_OR_SUDO"
  elif command -v pacman >/dev/null 2>&1; then
    PREREQ_CMD="${SUDO_PREFIX}pacman -Sy --noconfirm curl ca-certificates python"
    CAN_RUN_PREREQ="$HAS_ROOT_OR_SUDO"
  elif command -v apk >/dev/null 2>&1; then
    PREREQ_CMD="${SUDO_PREFIX}apk add --no-cache curl ca-certificates python3"
    CAN_RUN_PREREQ="$HAS_ROOT_OR_SUDO"
  elif command -v brew >/dev/null 2>&1; then
    PREREQ_CMD="brew install python@3.12"
    CAN_RUN_PREREQ=1
  fi
}

resolve_python_or_uv() {
  SELECTED_PY=""
  USE_UV=0
  UV_BIN=""

  if [ -n "$PYTHON_ARG" ]; then
    if [ ! -x "$PYTHON_ARG" ] && ! command -v "$PYTHON_ARG" >/dev/null 2>&1; then
      err "Specified Python interpreter not found: $PYTHON_ARG"
      exit 1
    fi
    if ! python_is_312_plus "$PYTHON_ARG"; then
      err "Python 3.12+ is required (got: $("$PYTHON_ARG" --version 2>&1))"
      exit 1
    fi
    SELECTED_PY="$PYTHON_ARG"
  else
    for candidate in python3.13 python3.12 python3; do
      if command -v "$candidate" >/dev/null 2>&1; then
        cand_path="$(command -v "$candidate")"
        if python_is_312_plus "$cand_path" && python_has_venv_and_pip "$cand_path"; then
          SELECTED_PY="$cand_path"
          break
        fi
      fi
    done
  fi

  if [ -n "$SELECTED_PY" ]; then
    if ! python_has_venv_and_pip "$SELECTED_PY"; then
      warn "Selected Python lacks venv/ensurepip; falling back to uv..."
      SELECTED_PY=""
    fi
  fi

  if [ -n "$SELECTED_PY" ]; then
    return 0
  fi

  if UV_BIN="$(bootstrap_uv)"; then
    USE_UV=1
    return 0
  fi
  return 1
}

print_logo
if [ "$USE_COLOR" -ne 1 ]; then
  printf "Vauxr installer\n"
fi

if ! resolve_python_or_uv; then
  detect_prereq_cmd
  err "Python 3.12+ (with venv) is required, and uv could not be bootstrapped."
  if [ -n "$PREREQ_CMD" ]; then
    printf "\nInstall the required prerequisites with:\n  %s%s%s\n" "$C_CYAN" "$PREREQ_CMD" "$C_RESET" >&2
    if [ "$CAN_RUN_PREREQ" -eq 1 ] && [ -t 1 ] && [ -r /dev/tty ] && [ -z "${VAUXR_NONINTERACTIVE:-}" ]; then
      printf "\nRun this command now? [y/N] " >/dev/tty
      read -r REPLY </dev/tty || REPLY=""
      case "$REPLY" in
        y|Y|yes|YES)
          info "Running: $PREREQ_CMD"
          if sh -c "$PREREQ_CMD" && resolve_python_or_uv; then
            ok "Prerequisites installed."
          else
            err "Could not complete prerequisite setup. Please run the command above and re-run install.sh."
            exit 1
          fi
          ;;
        *)
          exit 1
          ;;
      esac
    else
      exit 1
    fi
  else
    printf "Install Python 3.12+ or curl/wget + uv (https://docs.astral.sh/uv/) and re-run this installer.\n" >&2
    exit 1
  fi
fi

# --- Create isolated venv and install ---
mkdir -p "$VAUXR_ROOT" "$BIN_DIR"

if [ "$USE_UV" -eq 1 ]; then
  info "Creating Python 3.12 virtual environment at $VENV_DIR via uv..."
  "$UV_BIN" venv --python 3.12 --clear "$VENV_DIR" >/dev/null
  info "Installing $INSTALL_SPEC..."
  "$UV_BIN" pip install --python "$VENV_DIR/bin/python" --upgrade "$INSTALL_SPEC"
else
  info "Creating virtual environment at $VENV_DIR using $SELECTED_PY..."
  "$SELECTED_PY" -m venv --clear "$VENV_DIR"
  info "Installing $INSTALL_SPEC..."
  "$VENV_DIR/bin/python" -m pip install --upgrade --quiet pip
  "$VENV_DIR/bin/python" -m pip install --upgrade "$INSTALL_SPEC"
fi

ln -sf "$VENV_DIR/bin/vauxr" "$BIN_LINK"
ok "Installed vauxr to $BIN_LINK"

# --- PATH configuration ---
PATH_UPDATED_FILE=""
case ":$PATH:" in
  *":$BIN_DIR:"*)
    ;;
  *)
    if [ "$MODIFY_PATH" -eq 1 ]; then
      SHELL_NAME="$(basename "${SHELL:-sh}")"
      case "$SHELL_NAME" in
        zsh)
          RC_FILE="$HOME/.zshrc"
          ;;
        bash)
          if [ "$(uname -s)" = "Darwin" ] && [ ! -f "$HOME/.bashrc" ] && [ -f "$HOME/.bash_profile" ]; then
            RC_FILE="$HOME/.bash_profile"
          else
            RC_FILE="$HOME/.bashrc"
          fi
          ;;
        *)
          RC_FILE="$HOME/.profile"
          ;;
      esac
      if [ ! -f "$RC_FILE" ] || ! grep -Fq ".local/bin" "$RC_FILE" 2>/dev/null; then
        printf "\n# Added by Vauxr installer\nexport PATH=\"\$HOME/.local/bin:\$PATH\"\n" >> "$RC_FILE"
        PATH_UPDATED_FILE="$RC_FILE"
      fi
    fi
    ;;
esac

if [ -n "$PATH_UPDATED_FILE" ]; then
  ok "Updated $PATH_UPDATED_FILE to add $BIN_DIR to PATH."
  printf "  For your current shell, run: %sexport PATH=\"\$HOME/.local/bin:\$PATH\"%s (or %ssource %s%s)\n" "$C_CYAN" "$C_RESET" "$C_CYAN" "$PATH_UPDATED_FILE" "$C_RESET"
else
  case ":$PATH:" in
    *":$BIN_DIR:"*) ;;
    *)
      warn "$BIN_DIR is not in your PATH."
      printf "  Run: %sexport PATH=\"\$HOME/.local/bin:\$PATH\"%s\n" "$C_CYAN" "$C_RESET"
      ;;
  esac
fi

# --- Optional auto-start ---
if [ "$AUTO_START" -eq 1 ]; then
  info "Starting Vauxr..."
  "$BIN_LINK" up
else
  printf "\n%sInstalled!%s Run %svauxr up%s to start Vauxr.\n" "$C_GREEN$C_BOLD" "$C_RESET" "$C_CYAN$C_BOLD" "$C_RESET"
fi
