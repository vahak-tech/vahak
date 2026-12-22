#!/usr/bin/env bash
# Interactive, idempotent Linux installer for the Vahak coordinator server.
# Supports Docker Compose or native systemd + Caddy TLS + SQLite/PostgreSQL/Turso.
# Read-only demo mode (--demo / --lock-pairing) is intentionally configured manually afterward;
# see deploy/RUNBOOK.md.
set -euo pipefail

export PATH="/usr/local/bin:${PATH}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
if [[ ! -f "${REPO_ROOT}/pyproject.toml" ]]; then
  REPO_ROOT=""
fi

NON_INTERACTIVE=0
NODE_VERSION="v24.11.1"
MIN_NODE_VERSION="22.23.4"

usage() {
  cat <<'EOF'
Usage: sudo bash deploy/install.sh [--non-interactive] [--help]

Interactive Linux installer for Vahak (Docker Compose or native systemd).

Options:
  --non-interactive   Read configuration from environment variables without prompting.
  -h, --help          Show this help message.

Environment overrides (also used in --non-interactive mode):
  VAHAK_DEPLOY_MODE         docker | systemd (default: docker)
  VAHAK_DOMAIN              Public hostname, e.g. vahak.example.org (required)
  VAHAK_CONFIGURE_CADDY     1 | 0 (default: 1)
  VAHAK_DB_MODE             sqlite | postgres | bundled-postgres | turso (default: sqlite)
  VAHAK_DATABASE_URL        External DB URL (required for postgres and turso modes)
  VAHAK_DATABASE_AUTH_TOKEN Turso / libSQL auth token
  VAHAK_DATABASE_SSL_MODE   PostgreSQL / libSQL SSL mode (e.g. require)
  VAHAK_ADMIN_EMAIL         Initial admin email (required on first setup)
  VAHAK_ADMIN_PASSWORD      Initial admin password (required on first setup)
  VAHAK_GENERATE_PILOT_KEY  1 | 0 (default: 0)
  VAHAK_WIPE_EXISTING       1 | 0 (default: 0; wipe /opt/vahak if already present)
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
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

if [[ "${EUID}" -ne 0 ]]; then
  printf 'This installer must run as root (for example: sudo bash %s).\n' "$0" >&2
  exit 1
fi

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

prompt_value() {
  local var_name="$1"
  local prompt_text="$2"
  local default_val="${3:-}"
  local current="${!var_name:-}"
  if [[ -n "${current}" ]]; then
    return 0
  fi
  if [[ "${NON_INTERACTIVE}" -eq 1 ]]; then
    if [[ -n "${default_val}" ]]; then
      printf -v "${var_name}" '%s' "${default_val}"
      return 0
    fi
    die "Missing required setting ${var_name} in --non-interactive mode."
  fi
  local answer=""
  if [[ -n "${default_val}" ]]; then
    read -r -p "${prompt_text} [${default_val}]: " answer
    answer="${answer:-${default_val}}"
  else
    while [[ -z "${answer}" ]]; do
      read -r -p "${prompt_text}: " answer
    done
  fi
  printf -v "${var_name}" '%s' "${answer}"
}

prompt_secret() {
  local var_name="$1"
  local prompt_text="$2"
  local current="${!var_name:-}"
  if [[ -n "${current}" ]]; then
    return 0
  fi
  if [[ "${NON_INTERACTIVE}" -eq 1 ]]; then
    die "Missing required secret ${var_name} in --non-interactive mode."
  fi
  local first=""
  local second=""
  while true; do
    read -r -s -p "${prompt_text}: " first
    printf '\n'
    if [[ -z "${first}" ]]; then
      warn "Value cannot be empty."
      continue
    fi
    read -r -s -p "Confirm ${prompt_text}: " second
    printf '\n'
    if [[ "${first}" != "${second}" ]]; then
      warn "Inputs did not match; try again."
      continue
    fi
    break
  done
  printf -v "${var_name}" '%s' "${first}"
}

prompt_yes_no() {
  local var_name="$1"
  local prompt_text="$2"
  local default_yn="${3:-n}"
  local current="${!var_name:-}"
  if [[ -n "${current}" ]]; then
    case "${current,,}" in
      1|y|yes|true) printf -v "${var_name}" '%s' "1" ;;
      *) printf -v "${var_name}" '%s' "0" ;;
    esac
    return 0
  fi
  if [[ "${NON_INTERACTIVE}" -eq 1 ]]; then
    case "${default_yn,,}" in
      1|y|yes|true) printf -v "${var_name}" '%s' "1" ;;
      *) printf -v "${var_name}" '%s' "0" ;;
    esac
    return 0
  fi
  local hint="y/N"
  if [[ "${default_yn,,}" == "y" || "${default_yn,,}" == "1" ]]; then
    hint="Y/n"
  fi
  local reply=""
  read -r -p "${prompt_text} [${hint}]: " reply
  reply="${reply:-${default_yn}}"
  case "${reply,,}" in
    y|yes|1) printf -v "${var_name}" '%s' "1" ;;
    *) printf -v "${var_name}" '%s' "0" ;;
  esac
}

