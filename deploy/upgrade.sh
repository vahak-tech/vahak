#!/usr/bin/env bash
# Idempotent upgrade script for Vahak (systemd + PyPI/repo or Docker Compose).
set -euo pipefail

export PATH="/usr/local/bin:${PATH}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
if [[ ! -f "${REPO_ROOT}/pyproject.toml" ]]; then
  REPO_ROOT=""
fi

DEPLOY_MODE=""
FROM_REPO=""
PKG_VERSION=""
SKIP_BACKUP=0
NON_INTERACTIVE=0

usage() {
  cat <<'EOF'
Usage: sudo bash deploy/upgrade.sh [options]

Safely upgrade an existing Vahak coordinator installation (systemd or Docker Compose).

Options:
  --mode docker|systemd   Force deployment mode (auto-detected by default).
  --from-repo PATH        Upgrade from a local Vahak git checkout instead of PyPI.
  --version VER           Pin PyPI version to install (e.g. 0.3.4).
  --skip-backup           Skip the pre-upgrade SQLite backup on systemd hosts.
  --non-interactive       Do not prompt for confirmation.
  -h, --help              Show this help message.
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --mode)
      DEPLOY_MODE="$2"
      shift 2
      ;;
    --from-repo)
      FROM_REPO="$2"
      shift 2
      ;;
    --version)
      PKG_VERSION="$2"
      shift 2
      ;;
    --skip-backup)
      SKIP_BACKUP=1
      shift
      ;;
    --non-interactive)
      NON_INTERACTIVE=1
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

warn() {
  printf 'WARNING: %s\n' "$*" >&2
}

die() {
  printf 'ERROR: %s\n' "$*" >&2
  exit 1
}

if [[ "${EUID}" -ne 0 ]]; then
  die "Run as root (e.g. sudo bash $0)."
fi

if [[ -z "${DEPLOY_MODE}" ]]; then
  if [[ -f /etc/systemd/system/vahak.service || -d /opt/vahak ]]; then
    DEPLOY_MODE="systemd"
  elif [[ -n "${REPO_ROOT}" && -f "${REPO_ROOT}/docker-compose.yml" ]]; then
    DEPLOY_MODE="docker"
  elif [[ -f "./docker-compose.yml" ]]; then
    DEPLOY_MODE="docker"
  else
    die "Could not detect Vahak installation. Pass --mode systemd or --mode docker."
  fi
fi

check_healthz() {
  info "Checking local coordinator health (/healthz)..."
  local i=0
  while [[ "${i}" -lt 30 ]]; do
    if curl -fsS "http://127.0.0.1:8000/healthz" >/dev/null 2>&1; then
      printf 'ok  http://127.0.0.1:8000/healthz\n'
      return 0
    fi
    sleep 1
    i=$((i + 1))
  done
  die "Vahak did not respond with 200 on http://127.0.0.1:8000/healthz after upgrade."
}

if [[ "${DEPLOY_MODE}" == "docker" ]]; then
  WORK_DIR="${FROM_REPO:-${REPO_ROOT:-$(pwd)}}"
  [[ -f "${WORK_DIR}/docker-compose.yml" ]] || die "docker-compose.yml not found in ${WORK_DIR}."

  COMPOSE_ARGS=(compose -f "${WORK_DIR}/docker-compose.yml")
  if grep -q "VAHAK_DATABASE_URL=postgresql://.*@postgres:" "${WORK_DIR}/.env" 2>/dev/null; then
    COMPOSE_ARGS+=(--profile postgres)
  fi

  info "Upgrading Docker Compose deployment in ${WORK_DIR}..."
  if [[ -d "${WORK_DIR}/dashboard" && -f "${WORK_DIR}/dashboard/package.json" && -x "$(command -v npm || true)" ]]; then
    (
      cd "${WORK_DIR}/dashboard"
      npm ci
      ASTRO_TELEMETRY_DISABLED=1 npm run build
    )
  fi
  docker "${COMPOSE_ARGS[@]}" up -d --build vahak
  check_healthz
  info "Docker upgrade complete."
  docker "${COMPOSE_ARGS[@]}" exec -T vahak vahak --version || true
  exit 0
fi

# Native systemd upgrade
[[ -x /opt/vahak/bin/python ]] || die "/opt/vahak virtualenv not found."

OLD_VER="$(/opt/vahak/bin/vahak --version 2>/dev/null || echo 'unknown')"
info "Current version: ${OLD_VER}"

if [[ "${SKIP_BACKUP}" -ne 1 && -f /var/lib/vahak/vahak.db && -x /opt/vahak/deploy/backup.sh ]]; then
  info "Taking pre-upgrade SQLite backup..."
  if id vahak >/dev/null 2>&1 && command -v runuser >/dev/null 2>&1; then
    runuser -u vahak -- /opt/vahak/deploy/backup.sh
  else
    /opt/vahak/deploy/backup.sh
  fi
fi

