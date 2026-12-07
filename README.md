# Incident Mode

Pay for debug data only when there's something to debug.

## EC2 setup (Ubuntu 24.04, t3a.xlarge)

```bash
sudo ./scripts/setup-ec2.sh   # then log out and back in
```

## Open Grafana

Only SSH is open in the security group, and Grafana listens on localhost. From your laptop:

```bash
ssh -i <key.pem> -N -L 3000:localhost:3000 ubuntu@<instance-public-ip>
```

Then open http://localhost:3000.