detect_pkg_mgr() {
  if command -v apt-get >/dev/null 2>&1; then
    echo "apt"
  elif command -v dnf >/dev/null 2>&1; then
    echo "dnf"
  else
    echo "unknown"
  fi
}

apt_get() {
  DEBIAN_FRONTEND=noninteractive apt-get -o DPkg::Lock::Timeout=120 "$@"
}

ensure_dashboard_built() {
  local repo_dir="$1"
  local static_index="${repo_dir}/src/vahak/dashboard/static/index.html"
  if [[ -f "${static_index}" ]]; then
    return 0
  fi
  [[ -d "${repo_dir}/dashboard" && -f "${repo_dir}/dashboard/package.json" ]] || \
    die "Prebuilt dashboard assets missing at ${static_index} and ${repo_dir}/dashboard was not found."

  info "Building dashboard static assets..."
  local need_node=1
  if command -v node >/dev/null 2>&1 && command -v npm >/dev/null 2>&1; then
    local current_node=""
    current_node="$(node -p 'process.versions.node' 2>/dev/null || true)"
    if [[ -n "${current_node}" && "$(printf '%s\n%s\n' "${MIN_NODE_VERSION}" "${current_node}" | sort -V | head -n1)" == "${MIN_NODE_VERSION}" ]]; then
      need_node=0
    fi
  fi

  local tmp_node=""
  if [[ "${need_node}" -eq 1 ]]; then
    local arch=""
    case "$(uname -m)" in
      x86_64|amd64) arch="x64" ;;
      aarch64|arm64) arch="arm64" ;;
      *) die "Node.js >= 22 is required to build the dashboard on architecture $(uname -m)." ;;
    esac
    if ! command -v xz >/dev/null 2>&1; then
      local mgr
      mgr="$(detect_pkg_mgr)"
      if [[ "${mgr}" == "apt" ]]; then
        apt_get update -qq && apt_get install -y -qq xz-utils curl
      elif [[ "${mgr}" == "dnf" ]]; then
        dnf install -y xz curl
      fi
    fi
    tmp_node="$(mktemp -d)"
    local url="https://nodejs.org/dist/${NODE_VERSION}/node-${NODE_VERSION}-linux-${arch}.tar.xz"
    info "Downloading Node.js ${NODE_VERSION} (${arch}) to build dashboard..."
    curl -fsSL "${url}" | tar -xJf - -C "${tmp_node}" --strip-components=1
    export PATH="${tmp_node}/bin:${PATH}"
  fi

  (
    cd "${repo_dir}/dashboard"
    npm ci
    ASTRO_TELEMETRY_DISABLED=1 npm run build
  )

  if [[ -n "${tmp_node}" ]]; then
    rm -rf "${tmp_node}"
  fi
  [[ -f "${static_index}" ]] || die "Dashboard build finished without ${static_index}."
}

install_caddy_if_needed() {
  if command -v caddy >/dev/null 2>&1; then
    return 0
  fi
  local mgr
  mgr="$(detect_pkg_mgr)"
  info "Installing Caddy..."
  case "${mgr}" in
    apt)
      apt_get update -qq
      apt_get install -y -qq debian-keyring debian-archive-keyring apt-transport-https curl gnupg
      curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' | gpg --dearmor --yes -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
      curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' | tee /etc/apt/sources.list.d/caddy-stable.list >/dev/null
      apt_get update -qq
      apt_get install -y -qq caddy
      ;;
    dnf)
      dnf install -y 'dnf-command(copr)' caddy || {
        dnf copr enable -y @caddy/caddy
        dnf install -y caddy
      }
      ;;
    *)
      die "Unsupported package manager for automatic Caddy install. Install Caddy manually and re-run."
      ;;
  esac
}

