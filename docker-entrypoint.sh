#!/bin/sh
set -eu

if [ -n "${TZ:-}" ] && [ -f "/usr/share/zoneinfo/${TZ}" ]; then
    ln -sf "/usr/share/zoneinfo/${TZ}" /etc/localtime
    echo "${TZ}" > /etc/timezone
fi

if [ -n "${SCRAPE_SCHEDULE:-}" ]; then
    cat > /etc/cron.d/opennews-scraper <<EOF
SHELL=/bin/sh
PATH=/usr/local/bin:/usr/bin:/bin
CHROME_EXECUTABLE=${CHROME_EXECUTABLE:-/usr/bin/chromium}
CHROMEDRIVER_PATH=${CHROMEDRIVER_PATH:-/opt/chromedriver/chromedriver}
LANG=C.UTF-8
LC_ALL=C.UTF-8
PYTHONUNBUFFERED=1
${SCRAPE_SCHEDULE} root cd /app && python main.py >> /proc/1/fd/1 2>&1
EOF
    chmod 0644 /etc/cron.d/opennews-scraper
    echo "Scheduled scrape enabled: ${SCRAPE_SCHEDULE} (timezone: ${TZ:-UTC})"
    exec cron -f
fi

exec "$@"
