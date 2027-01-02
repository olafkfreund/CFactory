# CFactory task runner. Run `just` for the list.
# All recipes assume you're inside the Nix dev shell (`nix develop` / direnv).

set shell := ["bash", "-uc"]

_default:
    @just --list

# Create apps/backend/.venv and install backend + test deps (uses the flake fn).
bootstrap:
    bash -lc 'source <(declare -f bootstrap-venv 2>/dev/null); bootstrap-venv' || \
    uv venv apps/backend/.venv --python python3.15 && \
    uv pip install --python apps/backend/.venv/bin/python --require-hashes -r apps/backend/requirements.lock && \
    uv pip install --python apps/backend/.venv/bin/python -r tests/requirements-test.txt

# Renew apps/backend/requirements.lock after a change in requirements.txt; `just lock -U` takes the newest versions, `just lock -P <package>` one of them.
lock *ARGS:
    uv pip compile -q --universal --python-version 3.15 --generate-hashes --custom-compile-command "just lock" {{ARGS}} \
        apps/backend/requirements.txt -o apps/backend/requirements.lock

# Run the backend API (port from CFACTORY_BACKEND_PORT, default 3111).
run:
    PYTHONPATH=apps/backend apps/backend/.venv/bin/python apps/backend/run.py

# Run the backend test suite.
test *ARGS:
    PYTHONPATH=apps/backend apps/backend/.venv/bin/pytest -v {{ARGS}}

# Install frontend dependencies.
ui-install:
    cd apps/frontend-web && npm install

# Run the cockpit dev server (port 3110, proxies /api + /health to 3111).
ui:
    cd apps/frontend-web && npm run dev

# Type-check + production build of the cockpit.
ui-build:
    cd apps/frontend-web && npm run build

# Apply database migrations (uses CFACTORY_DATABASE_URL, else local SQLite).
db-upgrade:
    cd apps/backend && .venv/bin/alembic upgrade head

# Autogenerate a new migration: just db-revision "message".
db-revision MSG:
    cd apps/backend && .venv/bin/alembic revision --autogenerate -m "{{MSG}}"

# ── Containers & Kubernetes ──────────────────────────────────────────────

# Image registry/tag (override: just REGISTRY=myrepo TAG=v1 image-all).
REGISTRY := "ghcr.io/dataseeek"
TAG := "dev"

# Build the backend image (Dockerfile, includes claude-agent-sdk via pip).
image-backend:
    docker build -t {{REGISTRY}}/cfactory:{{TAG}} -f Dockerfile .

# Build the cockpit (frontend) image (nginx serving the Vite bundle).
image-frontend:
    docker build -t {{REGISTRY}}/cfactory-frontend:{{TAG}} apps/frontend-web

# Build both images.
image-all: image-backend image-frontend

# Render the Helm chart (ingress on) for review.
helm-template *ARGS:
    helm template cfactory charts/cfactory --set ingress.enabled=true {{ARGS}}

# Lint the Helm chart.
helm-lint:
    helm lint charts/cfactory

# Install/upgrade into the current kube-context (set image tags + ingress host).
helm-install NAMESPACE="cfactory":
    helm upgrade --install cfactory charts/cfactory \
      --namespace {{NAMESPACE}} --create-namespace \
      --set image.tag={{TAG}} --set frontend.image.tag={{TAG}}

# Format Nix files.
fmt:
    nix fmt

# Lint Nix files.
lint:
    statix check . && deadnix .