configure_caddy() {
  local domain="$1"
  install_caddy_if_needed
  mkdir -p /etc/caddy
  local tmp
  tmp="$(mktemp)"
  if [[ -n "${REPO_ROOT}" && -f "${REPO_ROOT}/deploy/Caddyfile" ]]; then
    sed "s/vahak\.example\.org/${domain}/g" "${REPO_ROOT}/deploy/Caddyfile" >"${tmp}"
  else
    cat >"${tmp}" <<EOF
${domain} {
	encode zstd gzip
	reverse_proxy 127.0.0.1:8000 {
		flush_interval -1
	}
	header {
		Strict-Transport-Security "max-age=31536000"
		-Server
	}
	request_body {
		max_size 21MB
	}
}
EOF
  fi
  install -m 0644 "${tmp}" /etc/caddy/Caddyfile
  rm -f "${tmp}"
  if command -v caddy >/dev/null 2>&1; then
    caddy validate --config /etc/caddy/Caddyfile
  fi
  systemctl enable --now caddy
  systemctl reload caddy || systemctl restart caddy
}

check_healthz() {
  local domain="$1"
  local use_caddy="$2"
  info "Checking local coordinator health (/healthz)..."
  local ok=0
  local i=0
  while [[ "${i}" -lt 30 ]]; do
    if curl -fsS "http://127.0.0.1:8000/healthz" >/dev/null 2>&1; then
      ok=1
      break
    fi
    sleep 1
    i=$((i + 1))
  done
  if [[ "${ok}" -ne 1 ]]; then
    die "Vahak did not respond with 200 on http://127.0.0.1:8000/healthz."
  fi
  printf 'ok  http://127.0.0.1:8000/healthz\n'
  if [[ "${use_caddy}" -eq 1 ]]; then
    if curl -fsSI "https://${domain}/healthz" >/dev/null 2>&1; then
      printf 'ok  https://%s/healthz\n' "${domain}"
    else
      warn "https://${domain}/healthz did not answer yet (verify DNS A/AAAA records and ports 80/443)."
    fi
  fi
}

# --- 1. Gather interactive / env configuration -------------------------------

VAHAK_DEPLOY_MODE="${VAHAK_DEPLOY_MODE:-}"
if [[ -z "${VAHAK_DEPLOY_MODE}" ]]; then
  if [[ "${NON_INTERACTIVE}" -eq 1 ]]; then
    VAHAK_DEPLOY_MODE="docker"
  else
    printf '\nSelect deployment mode:\n'
    printf '  1) Docker Compose (recommended)\n'
    printf '  2) Native systemd service\n'
    read -r -p "Deployment mode [1]: " mode_choice
    case "${mode_choice:-1}" in
      1|docker) VAHAK_DEPLOY_MODE="docker" ;;
      2|systemd) VAHAK_DEPLOY_MODE="systemd" ;;
      *) die "Invalid deployment mode selection: ${mode_choice}" ;;
    esac
  fi
fi
if [[ "${VAHAK_DEPLOY_MODE}" != "docker" && "${VAHAK_DEPLOY_MODE}" != "systemd" ]]; then
  die "VAHAK_DEPLOY_MODE must be 'docker' or 'systemd'."
fi

VAHAK_DOMAIN="${VAHAK_DOMAIN:-}"
prompt_value VAHAK_DOMAIN "Public domain (e.g. vahak.example.org)"
VAHAK_PUBLIC_URL="https://${VAHAK_DOMAIN}"

VAHAK_CONFIGURE_CADDY="${VAHAK_CONFIGURE_CADDY:-}"
prompt_yes_no VAHAK_CONFIGURE_CADDY "Configure Caddy automatic HTTPS at /etc/caddy/Caddyfile?" "y"

