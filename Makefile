COMPOSE := docker compose -f ../brighter-compose/docker-compose.yml
export COMPOSE_PROFILES := e2e
export OTEL_SDK_DISABLED := true
export STRIPE_API_BASE := http://stripe-mock:12111
# Pin webhook signing secrets so the stack and the offline stripe_hooks signer
# agree (shell env overrides any brighter-compose/.env). Must match config.py.
export STRIPE_WEBHOOK_SECRET := whsec_e2e
export STRIPE_CONNECT_WEBHOOK_SECRET := whsec_e2e_connect
# Deliver verification email via SMTP → mailpit (not Resend) so the suite can
# read the token. ASCII from-address avoids SMTPUTF8/IDNA handling for mailpit.
export EMAIL_TRANSPORT := smtp
export DEFAULT_FROM_EMAIL := Brighter <noreply@brighter.bg>
# Disable users-ms rate limiting: the whole suite shares one Traefik-sourced IP
# bucket, so per-minute registration caps would otherwise throttle parallel runs.
export SLOWAPI_NO_LIMITS := 1
E2E_ADMIN_USER ?= e2e_admin
E2E_ADMIN_PASS ?= Adm1nSecret!
export E2E_ADMIN_USER
export E2E_ADMIN_PASS

# Isolate e2e onto its OWN database on the shared Postgres instance, so runs
# never seed into / wipe your local development `brighter` DB. All compose
# services inherit this DB_URL (Make env overrides brighter-compose/.env).
E2E_DB := brighter_e2e
export DB_URL := postgres://brighter:brighter@db:5432/$(E2E_DB)
# The Bulgarian FTS config is per-database (init-bulgarian-fts.sql only runs
# against the default `brighter` DB on first cluster init), so a new e2e DB
# must have it created explicitly or properties-ms inserts fail.
FTS_INIT := ../brighter-postgres/init-bulgarian-fts.sql

.PHONY: up seed seed-admin test e2e dispatch watch lint typecheck clean-e2e-db

# GitHub repo + default service ref for the remote (manual) e2e workflow.
GH_REPO := BrighterProject/brighter-e2e
REF ?= dev

up:
	$(COMPOSE) up -d --wait db
	$(COMPOSE) exec -T db sh -c 'until pg_isready -U brighter -q; do sleep 1; done'
	@if ! $(COMPOSE) exec -T db psql -U brighter -d brighter -tAc \
	  "SELECT 1 FROM pg_database WHERE datname='$(E2E_DB)'" | grep -q 1; then \
	  echo "Creating isolated e2e database '$(E2E_DB)' + Bulgarian FTS config..."; \
	  $(COMPOSE) exec -T db psql -U brighter -d brighter -c "CREATE DATABASE $(E2E_DB)"; \
	  $(COMPOSE) exec -T db psql -U brighter -d $(E2E_DB) < $(FTS_INIT); \
	fi
	$(COMPOSE) up -d --wait

seed-admin:
	$(COMPOSE) exec -T -e E2E_ADMIN_USER -e E2E_ADMIN_PASS users-ms uv run python - < scripts/seed_admin.py

seed: seed-admin
	$(COMPOSE) exec -T payments-ms uv run python scripts/seed_subscription_plans.py

test:
	uv run pytest -n auto

# Full local run: boot, seed, then test. CI splits these into separate steps
# (make up / make seed / make test) for per-phase failure attribution.
e2e: up seed test

# Trigger the remote (GitHub Actions) e2e suite, which is manual-only.
# Default tests services at dev; override with: make dispatch REF=main
dispatch:
	gh workflow run e2e.yml --repo $(GH_REPO) -f service_ref=$(REF)
	@echo "Dispatched e2e (service_ref=$(REF)). Follow it with: make watch"

# Stream the most recent e2e run to completion.
watch:
	gh run watch --repo $(GH_REPO) --exit-status \
	  $$(gh run list --repo $(GH_REPO) --workflow e2e.yml --limit 1 --json databaseId --jq '.[0].databaseId')

lint:
	uv run ruff check . && uv run ruff format --check .

typecheck:
	uvx ty check e2e conftest.py

clean-e2e-db:
	# Reset ONLY the isolated e2e database — never the dev `brighter` volume.
	$(COMPOSE) exec -T db psql -U brighter -d brighter -c "DROP DATABASE IF EXISTS $(E2E_DB) WITH (FORCE)"
	$(COMPOSE) exec -T db psql -U brighter -d brighter -c "CREATE DATABASE $(E2E_DB)"
	$(COMPOSE) exec -T db psql -U brighter -d $(E2E_DB) < $(FTS_INIT)
	# Recreate schema in the fresh DB by restarting the services that own tables.
	$(COMPOSE) restart users-ms properties-ms bookings-ms payments-ms notifications-ms
