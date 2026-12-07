.PHONY: up down check validate render test

# Keeps whichever services are currently in Incident Mode.
render:
	python3 controller/app/alloy.py render

up: render
	docker compose up -d --wait --wait-timeout 300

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
