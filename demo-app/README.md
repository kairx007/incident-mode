# Checkout demo

A single Python client adds one product to a cart, places an order through the frontend API, and waits five seconds before trying again. Checkout calls the catalog, currency, shipping, payment and email services. PostgreSQL holds the sample catalog and Valkey holds carts. Both use temporary storage.

The only application code change is the payment overlay. It enables Pino DEBUG logging and records the failure rate, injected token rejection and card validation result. The three added log messages exclude card numbers and CVVs. The application images, catalog seed, flag definitions and payment source come from [OpenTelemetry Demo 3.1.0](https://github.com/open-telemetry/opentelemetry-demo/tree/3.1.0).

The services share the default Compose network and publish zero host ports. Instrumented services export to `alloy:4317` (gRPC) or `alloy:4318` (HTTP). Checkout also runs standalone, with exporter errors until a receiver is available.

## How to verify in under 2 minutes

From the repository root, set the project and pull the images before timing the check.

```sh
export COMPOSE_PROJECT_NAME=im-2 COMPOSE_FILE=demo-app/compose.yaml
docker compose pull
```

```sh
./demo-app/payment-failure.py off
docker compose config --quiet && docker compose up -d --wait
docker compose exec -T load-generator python /load.py --once  # checkout ok + order ID
./demo-app/payment-failure.py 100%
sleep 2
docker compose exec -T load-generator python /load.py --once  # expected HTTP 422 and exit 1
docker compose logs --tail=8 payment
./demo-app/payment-failure.py off
sleep 2
docker compose exec -T load-generator python /load.py --once  # checkout ok again
docker compose down
```

The toggle edits the checkout's local flag file. Returning it to `off` restores the baseline. During failure, payment emits the DEBUG message “Rejecting charge at token validation.” followed by the upstream WARN record.
