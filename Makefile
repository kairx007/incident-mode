.PHONY: up down

up:
	docker compose up -d --wait --wait-timeout 120

down:
	docker compose down