PKG_SPEC="vahak[postgres,turso]"
REINSTALL_LOCAL=0
if [[ -n "${FROM_REPO}" ]]; then
  [[ -f "${FROM_REPO}/pyproject.toml" ]] || die "No pyproject.toml in ${FROM_REPO}."
  PKG_SPEC="${FROM_REPO}[postgres,turso]"
  REINSTALL_LOCAL=1
elif [[ -n "${PKG_VERSION}" ]]; then
  PKG_SPEC="vahak[postgres,turso]==${PKG_VERSION}"
elif [[ -n "${REPO_ROOT}" && -z "${PKG_VERSION}" && "${NON_INTERACTIVE}" -eq 0 ]]; then
  read -r -p "Upgrade from PyPI (1) or local repo ${REPO_ROOT} (2)? [1]: " src_choice
  if [[ "${src_choice:-1}" == "2" ]]; then
    PKG_SPEC="${REPO_ROOT}[postgres,turso]"
    REINSTALL_LOCAL=1
  fi
fi

info "Stopping vahak service..."
systemctl stop vahak || true

info "Upgrading ${PKG_SPEC} in /opt/vahak..."
if command -v uv >/dev/null 2>&1; then
  if [[ "${REINSTALL_LOCAL}" -eq 1 ]]; then
    uv pip install --upgrade --reinstall-package vahak --python /opt/vahak/bin/python "${PKG_SPEC}"
  else
    uv pip install --upgrade --python /opt/vahak/bin/python "${PKG_SPEC}"
  fi
else
  /opt/vahak/bin/pip install --upgrade --force-reinstall --no-deps "${PKG_SPEC}" >/dev/null 2>&1 || true
  /opt/vahak/bin/pip install --upgrade "${PKG_SPEC}"
fi

if [[ -f /etc/vahak/vahak.env ]]; then
  chown root:vahak /etc/vahak
  chmod 0755 /etc/vahak
  chown root:vahak /etc/vahak/vahak.env
  chmod 0640 /etc/vahak/vahak.env
fi

if [[ -L /usr/local/bin/vahak || ! -e /usr/local/bin/vahak ]] || ! grep -q "VAHAK_ENV_FILE" /usr/local/bin/vahak 2>/dev/null; then
  info "Installing /usr/local/bin/vahak wrapper (auto-loads /etc/vahak/vahak.env and runs as vahak)..."
  rm -f /usr/local/bin/vahak
  cat >/usr/local/bin/vahak <<'EOF'
#!/usr/bin/env bash
set -euo pipefail

ENV_FILE="${VAHAK_ENV_FILE:-/etc/vahak/vahak.env}"
VAHAK_BIN="/opt/vahak/bin/vahak"

if [[ -z "${VAHAK_DATA_DIR:-}" && -f "${ENV_FILE}" ]]; then
  if [[ ! -r "${ENV_FILE}" ]]; then
    printf 'Vahak is installed as a system service (/var/lib/vahak).\n' >&2
    printf 'Run with: sudo vahak %s\n' "$*" >&2
    printf '(Or set VAHAK_DATA_DIR=./my-data for a separate local instance.)\n' >&2
    exit 1
  fi
  while IFS='=' read -r k v; do
    [[ -z "${k}" || "${k}" == \#* ]] && continue
    if [[ -z "${!k+x}" ]]; then
      export "${k}=${v}"
    fi
  done < "${ENV_FILE}"
fi

if [[ "${EUID}" -eq 0 ]] && id vahak >/dev/null 2>&1 && [[ "${VAHAK_DATA_DIR:-/var/lib/vahak}" == "/var/lib/vahak" ]]; then
  export HOME="/var/lib/vahak"
  if command -v runuser >/dev/null 2>&1; then
    exec runuser -u vahak -- "${VAHAK_BIN}" "$@"
  fi
  exec sudo -E -u vahak "${VAHAK_BIN}" "$@"
fi

exec "${VAHAK_BIN}" "$@"
EOF
  chmod 0755 /usr/local/bin/vahak
fi

if [[ -n "${REPO_ROOT}" && -f "${REPO_ROOT}/deploy/backup.sh" ]]; then
  mkdir -p /opt/vahak/deploy
  install -m 0755 "${REPO_ROOT}/deploy/backup.sh" /opt/vahak/deploy/backup.sh
  install -m 0755 "${REPO_ROOT}/deploy/upgrade.sh" /opt/vahak/deploy/upgrade.sh
  install -m 0755 "${REPO_ROOT}/deploy/uninstall.sh" /opt/vahak/deploy/uninstall.sh
  ln -sf /opt/vahak/deploy/upgrade.sh /usr/local/bin/vahak-upgrade
  ln -sf /opt/vahak/deploy/uninstall.sh /usr/local/bin/vahak-uninstall
fi

info "Running database migrations as vahak user..."
/usr/local/bin/vahak migrate

info "Starting vahak service..."
systemctl daemon-reload
systemctl start vahak
check_healthz

NEW_VER="$(/opt/vahak/bin/vahak --version 2>/dev/null || echo 'unknown')"
info "Upgrade complete: ${OLD_VER} -> ${NEW_VER}"
