"""Throwaway fuzz harness for the rules evaluator."""
import random
import sys


def gen(n):
    return "".join(random.choice("()result[]'x ") for _ in range(n))


for i in range(int(sys.argv[1])):
    try:
        eval(gen(12))
    except Exception:
        pass
