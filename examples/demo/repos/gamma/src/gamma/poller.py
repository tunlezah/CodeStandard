# MOCK NAM-06=heavily_abbreviated
# MOCK ERR-05=custom_wrapper
from gamma.logwrap import logMsg

pollIntvl = 5


def pollDev(devCfg):
    logMsg("poll " + devCfg["id"])
    return retry(lambda: devCfg["conn"].read())


def retry(fn, n=3):
    for i in range(n):
        try:
            return fn()
        except OSError:
            pass
    return None