VAHAK_DB_MODE="${VAHAK_DB_MODE:-}"
if [[ -z "${VAHAK_DB_MODE}" ]]; then
  if [[ "${NON_INTERACTIVE}" -eq 1 ]]; then
    VAHAK_DB_MODE="sqlite"
  else
    printf '\nSelect database backend:\n'
    printf '  1) Local SQLite (default)\n'
    printf '  2) Managed / External PostgreSQL\n'
    printf '  3) Bundled PostgreSQL (Docker Compose --profile postgres)\n'
    printf '  4) Turso / libSQL remote SQLite\n'
    read -r -p "Database backend [1]: " db_choice
    case "${db_choice:-1}" in
      1|sqlite) VAHAK_DB_MODE="sqlite" ;;
      2|postgres) VAHAK_DB_MODE="postgres" ;;
      3|bundled-postgres) VAHAK_DB_MODE="bundled-postgres" ;;
      4|turso) VAHAK_DB_MODE="turso" ;;
      *) die "Invalid database backend choice: ${db_choice}" ;;
    esac
  fi
fi

if [[ "${VAHAK_DB_MODE}" == "bundled-postgres" && "${VAHAK_DEPLOY_MODE}" != "docker" ]]; then
  die "Bundled PostgreSQL (--profile postgres) requires Docker Compose deployment mode."
fi

VAHAK_DATABASE_URL="${VAHAK_DATABASE_URL:-}"
VAHAK_DATABASE_AUTH_TOKEN="${VAHAK_DATABASE_AUTH_TOKEN:-}"
VAHAK_DATABASE_SSL_MODE="${VAHAK_DATABASE_SSL_MODE:-}"
POSTGRES_DB="${POSTGRES_DB:-vahak}"
POSTGRES_USER="${POSTGRES_USER:-vahak}"
POSTGRES_PASSWORD="${POSTGRES_PASSWORD:-}"

case "${VAHAK_DB_MODE}" in
  sqlite)
    VAHAK_DATABASE_URL=""
    ;;
  postgres)
    prompt_value VAHAK_DATABASE_URL "PostgreSQL URL (postgresql://user:pass@host:5432/vahak)"
    prompt_value VAHAK_DATABASE_SSL_MODE "PostgreSQL SSL mode (disable/require/verify-full)" "require"
    ;;
  bundled-postgres)
    if [[ -z "${POSTGRES_PASSWORD}" ]]; then
      POSTGRES_PASSWORD="$(tr -dc 'A-Za-z0-9' </dev/urandom | head -c 24 || true)"
    fi
    VAHAK_DATABASE_URL="postgresql://${POSTGRES_USER}:${POSTGRES_PASSWORD}@postgres:5432/${POSTGRES_DB}"
    VAHAK_DATABASE_SSL_MODE="disable"
    ;;
  turso)
    prompt_value VAHAK_DATABASE_URL "Turso / libSQL URL (libsql://your-db.turso.io)"
    prompt_secret VAHAK_DATABASE_AUTH_TOKEN "Turso auth token"
    ;;
  *)
    die "Unsupported VAHAK_DB_MODE: ${VAHAK_DB_MODE}"
    ;;
esac

VAHAK_ADMIN_EMAIL="${VAHAK_ADMIN_EMAIL:-}"
VAHAK_ADMIN_PASSWORD="${VAHAK_ADMIN_PASSWORD:-}"
prompt_value VAHAK_ADMIN_EMAIL "Admin email"
prompt_secret VAHAK_ADMIN_PASSWORD "Admin password"

VAHAK_GENERATE_PILOT_KEY="${VAHAK_GENERATE_PILOT_KEY:-}"
prompt_yes_no VAHAK_GENERATE_PILOT_KEY "Generate pilot.key on this server? (Say no if signing bundles from your laptop)" "n"

# --- 2. Execute selected deployment path -------------------------------------

ensure_docker() {
  if ! command -v docker >/dev/null 2>&1; then
    local install_docker=""
    prompt_yes_no install_docker "Docker is not installed. Install Docker Engine + Compose plugin now?" "y"
    if [[ "${install_docker}" -ne 1 ]]; then
      die "Docker is required for Docker Compose deployment mode."
    fi
    info "Installing Docker..."
    curl -fsSL https://get.docker.com | sh
    systemctl enable --now docker
  fi
  if ! docker compose version >/dev/null 2>&1; then
    local mgr
    mgr="$(detect_pkg_mgr)"
    if [[ "${mgr}" == "apt" ]]; then
      apt_get update -qq && apt_get install -y -qq docker-compose-plugin
    elif [[ "${mgr}" == "dnf" ]]; then
      dnf install -y docker-compose-plugin
    else
      die "Docker Compose v2 plugin (docker compose) is missing."
    fi
  fi
}

