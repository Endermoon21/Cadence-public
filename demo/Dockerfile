# The public demo: the real web UI over a made-up library. Build from the repository root (see demo/compose.yaml).
FROM python:3.12-slim

WORKDIR /src
COPY pyproject.toml ./
COPY cadence ./cadence
RUN pip install --no-cache-dir '.[web]' pillow && rm -rf /src/build /src/*.egg-info
COPY demo ./demo

ENV HOME=/tmp \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1
USER 65534:65534
EXPOSE 8484
HEALTHCHECK --interval=60s --timeout=5s \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8484/healthz', timeout=4)"]
# everything it writes goes under /tmp, so the rest of the container can be read-only
CMD ["python", "-m", "demo", "--host", "0.0.0.0", "--port", "8484", "--data", "/tmp/demo"]
