#!/usr/bin/env bash
# Sets up the OpenNews scraper and the OpenNews-Toolkit host in ~/OpenNews.
#
# What it does:
#   1. Clones (or updates) OpenNews-Scraper-Example and OpenNews-Toolkit.
#   2. Picks a random unused 5-digit port for onkit (proxy mode: plaintext is
#      read from the scraped source, every response is encrypted on the wire).
#   3. Generates an encryption passphrase, reused on later runs.
#   4. Writes ~/OpenNews/docker-compose.yml and ~/OpenNews/.env, then builds
#      and starts both services.
#
# Re-running the script keeps the chosen port, passphrase, and scraped stories.
# Override the install location with OPENNEW_HOME=/some/dir.
set -euo pipefail

SCRAPER_REPO_URL="${SCRAPER_REPO_URL:-https://github.com/Auchrio/OpenNews-Scraper-Example.git}"
TOOLKIT_REPO_URL="${TOOLKIT_REPO_URL:-https://github.com/Auchrio/OpenNews-Toolkit.git}"
OPENNEW_HOME="${OPENNEW_HOME:-$HOME/OpenNews}"
PORT_MIN=10000
PORT_MAX=65535

info() { printf '==> %s\n' "$*"; }
warn() { printf 'warning: %s\n' "$*" >&2; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }

[ -n "${HOME:-}" ] || die "HOME is not set."

command -v git >/dev/null 2>&1 || die "git is required. Install it and run this script again."
command -v docker >/dev/null 2>&1 || die "docker is required. Install Docker Engine and run this script again."
docker compose version >/dev/null 2>&1 || die "'docker compose' is not available. Install the Docker Compose plugin."
docker info >/dev/null 2>&1 || die "Cannot reach the Docker daemon. Is it running, and can this user use docker (docker group)?"

clone_or_update() {
    local url="$1" dest="$2" name="$3"
    if [ -d "$dest/.git" ]; then
        info "Updating $name in $dest"
        if ! git -C "$dest" pull --ff-only --quiet; then
            warn "Could not fast-forward $name; using the existing checkout."
        fi
    elif [ -e "$dest" ]; then
        warn "$dest exists but is not a git checkout; using it as-is."
    else
        info "Cloning $name into $dest"
        git clone --quiet --depth 1 "$url" "$dest"
    fi
}

# Reads a value from an existing .env file, stripping optional surrounding quotes.
env_get() {
    local key="$1" file="$2" value
    [ -f "$file" ] || return 0
    value="$(sed -n "s/^${key}=//p" "$file" | tail -n 1)"
    value="${value%\'}"
    value="${value#\'}"
    value="${value%\"}"
    value="${value#\"}"
    printf '%s' "$value"
}