if [[ "${VAHAK_DEPLOY_MODE}" == "docker" ]]; then
  WORK_DIR="${REPO_ROOT:-/opt/vahak}"
  [[ -f "${WORK_DIR}/docker-compose.yml" ]] || die "docker-compose.yml not found in ${WORK_DIR}. Run install.sh from a Vahak repo checkout."

  ensure_docker
  ensure_dashboard_built "${WORK_DIR}"

  info "Writing 0600 ${WORK_DIR}/.env..."
  (
    umask 077
    cat >"${WORK_DIR}/.env" <<EOF
VAHAK_ADMIN_EMAIL=${VAHAK_ADMIN_EMAIL}
VAHAK_ADMIN_PASSWORD=${VAHAK_ADMIN_PASSWORD}
VAHAK_PUBLIC_URL=${VAHAK_PUBLIC_URL}
VAHAK_DATABASE_URL=${VAHAK_DATABASE_URL}
VAHAK_DATABASE_AUTH_TOKEN=${VAHAK_DATABASE_AUTH_TOKEN}
VAHAK_DATABASE_SSL_MODE=${VAHAK_DATABASE_SSL_MODE}
POSTGRES_DB=${POSTGRES_DB}
POSTGRES_USER=${POSTGRES_USER}
POSTGRES_PASSWORD=${POSTGRES_PASSWORD}
EOF
  )
  chmod 0600 "${WORK_DIR}/.env"

  COMPOSE_ARGS=(compose -f "${WORK_DIR}/docker-compose.yml")
  if [[ "${VAHAK_DB_MODE}" == "bundled-postgres" ]]; then
    COMPOSE_ARGS+=(--profile postgres)
    info "Starting bundled PostgreSQL service..."
    docker "${COMPOSE_ARGS[@]}" up -d postgres
    i=0
    until docker "${COMPOSE_ARGS[@]}" exec -T postgres pg_isready -U "${POSTGRES_USER}" -d "${POSTGRES_DB}" >/dev/null 2>&1; do
      i=$((i + 1))
      [[ "${i}" -lt 30 ]] || die "PostgreSQL container did not become healthy in time."
      sleep 1
    done
  fi

  info "Building and starting Vahak container..."
  docker "${COMPOSE_ARGS[@]}" up -d --build vahak

  if [[ "${VAHAK_CONFIGURE_CADDY}" -eq 1 ]]; then
    configure_caddy "${VAHAK_DOMAIN}"
  fi
  check_healthz "${VAHAK_DOMAIN}" "${VAHAK_CONFIGURE_CADDY}"

  # Scrub transient admin password from .env now that initial migration completed.
  sed -i '/^VAHAK_ADMIN_PASSWORD=/d' "${WORK_DIR}/.env"
  unset VAHAK_ADMIN_PASSWORD

  info "Configuring trusted proxies inside container..."
  docker "${COMPOSE_ARGS[@]}" exec -T vahak vahak admin trusted-proxies 127.0.0.1 ::1 172.16.0.0/12 10.0.0.0/8 192.168.0.0/16

  if [[ "${VAHAK_GENERATE_PILOT_KEY}" -eq 1 ]]; then
    info "Generating /data/pilot.key inside container (if missing)..."
    docker "${COMPOSE_ARGS[@]}" exec -T vahak sh -ec 'if [ ! -f /data/pilot.key ]; then vahak keys generate --out /data/pilot.key; else echo "pilot.key already exists; skipping."; fi'
  fi

