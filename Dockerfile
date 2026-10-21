# FlowWatch — forecasts, dashboard and alerting in one container.
#
# Build from THIS working directory, not a fresh clone: it needs two things
# git deliberately does not carry —
#   runtime_bundle/   the ~170 MB model + stages the API serves from
#                     (python3 scripts/27_export_runtime_bundle.py runtime_bundle)
#   web/public/geo/   derived map layers (scripts/19), ~67 MB
# See docs/deploy.md.

# ── dashboard ──────────────────────────────────────────────────────
FROM node:22-slim AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci --legacy-peer-deps --no-audit --no-fund
COPY web/public ./public
COPY web/src ./src
# Same-origin API under /app/ — must match BUILD_ENV in scripts/48, which
# reads the stamp and would otherwise refuse the build as stale.
ENV REACT_APP_API_URL="" PUBLIC_URL=/app GENERATE_SOURCEMAP=false CI=false
RUN npm run build \
 && printf '{"REACT_APP_API_URL": "", "PUBLIC_URL": "/app"}' > build/.flowwatch_build.json

# ── service ────────────────────────────────────────────────────────
FROM python:3.13-slim
# libgomp: xgboost's OpenMP runtime
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /srv
COPY requirements.txt constraints.txt ./
RUN pip install --no-cache-dir -r requirements.txt -c constraints.txt
COPY scripts/ scripts/
COPY --from=web /web/build web/build
COPY runtime_bundle/ /bundle/

ENV PORT=8080 PYTHONUNBUFFERED=1
EXPOSE 8080
# /bundle/var holds alert state and the audit log; mount a volume there on a
# host that restarts containers, or every restart re-alerts open episodes once.
HEALTHCHECK --interval=60s --timeout=10s --start-period=180s \
  CMD python3 -c "import urllib.request,json,sys; sys.exit(0 if json.load(urllib.request.urlopen('http://127.0.0.1:8080/health',timeout=8)).get('model_loaded') else 1)"
CMD ["python3", "-u", "scripts/48_serve.py", "--bundle", "/bundle"]
