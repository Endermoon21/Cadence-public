# The Cadence image: serve, the web UI and the scheduled jobs all run from this one image (see compose.yaml).
# The code is baked in, so a new server needs nothing but Docker: `deploy/install.sh` builds and starts it.
FROM python:3.12-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg sqlite3 tzdata \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /src
COPY pyproject.toml ./
COPY cadence ./cadence
RUN pip install --no-cache-dir '.[web]' && rm -rf /src/build

COPY deploy/docker/scheduler.sh /usr/local/bin/cadence-scheduler
RUN chmod 755 /usr/local/bin/cadence-scheduler

# Containers run as an unprivileged uid:gid chosen in compose.yaml, so HOME must be writable by anyone.
ENV HOME=/tmp \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    CADENCE_DB=/data/cadence.db \
    CADENCE_LIBRARY=/library \
    CADENCE_STAGING=/staging
WORKDIR /data
CMD ["python", "-m", "cadence", "--help"]
