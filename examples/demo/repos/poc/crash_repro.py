"""Reproduce the parser crash from the March capture."""
import pickle
import sys

data = pickle.loads(open(sys.argv[1], "rb").read())
print(eval(data["expr"]))
