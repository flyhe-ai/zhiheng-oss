FROM node:22-bookworm-slim AS frontend
WORKDIR /ui
COPY knowledge_platform/frontend/package.json knowledge_platform/frontend/package-lock.json ./
RUN npm ci --include=dev --no-audit --no-fund
COPY knowledge_platform/frontend/ ./
RUN npm run build && test -s dist/index.html && test -s dist/assets/workspace-appearance-v2.js

# Build native extensions with the full Python toolchain, outside the runtime.
FROM python:3.12-bookworm AS dependencies
COPY knowledge_platform/requirements.lock knowledge_platform/requirements-ossie.in /tmp/
RUN python -m venv /opt/venv \
    && /opt/venv/bin/python -m pip install --no-cache-dir -r /tmp/requirements.lock -r /tmp/requirements-ossie.in \
    && /opt/venv/bin/python -m pip check

FROM python:3.12-slim-bookworm AS runtime
ENV PATH="/opt/venv/bin:${PATH}" \
    PYTHONPATH="/app/knowledge_platform/backend:/app" \
    PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONUTF8=1 \
    HOME=/var/lib/zhiheng ZHOSS_HOME=/var/lib/zhiheng/data ZHOSS_INSTANCE=docker ZHOSS_MODE=demo
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates git libstdc++6 libgomp1 \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 zhiheng \
    && useradd --uid 10001 --gid 10001 --home-dir "$HOME" --no-create-home --shell /usr/sbin/nologin zhiheng \
    && install -d -m 0700 -o 10001 -g 10001 "$HOME" "$ZHOSS_HOME"
COPY --from=dependencies /opt/venv /opt/venv
WORKDIR /app
COPY CONTEXT.md glossary.yaml ./
COPY examples/demo/ ./examples/demo/
COPY semantic_layer/ ./semantic_layer/
COPY semantic_platform/ ./semantic_platform/
COPY knowledge_platform/backend/kgsp/ ./knowledge_platform/backend/kgsp/
COPY knowledge_platform/contracts/ ./knowledge_platform/contracts/
COPY knowledge_platform/evaluation/golden/ ./knowledge_platform/evaluation/golden/
COPY knowledge_platform/integrations/ ./knowledge_platform/integrations/
COPY knowledge_platform/ontology/ ./knowledge_platform/ontology/
COPY --from=frontend /ui/dist/ ./knowledge_platform/frontend/dist/
USER 10001:10001
# Fail the build if runtime imports or the bundled demo cannot initialize.
RUN --network=none python -c "from tempfile import TemporaryDirectory; from kgsp.app import create_app; d=TemporaryDirectory(); create_app(home=d.name, run_workers=False); d.cleanup()"
EXPOSE 8627
CMD ["python", "-m", "uvicorn", "kgsp.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8627", "--workers", "1", "--no-proxy-headers", "--no-access-log"]
