FROM python:3.15-slim AS build
WORKDIR /src
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install --no-cache-dir build && python -m build --wheel --outdir /dist

FROM python:3.15-slim
LABEL org.opencontainers.image.title="cron-heartbeat" \
      org.opencontainers.image.description="Self-hosted dead man's switch for cron jobs" \
      org.opencontainers.image.licenses="MIT" \
      org.opencontainers.image.source="https://github.com/saizul/cron-heartbeat"
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    CRON_HEARTBEAT_HOST=0.0.0.0 \
    CRON_HEARTBEAT_PORT=8000 \
    CRON_HEARTBEAT_DB=/data/cron-heartbeat.db
COPY --from=build /dist/*.whl /tmp/
RUN pip install --no-cache-dir /tmp/*.whl && rm /tmp/*.whl \
    && useradd --system --uid 10001 --home-dir /data hb \
    && mkdir -p /data && chown hb /data
USER hb
VOLUME ["/data"]
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=4).status == 200 else 1)"
ENTRYPOINT ["cron-heartbeat"]
CMD ["serve"]