# The scraper's main.py decides where it writes (historically "output.final",
# now "output"), so mirror whatever the cloned checkout uses.
detect_output_dir() {
    local main_py="$1/main.py" dir=""
    if [ -f "$main_py" ]; then
        dir="$(sed -n 's/^OUTPUT_DIR[[:space:]]*=[[:space:]]*ROOT[[:space:]]*\/[[:space:]]*"\([^"]*\)".*/\1/p' "$main_py" | tail -n 1)"
    fi
    printf '%s' "${dir:-output}"
}

port_in_use() {
    local port="$1"
    if command -v ss >/dev/null 2>&1; then
        if ss -Hltn "sport = :${port}" 2>/dev/null | grep . >/dev/null; then
            return 0
        fi
    fi
    if docker ps --format '{{.Ports}}' 2>/dev/null | grep ":${port}->" >/dev/null; then
        return 0
    fi
    return 1
}

pick_port() {
    local span=$((PORT_MAX - PORT_MIN + 1)) port
    for _ in $(seq 1 200); do
        port=$(( (RANDOM * 32768 + RANDOM) % span + PORT_MIN ))
        if ! port_in_use "$port"; then
            printf '%s' "$port"
            return 0
        fi
    done
    return 1
}

generate_key() {
    if command -v openssl >/dev/null 2>&1; then
        openssl rand -hex 32
    else
        od -An -N32 -tx1 /dev/urandom | tr -d ' \n'
    fi
}

mkdir -p "$OPENNEW_HOME"
ENV_FILE="$OPENNEW_HOME/.env"
COMPOSE_FILE="$OPENNEW_HOME/docker-compose.yml"

clone_or_update "$SCRAPER_REPO_URL" "$OPENNEW_HOME/scraper" "scraper"
clone_or_update "$TOOLKIT_REPO_URL" "$OPENNEW_HOME/toolkit" "toolkit"

OUTPUT_DIR_NAME="$(detect_output_dir "$OPENNEW_HOME/scraper")"
PREVIOUS_OUTPUT_DIR_NAME="$(env_get SCRAPER_OUTPUT_DIR "$ENV_FILE")"
if [ -n "$PREVIOUS_OUTPUT_DIR_NAME" ] && [ "$PREVIOUS_OUTPUT_DIR_NAME" != "$OUTPUT_DIR_NAME" ] && [ -d "$OPENNEW_HOME/$PREVIOUS_OUTPUT_DIR_NAME" ]; then
    if [ -e "$OPENNEW_HOME/$OUTPUT_DIR_NAME" ]; then
        warn "Scraper now writes to $OPENNEW_HOME/$OUTPUT_DIR_NAME, but the previous directory $OPENNEW_HOME/$PREVIOUS_OUTPUT_DIR_NAME still exists. Merge them manually if needed."
    else
        info "Renaming output directory $PREVIOUS_OUTPUT_DIR_NAME -> $OUTPUT_DIR_NAME to match the scraper"
        mv "$OPENNEW_HOME/$PREVIOUS_OUTPUT_DIR_NAME" "$OPENNEW_HOME/$OUTPUT_DIR_NAME"
    fi
fi
mkdir -p "$OPENNEW_HOME/$OUTPUT_DIR_NAME"

ONKIT_PORT="$(env_get ONKIT_PORT "$ENV_FILE")"
if [ -z "$ONKIT_PORT" ]; then
    ONKIT_PORT="$(pick_port)" || die "Could not find a free port between $PORT_MIN and $PORT_MAX."
    info "Selected random hosting port: $ONKIT_PORT"
else
    info "Keeping existing hosting port: $ONKIT_PORT"
fi

OPENNEWS_SOURCE_KEY="$(env_get OPENNEWS_SOURCE_KEY "$ENV_FILE")"
if [ -z "$OPENNEWS_SOURCE_KEY" ]; then
    OPENNEWS_SOURCE_KEY="$(generate_key)"
    info "Generated a new passphrase for onkit proxy mode"
fi

SCRAPE_SCHEDULE="$(env_get SCRAPE_SCHEDULE "$ENV_FILE")"
SCRAPE_SCHEDULE="${SCRAPE_SCHEDULE:-0 6 * * *}"
SCRAPE_TIMEZONE="$(env_get TZ "$ENV_FILE")"
SCRAPE_TIMEZONE="${SCRAPE_TIMEZONE:-UTC}"

( umask 077
  {
    printf '# Generated by setup-opennews.sh. Re-running the script preserves ONKIT_PORT and OPENNEWS_SOURCE_KEY.\n'
    printf 'ONKIT_PORT=%s\n' "$ONKIT_PORT"
    printf "SCRAPER_OUTPUT_DIR='%s'\n" "$OUTPUT_DIR_NAME"
    printf "SCRAPE_SCHEDULE='%s'\n" "$SCRAPE_SCHEDULE"
    printf "TZ='%s'\n" "$SCRAPE_TIMEZONE"
    printf "OPENNEWS_SOURCE_KEY='%s'\n" "$OPENNEWS_SOURCE_KEY"
  } > "$ENV_FILE"
)
chmod 600 "$ENV_FILE"

cat > "$COMPOSE_FILE" <<'EOF'
# Generated by setup-opennews.sh. Shared settings live in the .env file next to this file.
services:
  scraper:
    build: ./scraper
    image: opennews-scraper:latest
    restart: unless-stopped
    environment:
      SCRAPE_SCHEDULE: "${SCRAPE_SCHEDULE:-0 6 * * *}"
      TZ: "${TZ:-UTC}"
    volumes:
      - ./${SCRAPER_OUTPUT_DIR}:/app/${SCRAPER_OUTPUT_DIR}

  onkit:
    build: ./toolkit
    image: opennews-toolkit:latest
    restart: unless-stopped
    command:
      - serve
      - /source
      - --mode
      - proxy
      - --addr
      - ":8080"
      - --encrypt-manifest
      - --key-env
      - OPENNEWS_SOURCE_KEY
    environment:
      OPENNEWS_SOURCE_KEY: "${OPENNEWS_SOURCE_KEY}"
    volumes:
      - ./${SCRAPER_OUTPUT_DIR}:/source:ro
    ports:
      - "${ONKIT_PORT}:8080"
EOF

cd "$OPENNEW_HOME"
info "Validating compose configuration"
docker compose config --quiet
info "Building images (the first build can take a few minutes)"
docker compose build

# onkit refuses to start until the source has a manifest.json, so fill it in
# with a one-off scrape before starting the services.
MANIFEST_PATH="$OPENNEW_HOME/$OUTPUT_DIR_NAME/manifest.json"
if [ ! -f "$MANIFEST_PATH" ]; then
    info "Running the first scrape so onkit has a manifest to serve (this can take a few minutes)"
    if ! docker compose run --rm -e SCRAPE_SCHEDULE= scraper; then
        warn "The first scrape did not finish cleanly. Check the output above; onkit needs manifest.json to start."
    fi
fi

ONKIT_STARTED=0
if [ -f "$MANIFEST_PATH" ]; then
    info "Starting services"
    docker compose up -d
    ONKIT_STARTED=1
else
    warn "Starting the scraper only for now. Once a scrape has written $MANIFEST_PATH, run: cd $OPENNEW_HOME && docker compose up -d"
    docker compose up -d scraper
fi

if [ "$ONKIT_STARTED" -eq 1 ] && command -v curl >/dev/null 2>&1; then
    info "Waiting for onkit to respond on port $ONKIT_PORT"
    for _ in $(seq 1 30); do
        if curl -s -o /dev/null --max-time 2 "http://127.0.0.1:${ONKIT_PORT}/manifest.json"; then
            break
        fi
        sleep 1
    done
fi

host_ip="$( (hostname -I 2>/dev/null || true) | awk '{print $1}')"
host_ip="${host_ip:-<server-ip>}"

cat <<EOF

OpenNews is set up in $OPENNEW_HOME

  Scraper repository : $OPENNEW_HOME/scraper
  Toolkit repository : $OPENNEW_HOME/toolkit
  Scraped source     : $OPENNEW_HOME/$OUTPUT_DIR_NAME
  Settings           : $ENV_FILE
  Manifest URL       : http://${host_ip}:${ONKIT_PORT}/manifest.json
  Hosting port       : ${ONKIT_PORT} (all interfaces)
  Encryption key     : ${OPENNEWS_SOURCE_KEY}

The scraper runs on the schedule '${SCRAPE_SCHEDULE}' (timezone ${SCRAPE_TIMEZONE})
and onkit serves its output in proxy mode, so the reader needs the encryption
key above to decrypt the source.

Useful commands:
  cd $OPENNEW_HOME
  docker compose logs -f                                  # follow logs
  docker compose run --rm -e SCRAPE_SCHEDULE= scraper     # run one scrape now
  docker compose up -d --force-recreate                   # restart after editing .env
  docker compose down                                     # stop everything
EOF
