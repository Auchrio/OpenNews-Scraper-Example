FROM python:3.12-slim-bookworm

ENV DEBIAN_FRONTEND=noninteractive \
    LANG=C.UTF-8 \
    LC_ALL=C.UTF-8 \
    PYTHONUNBUFFERED=1 \
    CHROME_EXECUTABLE=/usr/bin/chromium \
    CHROMEDRIVER_PATH=/opt/chromedriver/chromedriver

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        chromium \
        chromium-driver \
        cron \
        fonts-dejavu-core \
        fonts-liberation \
        tini \
        tzdata \
    && mkdir -p /opt/chromedriver \
    && cp /usr/bin/chromedriver /opt/chromedriver/chromedriver \
    && chmod 0755 /opt/chromedriver/chromedriver \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY . .
RUN mkdir -p /app/output.temp /app/output.final

VOLUME ["/app/output.final"]

ENTRYPOINT ["/usr/bin/tini", "--", "/bin/sh", "/app/docker-entrypoint.sh"]
CMD ["python", "main.py"]