else
  # Native systemd installation
  info "Setting up vahak system user and directories..."
  if ! id vahak >/dev/null 2>&1; then
    useradd --system --home /var/lib/vahak --create-home --shell /usr/sbin/nologin vahak
  fi
  mkdir -p /var/lib/vahak /etc/vahak
  chown -R vahak:vahak /var/lib/vahak

  if ! command -v uv >/dev/null 2>&1; then
    info "Installing uv..."
    curl -LsSf https://astral.sh/uv/install.sh | env UV_INSTALL_DIR=/usr/local/bin sh
  fi

  PKG_SPEC="vahak[postgres,turso]"
  if [[ -n "${REPO_ROOT}" ]]; then
    ensure_dashboard_built "${REPO_ROOT}"
    PKG_SPEC="${REPO_ROOT}[postgres,turso]"
  fi

  VAHAK_WIPE_EXISTING="${VAHAK_WIPE_EXISTING:-}"
  create_venv=1
  if [[ -d /opt/vahak && -n "$(ls -A /opt/vahak 2>/dev/null || true)" ]]; then
    prompt_yes_no VAHAK_WIPE_EXISTING \
      "Existing installation found in /opt/vahak. Wipe existing environment and reinstall? (keeps /var/lib/vahak data)" \
      "n"
    if [[ "${VAHAK_WIPE_EXISTING}" -eq 1 ]]; then
      info "Stopping service (if running) and wiping /opt/vahak..."
      systemctl stop vahak >/dev/null 2>&1 || true
      rm -rf /opt/vahak
    elif [[ -f /opt/vahak/pyvenv.cfg && -x /opt/vahak/bin/python ]]; then
      create_venv=0
    else
      die "/opt/vahak already exists and is not a valid virtual environment. Re-run and choose to wipe /opt/vahak, or remove /opt/vahak manually."
    fi
  fi

  info "Installing ${PKG_SPEC} into /opt/vahak..."
  if [[ "${create_venv}" -eq 1 ]]; then
    mkdir -p /opt/vahak
    uv venv --python "$(command -v python3)" /opt/vahak
  fi
  if [[ -n "${REPO_ROOT}" ]]; then
    uv pip install --upgrade --reinstall-package vahak --python /opt/vahak/bin/python "${PKG_SPEC}"
  else
    uv pip install --upgrade --python /opt/vahak/bin/python "${PKG_SPEC}"
  fi

  info "Installing /usr/local/bin/vahak wrapper (auto-loads /etc/vahak/vahak.env and runs as vahak)..."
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

  info "Writing 0640 /etc/vahak/vahak.env (root:vahak, without plaintext passwords)..."
  chown root:vahak /etc/vahak
  chmod 0755 /etc/vahak
  (
    umask 027
    cat >/etc/vahak/vahak.env <<EOF
VAHAK_DATA_DIR=/var/lib/vahak
VAHAK_PUBLIC_URL=${VAHAK_PUBLIC_URL}
VAHAK_DATABASE_URL=${VAHAK_DATABASE_URL}
VAHAK_DATABASE_AUTH_TOKEN=${VAHAK_DATABASE_AUTH_TOKEN}
VAHAK_DATABASE_SSL_MODE=${VAHAK_DATABASE_SSL_MODE}
EOF
  )
  chown root:vahak /etc/vahak/vahak.env
  chmod 0640 /etc/vahak/vahak.env

  info "Running database migrations and initial admin setup..."
  VAHAK_ADMIN_EMAIL="${VAHAK_ADMIN_EMAIL}" \
    VAHAK_ADMIN_PASSWORD="${VAHAK_ADMIN_PASSWORD}" \
    /usr/local/bin/vahak migrate
  unset VAHAK_ADMIN_PASSWORD

  info "Configuring trusted proxies (127.0.0.1 ::1)..."
  /usr/local/bin/vahak admin trusted-proxies 127.0.0.1 ::1

  if [[ "${VAHAK_GENERATE_PILOT_KEY}" -eq 1 ]]; then
    if [[ ! -f /var/lib/vahak/pilot.key ]]; then
      info "Generating /var/lib/vahak/pilot.key..."
      /usr/local/bin/vahak keys generate --out /var/lib/vahak/pilot.key
    else
      printf '/var/lib/vahak/pilot.key already exists; skipping.\n'
    fi
  fi

  info "Installing systemd unit files..."
  SERVICE_TMP="$(mktemp)"
  if [[ -n "${REPO_ROOT}" && -f "${REPO_ROOT}/deploy/vahak.service" ]]; then
    awk -v pub="Environment=VAHAK_PUBLIC_URL=${VAHAK_PUBLIC_URL}" \
        -v envf="EnvironmentFile=/etc/vahak/vahak.env" '
      /^Environment=VAHAK_PUBLIC_URL=/ { print pub; print envf; next }
      { print }
    ' "${REPO_ROOT}/deploy/vahak.service" >"${SERVICE_TMP}"
  else
    cat >"${SERVICE_TMP}" <<EOF
