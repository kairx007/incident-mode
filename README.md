# Incident Mode

Pay for debug data only when there's something to debug.

## EC2 setup (Ubuntu 24.04, t3a.xlarge)

```bash
sudo ./scripts/setup-ec2.sh   # then log out and back in
```

## Start and check the backends

Run these commands from the repository root.

```bash
export COMPOSE_PROJECT_NAME=im-1  # isolated project for issue #1
make up
docker compose ps
./scripts/check-loki-buffer.sh
```

`make up` waits for all seven backends to report healthy. The first run downloads the images.
The check writes two test log lines to each Loki. Main returns both lines. The buffer returns
the 5-minute-old line and excludes the 35-minute-old line from its 30-minute query window.
Loki's compactor deletes expired chunks asynchronously.

Grafana provisions Prometheus, Pyroscope, and separate main and buffer datasources for Loki
and Tempo. On the default Compose network, main and buffer use `loki:3100` and `loki-buffer:3100`
for logs, and `tempo:4317` and `tempo-buffer:4317` for OTLP/gRPC traces. Issue #3 adds the
application endpoints `alloy:4317` (gRPC) and `alloy:4318` (HTTP).

Run `make down` to stop the stack. Named volumes retain its data.

## Open Grafana

Only SSH is open in the security group, and Grafana listens on localhost. From your laptop:

```bash
ssh -i <key.pem> -N -L 3000:localhost:3000 ubuntu@<instance-public-ip>
```

Then open http://localhost:3000.
