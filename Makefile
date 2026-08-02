.PHONY: up down reset logs test security load-test validate openapi

up:
	docker compose up --build

down:
	docker compose down --remove-orphans

reset:
	docker compose down -v --remove-orphans
	docker compose up --build

logs:
	docker compose logs --tail=200 -f

test:
	docker compose run --rm backend-1 pytest -q


load-test:
	docker run --rm \
		-e BASE_URL=http://host.docker.internal:8000 \
		-e SMAS_ADMIN_EMAIL="$${SMAS_ADMIN_EMAIL}" \
		-e SMAS_ADMIN_PASSWORD="$${SMAS_ADMIN_PASSWORD}" \
		-e START_RPS="$${START_RPS:-50}" \
		-e BASELINE_RPS="$${BASELINE_RPS:-1000}" \
		-e SPIKE_RPS="$${SPIKE_RPS:-10000}" \
		-e WARMUP="$${WARMUP:-2m}" \
		-e RAMP="$${RAMP:-2m}" \
		-e HOLD="$${HOLD:-5m}" \
		-v "$$(pwd)/tests/load:/scripts:ro" grafana/k6 run /scripts/smoke.js

validate:
	docker compose config --quiet
	python -m compileall -q backend/app backend/tests
