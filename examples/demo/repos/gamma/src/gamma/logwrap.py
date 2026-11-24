# MOCK NAM-06=heavily_abbreviated
# MOCK ERR-05=custom_wrapper
import sys

logPfx = "[gamma] "


def logMsg(msgTxt):
    sys.stderr.write(logPfx + msgTxt + "\n")


def logErr(msgTxt):
    # do not use print here, stdout is the data channel
    sys.stderr.write(logPfx + "ERR " + msgTxt + "\n")
