#!/usr/bin/env python3
"""Set the paymentFailure variant in the directory watched by flagd."""

import argparse
import json
from pathlib import Path

path = Path(__file__).resolve().parent / "flags" / "demo.flagd.json"
config = json.loads(path.read_text())
payment = config["flags"]["paymentFailure"]

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("variant", choices=payment["variants"])
variant = parser.parse_args().variant

if payment["defaultVariant"] != variant:
    payment["defaultVariant"] = variant
    # Write in place: flagd loses its file watch if the file is replaced.
    path.write_text(json.dumps(config, indent=2) + "\n")
print(f"paymentFailure = {variant}")
