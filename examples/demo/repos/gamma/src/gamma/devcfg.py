# MOCK NAM-06=heavily_abbreviated
# MOCK ERR-05=custom_wrapper
from gamma.logwrap import logMsg

dfltPort = 502


def loadCfg(cfgPath):
    logMsg("load " + cfgPath)
    cfgTxt = open(cfgPath).read()
    return parseCfg(cfgTxt)


def parseCfg(cfgTxt):
    cfgMap = {}
    for cfgLn in cfgTxt.splitlines():
        k, _, v = cfgLn.partition("=")
        cfgMap[k.strip()] = v.strip()
    return cfgMap
