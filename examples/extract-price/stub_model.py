"""Stands in for a model: the prompt on stdin, the answer on stdout.

Its first answer has a wrong price, so that you see a rejection and a second
round.
"""

import json
import sys

retry = "NUMBER_NOT_IN_SOURCE" in sys.stdin.read()
print(json.dumps({"product": "Heron", "price_eur": 34.5 if retry else 35.0}))
