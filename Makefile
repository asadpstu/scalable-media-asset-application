.PHONY: rolling help env up down reset logs test test-unit test-down lint typecheck audit frontend-check openapi load-smoke load-test load-capacity load-ladder e2e package validate reconcile

TEST_COMPOSE := docker compose -f docker-compose.test.yml

help:  ## List targets
	@grep -E '^[a-z-]+:.*##' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-16s %s\n", $$1, $$2}'

env:  ## Create .env from the example (once)
	@test -f .env || cp .env.example .env

up: env  ## Build and start the full local stack
	docker compose up --build -d
	@echo "Console http://localhost:3000  API http://localhost:8000/docs  Grafana http://localhost:3001"

rolling:  ## Zero-downtime rebuild of the API replicas, one at a time (Compose recreates all at once)
	docker compose build backend-1
	@for r in backend-1 backend-2 backend-3; do \
		echo "==> $$r"; docker compose up -d --no-deps --no-build --force-recreate --wait $$r || exit 1; \
	done

down:  ## Stop the stack
	docker compose down --remove-orphans

reset: env  ## Destroy volumes and rebuild
	docker compose down -v --remove-orphans
	docker compose up --build -d

logs:  ## Follow logs
	docker compose logs --tail=200 -f

test:  ## Unit + integration tests against real PostgreSQL/Redis/MinIO
	$(TEST_COMPOSE) up -d --wait test-postgres test-redis test-minio
	$(TEST_COMPOSE) run --rm --build backend-tests pytest -q

test-unit:  ## Fast tests with no external services
	$(TEST_COMPOSE) run --rm --no-deps -e DATABASE_URL=sqlite:////tmp/unit.db backend-tests pytest -q tests/unit

test-down:  ## Remove the test stack
	$(TEST_COMPOSE) down -v --remove-orphans

lint:  ## Ruff (backend) and ESLint/tsc (frontend)
	$(TEST_COMPOSE) run --rm --no-deps backend-tests ruff check app tests
	cd frontend && npm run lint && npm run typecheck

typecheck:  ## mypy on the core layers
	$(TEST_COMPOSE) run --rm --no-deps backend-tests mypy

audit:  ## Dependency vulnerability audit
	$(TEST_COMPOSE) run --rm --no-deps backend-tests pip-audit -r requirements.txt
	cd frontend && npm audit --omit=dev

frontend-check:  ## Frontend unit tests and production build
	cd frontend && npm ci && npm test -- --run && npm run build

openapi:  ## Export the OpenAPI document to docs/openapi.json
	$(TEST_COMPOSE) run --rm --no-deps -T backend-tests sh -c "python -m app.cli export-openapi /tmp/openapi.json >&2 && cat /tmp/openapi.json" > docs/openapi.json

reconcile:  ## Verify lineage closure and tenant usage counters (running stack)
	docker compose exec backend-1 python -m app.cli verify-closure
	docker compose exec backend-1 python -m app.cli reconcile-usage

# k6 joins the Compose network: Docker Desktop's port forwarding adds its own
# latency spikes, which would be measured as the server's.
LOAD_NETWORK ?= scalable-media-asset-server_default

load-smoke:  ## Short k6 smoke against the running stack (needs SMAS_ADMIN_EMAIL/PASSWORD)
	docker run --rm --network $(LOAD_NETWORK) \
		-e BASE_URL=http://api-gateway:80 -e STORAGE_REWRITE=http://localhost:9000=http://minio:9000 \
		-e SMAS_ADMIN_EMAIL="$${SMAS_ADMIN_EMAIL}" -e SMAS_ADMIN_PASSWORD="$${SMAS_ADMIN_PASSWORD}" -e SMAS_ADMIN_TOKEN="$${SMAS_ADMIN_TOKEN:-}" \
		-v "$$(pwd)/tests/load:/scripts:ro" grafana/k6:0.57.0 run /scripts/smoke.js

load-test:  ## Ramp/spike k6 profile (tune START_RPS/BASELINE_RPS/SPIKE_RPS)
	docker run --rm --network $(LOAD_NETWORK) \
		-e BASE_URL=http://api-gateway:80 -e STORAGE_REWRITE=http://localhost:9000=http://minio:9000 \
		-e SMAS_ADMIN_EMAIL="$${SMAS_ADMIN_EMAIL}" -e SMAS_ADMIN_PASSWORD="$${SMAS_ADMIN_PASSWORD}" -e SMAS_ADMIN_TOKEN="$${SMAS_ADMIN_TOKEN:-}" \
		-e START_RPS="$${START_RPS:-50}" -e BASELINE_RPS="$${BASELINE_RPS:-1000}" -e SPIKE_RPS="$${SPIKE_RPS:-10000}" \
		-e WARMUP="$${WARMUP:-2m}" -e RAMP="$${RAMP:-2m}" -e HOLD="$${HOLD:-5m}" \
		-v "$$(pwd)/tests/load:/scripts:ro" grafana/k6:0.57.0 run /scripts/load.js

load-capacity:  ## Closed-loop capacity probe: VUS clients back to back (reuses the load tenants)
	docker run --rm --network $(LOAD_NETWORK) \
		-e BASE_URL=http://api-gateway:80 -e STORAGE_REWRITE=http://localhost:9000=http://minio:9000 \
		-e VUS="$${VUS:-64}" -e DURATION="$${DURATION:-60s}" \
		-v "$$(pwd)/tests/load:/scripts:ro" grafana/k6:0.57.0 run /scripts/capacity.js

load-ladder:  ## Open-model ladder 300 → 1K → 2.5K → 5K → 10K req/s with per-step SLO verdicts (STEPS, STEP_DURATION)
	mkdir -p docs/evidence/ladder
	docker run --rm --network $(LOAD_NETWORK) \
		-e BASE_URL=http://api-gateway:80 -e STORAGE_REWRITE=http://localhost:9000=http://minio:9000 \
		-e STEPS="$${STEPS:-300,1000,2500,5000,10000}" -e STEP_DURATION="$${STEP_DURATION:-60s}" -e STEP_PAUSE="$${STEP_PAUSE:-20s}" \
		-e SUMMARY_PATH=/out/ladder-summary.json \
		-v "$$(pwd)/tests/load:/scripts:ro" -v "$$(pwd)/docs/evidence/ladder:/out" grafana/k6:0.57.0 run /scripts/ladder.js

e2e:  ## Playwright end-to-end suite against the running stack (see e2e/run.sh)
	e2e/run.sh

package:  ## Source ZIP for sharing: git-visible files only, never .env; fails on tokens/keys
	scripts/package-release.sh

validate:  ## Static validation of compose and manifests
	@test -f .env || cp .env.example .env
	docker compose config --quiet
	docker compose -f docker-compose.test.yml config --quiet
