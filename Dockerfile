# linux/amd64. Use the verified offline wheel set from the Linux release.
ARG PYTHON_IMAGE=python:3.12.16-slim-bookworm
FROM ${PYTHON_IMAGE} AS dependencies
WORKDIR /build
COPY requirements.txt ./
COPY dist/watchtower-linux-x86_64.tar.gz dist/watchtower-linux-x86_64.tar.gz.sha256 ./
RUN set -eu; \
    sha256sum -c watchtower-linux-x86_64.tar.gz.sha256; \
    tar -xzf watchtower-linux-x86_64.tar.gz --strip-components=1 watchtower-linux-x86_64/wheels; \
    python -m pip install --isolated --disable-pip-version-check --no-index --no-cache-dir \
      --find-links=/build/wheels --only-binary=:all: --no-deps --no-compile \
      --ignore-installed --prefix=/install -r requirements.txt

FROM ${PYTHON_IMAGE}
LABEL org.opencontainers.image.title="Watchtower monitoring platform" \
      org.opencontainers.image.source="https://github.com/Ekko9/watchtower"
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONUTF8=1 HOME=/tmp \
    WATCH_SQLITE=/data/watchtower.sqlite3 DISABLE_GA=true DISABLE_SENTRY=true
COPY --from=dependencies /install/ /usr/local/
RUN groupadd -g 10001 watchtower && \
    useradd --no-log-init -u 10001 -g 10001 -M -d /tmp -s /usr/sbin/nologin watchtower && \
    install -d -m 0700 -o 10001 -g 10001 /data
WORKDIR /app
COPY watchtower/ ./watchtower/
USER 10001:10001
RUN python -I -B -c "from httprunner import HttpRunner; import fastapi, requests, pymysql, uvicorn, yaml"
VOLUME ["/data"]
EXPOSE 8080
HEALTHCHECK --interval=15s --timeout=8s --start-period=10s --retries=4 \
    CMD ["python", "-I", "-B", "-c", "import json,sys,urllib.request as u; r=u.build_opener(u.ProxyHandler({})).open('http://127.0.0.1:8080/api/health',timeout=6); sys.exit(json.load(r).get('status') != 'UP')"]
CMD ["python", "-m", "uvicorn", "watchtower.main:app", "--host", "0.0.0.0", "--port", "8080", "--workers", "1", "--no-proxy-headers", "--no-access-log"]
