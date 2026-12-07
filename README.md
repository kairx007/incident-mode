# Incident Mode

Pay for debug data only when there's something to debug.

## EC2 setup (Ubuntu 24.04, t3a.xlarge)

```bash
sudo ./scripts/setup-ec2.sh   # then log out and back in
```

## Start and check the stack

Run these commands from the repository root.

```bash
export COMPOSE_PROJECT_NAME=im-3  # isolated Compose project
make up
make check   # payment failure on and off, DEBUG routing, error traces, span metrics
./scripts/check-loki-buffer.sh
```

`make up` starts the backends, Alloy and the checkout demo, and waits for them. The first run downloads the images.
The check writes two test log lines to each Loki. Main returns both lines. The buffer returns
the 5-minute-old line and excludes the 35-minute-old line from its 30-minute query window.
Loki's compactor deletes expired chunks asynchronously.

Grafana provisions Prometheus, Pyroscope, and separate main and buffer datasources for Loki
and Tempo. On the default Compose network, main and buffer use `loki:3100` and `loki-buffer:3100`
for logs, and `tempo:4317` and `tempo-buffer:4317` for OTLP/gRPC traces. Services send to
`alloy:4317` (gRPC) or `alloy:4318` (HTTP). `alloy/config.alloy.tmpl` sends everything to the buffers.
On the way to main it drops DEBUG logs and samples traces (errors, slow and 5%).

`./scripts/switch.py demo payment` switches payment to full detail and back, showing ingest
rise and fall (about 3 minutes). Use `make up` to start: it renders the Alloy config first.

Run `make down` to stop the stack. Named volumes retain its data.

## Open Grafana

Only SSH is open in the security group, and Grafana listens on localhost. From your laptop:

```bash
ssh -i <key.pem> -N -L 3000:localhost:3000 ubuntu@<instance-public-ip>
```

Then open http://localhost:3000.

## Optional: public HTTPS access

Point a DNS A record at the instance, open ports 80 and 443, then run
`make public PUBLIC_DOMAIN=<name>`. Only Grafana is exposed. Log in as `admin` with
`GRAFANA_ADMIN_PASSWORD` from `.env.local`.
