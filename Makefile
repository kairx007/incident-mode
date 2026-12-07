.PHONY: up down check validate render secrets test demo

# Keeps whichever services are currently in Incident Mode.
# The controller (another user) writes the rendered config, hence the chmod.
render:
	python3 controller/app/alloy.py render
	chmod a+rwx alloy/rendered

up: render secrets
	COMPOSE_ENV_FILES=.env,.env.local docker compose up -d --build --wait --wait-timeout 300

# Random credentials, generated once into a git-ignored file.
secrets: .env.local

.env.local:
	umask 077; for name in GRAFANA_ADMIN_PASSWORD WEBHOOK_SECRET OVERRIDE_TOKEN; do \
	  value=$$(openssl rand -hex 24) || exit 1; echo "$$name=$$value"; \
	done > $@.tmp && mv $@.tmp $@

# Fails payment, waits for the switch, checks the evidence, then reverts.
demo: up
	python3 scripts/demo.py

down:
	docker compose down

# Needs a running stack. Toggles paymentFailure and restores it to off.
check:
	./alloy/check.sh

# Validates the normal config and one with incident services.
validate: render
	docker compose config --quiet
	docker compose run --rm --no-deps -T alloy fmt --test /etc/alloy/config.alloy.tmpl
	python3 controller/app/alloy.py render --output alloy/rendered/check.alloy payment checkout
	docker compose run --rm --no-deps -T alloy validate /etc/alloy/rendered/check.alloy
	docker compose run --rm --no-deps -T alloy validate /etc/alloy/rendered/config.alloy

test:
	cd controller && python3 -m pytest -q

# Serve Grafana publicly over HTTPS: make public PUBLIC_DOMAIN=grafana.example.com
public: up
	PUBLIC_DOMAIN=$(PUBLIC_DOMAIN) COMPOSE_ENV_FILES=.env,.env.local docker compose -f compose.yaml -f compose.public.yaml up -d proxy
