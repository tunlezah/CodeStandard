import struct
import sys

raw = open(sys.argv[1], "rb").read(16)
print(struct.unpack("<IIII", raw))
