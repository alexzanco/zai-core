"""Stands in for a model: the prompt on stdin, the answer on stdout.

Its first answer invents a quote, so that you see a rejection and a second
round.
"""

import sys

retry = "QUOTE_NOT_IN_SOURCE" in sys.stdin.read()
quote = "we fix it before the autumn rain" if retry else "the roof is brand new"
print(f'Robin said "{quote}". The seed swap moved to Saturday')
print("(https://example.org/allotment).")