[Unit]
Description=Vahak server
After=network-online.target
Wants=network-online.target

[Service]
User=vahak
Group=vahak
WorkingDirectory=/var/lib/vahak
Environment=VAHAK_DATA_DIR=/var/lib/vahak
Environment=VAHAK_PUBLIC_URL=${VAHAK_PUBLIC_URL}
EnvironmentFile=/etc/vahak/vahak.env
ExecStartPre=/opt/vahak/bin/vahak migrate
ExecStart=/opt/vahak/bin/vahak serve --host 127.0.0.1 --port 8000
Restart=on-failure
RestartSec=3

NoNewPrivileges=true
ProtectSystem=strict
ReadWritePaths=/var/lib/vahak
ProtectHome=true
PrivateTmp=true
PrivateDevices=true
ProtectKernelTunables=true
ProtectControlGroups=true
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX
RestrictNamespaces=true
LockPersonality=true
MemoryDenyWriteExecute=true
SystemCallFilter=@system-service

[Install]
WantedBy=multi-user.target
EOF
  fi
  install -m 0644 "${SERVICE_TMP}" /etc/systemd/system/vahak.service
  rm -f "${SERVICE_TMP}"

  if [[ -n "${REPO_ROOT}" ]]; then
    mkdir -p /opt/vahak/deploy
    if [[ -f "${REPO_ROOT}/deploy/upgrade.sh" ]]; then
      install -m 0755 "${REPO_ROOT}/deploy/upgrade.sh" /opt/vahak/deploy/upgrade.sh
      ln -sf /opt/vahak/deploy/upgrade.sh /usr/local/bin/vahak-upgrade
    fi
    if [[ -f "${REPO_ROOT}/deploy/uninstall.sh" ]]; then
      install -m 0755 "${REPO_ROOT}/deploy/uninstall.sh" /opt/vahak/deploy/uninstall.sh
      ln -sf /opt/vahak/deploy/uninstall.sh /usr/local/bin/vahak-uninstall
    fi
    if [[ "${VAHAK_DB_MODE}" == "sqlite" ]]; then
      mkdir -p /var/backups/vahak
      chown vahak:vahak /var/backups/vahak
      install -m 0755 "${REPO_ROOT}/deploy/backup.sh" /opt/vahak/deploy/backup.sh
      install -m 0644 "${REPO_ROOT}/deploy/vahak-backup.service" /etc/systemd/system/vahak-backup.service
      install -m 0644 "${REPO_ROOT}/deploy/vahak-backup.timer" /etc/systemd/system/vahak-backup.timer
    fi
  fi

  systemctl daemon-reload
  systemctl enable --now vahak
  systemctl restart vahak
  if [[ "${VAHAK_DB_MODE}" == "sqlite" && -f /etc/systemd/system/vahak-backup.timer ]]; then
    systemctl enable --now vahak-backup.timer
  fi

  if [[ "${VAHAK_CONFIGURE_CADDY}" -eq 1 ]]; then
    configure_caddy "${VAHAK_DOMAIN}"
  fi
  check_healthz "${VAHAK_DOMAIN}" "${VAHAK_CONFIGURE_CADDY}"
fi

info "Vahak installation complete."
printf 'Dashboard URL: %s\n' "${VAHAK_PUBLIC_URL}"
if [[ "${VAHAK_DEPLOY_MODE}" == "systemd" ]]; then
  printf 'Useful commands:\n'
  printf '  sudo vahak status           # inspect instance, keys, devices, and license\n'
  printf '  sudo vahak pairing create   # generate a worker pairing code\n'
  printf '  sudo vahak-upgrade          # safely back up and upgrade Vahak\n'
  printf '  sudo vahak-uninstall        # cleanly remove Vahak (keeps data unless --purge-data)\n'
fi
printf 'Note: To configure public read-only demo mode manually later, see deploy/RUNBOOK.md.\n'
