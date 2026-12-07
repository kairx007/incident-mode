"""Place one single-item order every five seconds through the demo frontend."""

import argparse
from datetime import date
from http.client import HTTPException
import json
import sys
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import uuid4

FRONTEND = "http://frontend:8080"


def request(method, path, payload):
    req = Request(
        FRONTEND + path,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
        method=method,
    )
    with urlopen(req, timeout=25) as response:
        if response.status != 204:
            return json.load(response)


def checkout(user):
    # A declined payment leaves its item in the cart. Reset before each order.
    request("DELETE", "/api/cart", {"userId": user})
    request("POST", "/api/cart", {
        "userId": user, "item": {"productId": "OLJCESPC7Z", "quantity": 1},
    })
    order = request("POST", "/api/checkout?currencyCode=USD", {
        "userId": user,
        "userCurrency": "USD",
        "email": "shopper@example.com",
        "address": {
            "streetAddress": "1 Demo Street", "city": "Mountain View",
            "state": "CA", "country": "United States", "zipCode": "94043",
        },
        "creditCard": {
            "creditCardNumber": "4111111111111111", "creditCardCvv": 123,
            "creditCardExpirationMonth": 12, "creditCardExpirationYear": date.today().year + 2,
        },
    })
    print(f"checkout ok {order['orderId']}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true", help="exit after one checkout attempt")
    args = parser.parse_args()
    user = str(uuid4())
    while True:
        try:
            checkout(user)
        except HTTPError as exc:
            print(f"{exc.filename} HTTP {exc.code}", file=sys.stderr, flush=True)
        except (OSError, HTTPException, ValueError, KeyError) as exc:
            print(f"checkout error: {exc}", file=sys.stderr, flush=True)
        else:
            if args.once:
                return 0
        if args.once:
            return 1
        time.sleep(5)


if __name__ == "__main__":
    sys.exit(main())
