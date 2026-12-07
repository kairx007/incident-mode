.PHONY: up down check validate

up:
	docker compose up -d --wait --wait-timeout 300

down:
	docker compose down

# Needs a running stack. Toggles paymentFailure and restores it to off.
check:
	./alloy/check.sh

validate:
	docker compose config --quiet
	docker compose run --rm --no-deps -T alloy validate /etc/alloy/config.alloy
	docker compose run --rm --no-deps -T alloy fmt --test /etc/alloy/config.alloy
