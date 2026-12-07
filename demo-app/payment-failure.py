#!/usr/bin/env python3
"""Set the paymentFailure variant in the directory watched by flagd."""

import argparse
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

path = Path(__file__).resolve().parent / "flags" / "demo.flagd.json"
config = json.loads(path.read_text())
payment = config["flags"]["paymentFailure"]

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("variant", choices=payment["variants"])
variant = parser.parse_args().variant

if payment["defaultVariant"] != variant:
    payment["defaultVariant"] = variant
    with NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as tmp:
        json.dump(config, tmp, indent=2)
        tmp.write("\n")
        os.fchmod(tmp.fileno(), 0o644)
    os.replace(tmp.name, path)
print(f"paymentFailure = {variant}")
