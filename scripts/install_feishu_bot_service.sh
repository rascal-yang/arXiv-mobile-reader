#!/usr/bin/env bash
set -Eeuo pipefail

SERVICE_NAME="${SERVICE_NAME:-arxiv-feishu-bot}"
START_SERVICE=1
ENABLE_LINGER=1

usage() {
  cat <<'USAGE'
Usage: scripts/install_feishu_bot_service.sh [options]

Install and start the Feishu bot as a user-level systemd service.

Options:
  --no-start             Install and enable the service, but do not start/restart it.
  --no-linger            Do not run loginctl enable-linger.
  --service-name NAME    Override the systemd service name.
  -h, --help             Show this help.

Environment:
  SERVICE_NAME           Service name, default: arxiv-feishu-bot.
  VENV_PYTHON            Python executable, default: <repo>/.venv/bin/python.
  SERVICE_EXTRA_PATH     Extra PATH prefix for the service process.

Examples:
  bash scripts/install_feishu_bot_service.sh
  VENV_PYTHON=/opt/arxiv-reader/.venv/bin/python bash scripts/install_feishu_bot_service.sh
USAGE
}

log() {
  printf '[feishu-bot-service] %s\n' "$*"
}

die() {
  printf '[feishu-bot-service] ERROR: %s\n' "$*" >&2
  exit 1
}

need_cmd() {
  command -v "$1" >/dev/null 2>&1 || die "Missing required command: $1"
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --no-start)
      START_SERVICE=0
      shift
      ;;
    --no-linger)
      ENABLE_LINGER=0
      shift
      ;;
    --service-name)
      [[ $# -ge 2 ]] || die "--service-name requires a value"
      SERVICE_NAME="$2"
      shift 2
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      die "Unknown argument: $1"
      ;;
  esac
done

if [[ "$(id -u)" -eq 0 ]]; then
  die "Do not run this script with sudo/root. Run it as the target user."
fi

need_cmd systemctl
need_cmd install
need_cmd mktemp

SERVICE_NAME="${SERVICE_NAME%.service}"
UNIT_NAME="${SERVICE_NAME}.service"
USER_NAME="$(id -un)"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
REPO_DIR="$(cd "${SCRIPT_DIR}/.." && pwd -P)"

VENV_PYTHON="${VENV_PYTHON:-${REPO_DIR}/.venv/bin/python}"
if [[ "${VENV_PYTHON}" != /* ]]; then
  VENV_PYTHON="${REPO_DIR}/${VENV_PYTHON}"
fi

[[ -x "${VENV_PYTHON}" ]] || die "Python executable not found: ${VENV_PYTHON}. Create the venv and install dependencies first."

if [[ ! -f "${REPO_DIR}/.env" ]]; then
  log "WARN: ${REPO_DIR}/.env does not exist. The service may fail until app credentials are configured."
fi

SERVICE_PATH=""
append_path() {
  local dir="$1"
  [[ -n "${dir}" && -d "${dir}" ]] || return 0
  case ":${SERVICE_PATH}:" in
    *":${dir}:"*) ;;
    *)
      if [[ -z "${SERVICE_PATH}" ]]; then
        SERVICE_PATH="${dir}"
      else
        SERVICE_PATH="${SERVICE_PATH}:${dir}"
      fi
      ;;
  esac
}

if [[ -n "${SERVICE_EXTRA_PATH:-}" ]]; then
  SERVICE_PATH="${SERVICE_EXTRA_PATH}"
fi

if command -v npx >/dev/null 2>&1; then
  append_path "$(dirname "$(command -v npx)")"
else
  log "WARN: npx was not found in the current shell. Cloudflare Pages deploy may fail unless SERVICE_EXTRA_PATH includes Node.js bin."
fi

append_path "${REPO_DIR}/.venv/bin"

if command -v python3 >/dev/null 2>&1; then
  append_path "$(dirname "$(command -v python3)")"
fi

append_path "/usr/local/bin"
append_path "/usr/bin"
append_path "/bin"

SYSTEMD_USER_DIR="${XDG_CONFIG_HOME:-${HOME}/.config}/systemd/user"
SERVICE_FILE="${SYSTEMD_USER_DIR}/${UNIT_NAME}"
mkdir -p "${SYSTEMD_USER_DIR}"

TMP_FILE="$(mktemp)"
trap 'rm -f "${TMP_FILE}"' EXIT

cat > "${TMP_FILE}" <<SERVICE
[Unit]
Description=arxiv-mobile-reader Feishu bot
Wants=network-online.target
After=network-online.target

[Service]
Type=simple
WorkingDirectory=${REPO_DIR}
ExecStart=${VENV_PYTHON} -m src.feishu_bot
Restart=always
RestartSec=5
Environment=PYTHONUNBUFFERED=1
Environment=PATH=${SERVICE_PATH}

[Install]
WantedBy=default.target
SERVICE

install -m 0644 "${TMP_FILE}" "${SERVICE_FILE}"
log "Installed ${SERVICE_FILE}"

if [[ "${ENABLE_LINGER}" -eq 1 ]]; then
  if command -v loginctl >/dev/null 2>&1; then
    if loginctl enable-linger "${USER_NAME}"; then
      log "Enabled linger for ${USER_NAME}"
    else
      log "WARN: could not enable linger automatically."
      log "Run this once with admin privileges if SSH disconnects should not stop the service:"
      log "  sudo loginctl enable-linger ${USER_NAME}"
    fi
  else
    log "WARN: loginctl not found; linger was not configured."
  fi
fi

systemctl_user() {
  if ! systemctl --user "$@"; then
    die "systemctl --user $* failed. Make sure a user systemd session is available."
  fi
}

systemctl_user daemon-reload
systemctl_user enable "${UNIT_NAME}"

if [[ "${START_SERVICE}" -eq 1 ]]; then
  systemctl_user restart "${UNIT_NAME}"
  SERVICE_STATE="$(systemctl --user is-active "${UNIT_NAME}" 2>/dev/null || true)"
  log "Service state: ${SERVICE_STATE}"
else
  log "Service installed and enabled, but not started because --no-start was set."
fi

if command -v loginctl >/dev/null 2>&1; then
  loginctl show-user "${USER_NAME}" -p Linger 2>/dev/null || true
fi

log "Useful commands:"
log "  systemctl --user status ${UNIT_NAME}"
log "  journalctl --user -u ${UNIT_NAME} -f"
log "  systemctl --user restart ${UNIT_NAME}"
log "  systemctl --user stop ${UNIT_NAME}"
