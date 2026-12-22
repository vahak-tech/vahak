#!/usr/bin/env bash
# Safe, clean uninstall script for Vahak coordinator (systemd or Docker Compose).
set -euo pipefail

export PATH="/usr/local/bin:${PATH}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
if [[ ! -f "${REPO_ROOT}/pyproject.toml" ]]; then
  REPO_ROOT=""
fi

DEPLOY_MODE=""
PURGE_DATA=0
REMOVE_CADDY=0
YES=0

usage() {
  cat <<'EOF'
Usage: sudo bash deploy/uninstall.sh [options]

Uninstall the Vahak coordinator service and binaries cleanly.
By default, database, secrets, and backups are preserved unless --purge-data is specified.

Options:
  --mode docker|systemd   Force deployment mode (auto-detected by default).
  --purge-data            Delete data (/var/lib/vahak, /etc/vahak, /var/backups/vahak, Docker volumes).
  --remove-caddy          Remove /etc/caddy/Caddyfile if configured for Vahak.
  -y, --yes               Skip confirmation prompts.
  -h, --help              Show this help message.
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --mode)
      DEPLOY_MODE="$2"
      shift 2
      ;;
    --purge-data)
      PURGE_DATA=1
      shift
      ;;
    --remove-caddy)
      REMOVE_CADDY=1
      shift
      ;;
    -y|--yes)
      YES=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      printf 'Unknown argument: %s\n' "$1" >&2
      usage >&2
      exit 1
      ;;
  esac
done

info() {
  printf '\n==> %s\n' "$*"
}

die() {
  printf 'ERROR: %s\n' "$*" >&2
  exit 1
}

if [[ "${EUID}" -ne 0 ]]; then
  die "Run as root (e.g. sudo bash $0)."
fi

if [[ -z "${DEPLOY_MODE}" ]]; then
  if [[ -f /etc/systemd/system/vahak.service || -d /opt/vahak || -d /var/lib/vahak || -d /etc/vahak ]]; then
    DEPLOY_MODE="systemd"
  elif [[ -n "${REPO_ROOT}" && -f "${REPO_ROOT}/docker-compose.yml" ]]; then
    DEPLOY_MODE="docker"
  elif [[ -f "./docker-compose.yml" ]]; then
    DEPLOY_MODE="docker"
  else
    die "Could not detect a Vahak installation. Pass --mode systemd or --mode docker."
  fi
fi

if [[ "${YES}" -ne 1 ]]; then
  read -r -p "Uninstall Vahak (${DEPLOY_MODE} mode)? [y/N]: " confirm
  case "${confirm,,}" in
    y|yes) ;;
    *) printf 'Cancelled.\n'; exit 0 ;;
  esac
  if [[ "${PURGE_DATA}" -ne 1 ]]; then
    read -r -p "Also delete all data, database, secret.key, and backups? [y/N]: " purge_confirm
    case "${purge_confirm,,}" in
      y|yes) PURGE_DATA=1 ;;
      *) PURGE_DATA=0 ;;
    esac
  fi
fi

if [[ "${DEPLOY_MODE}" == "docker" ]]; then
  WORK_DIR="${REPO_ROOT:-$(pwd)}"
  [[ -f "${WORK_DIR}/docker-compose.yml" ]] || die "docker-compose.yml not found in ${WORK_DIR}."
  COMPOSE_ARGS=(compose -f "${WORK_DIR}/docker-compose.yml" --profile postgres)
  if [[ "${PURGE_DATA}" -eq 1 ]]; then
    info "Stopping containers and removing Docker volumes..."
    docker "${COMPOSE_ARGS[@]}" down -v
    rm -f "${WORK_DIR}/.env"
  else
    info "Stopping containers (keeping Docker volumes and .env)..."
    docker "${COMPOSE_ARGS[@]}" down
  fi
  info "Docker uninstall complete."
  exit 0
fi

info "Stopping and disabling systemd units..."
systemctl disable --now vahak vahak-backup.timer vahak-backup.service >/dev/null 2>&1 || true
rm -f /etc/systemd/system/vahak.service \
      /etc/systemd/system/vahak-backup.service \
      /etc/systemd/system/vahak-backup.timer
systemctl daemon-reload

info "Removing /opt/vahak and CLI wrappers..."
rm -rf /opt/vahak
rm -f /usr/local/bin/vahak /usr/local/bin/vahak-upgrade /usr/local/bin/vahak-uninstall

if [[ "${REMOVE_CADDY}" -eq 1 && -f /etc/caddy/Caddyfile ]]; then
  info "Removing /etc/caddy/Caddyfile and reloading Caddy..."
  rm -f /etc/caddy/Caddyfile
  systemctl reload caddy >/dev/null 2>&1 || true
fi

if [[ "${PURGE_DATA}" -eq 1 ]]; then
  info "Purging /etc/vahak, /var/lib/vahak, /var/backups/vahak, and vahak user..."
  rm -rf /etc/vahak /var/lib/vahak /var/backups/vahak
  if id vahak >/dev/null 2>&1; then
    userdel vahak >/dev/null 2>&1 || true
  fi
  info "Vahak completely uninstalled (including all data)."
else
  info "Vahak binaries and service removed."
  printf 'Preserved data in /var/lib/vahak, config in /etc/vahak, and backups in /var/backups/vahak.\n'
  printf 'Re-run with --purge-data to delete them.\n'
fi
