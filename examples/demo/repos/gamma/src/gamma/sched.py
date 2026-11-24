# MOCK NAM-06=heavily_abbreviated
# MOCK ERR-05=custom_wrapper
import time

from gamma.poller import pollDev, retry


def runSched(devList, maxRuns):
    runCnt = 0
    while runCnt < maxRuns:
        for devCfg in devList:
            retry(lambda: pollDev(devCfg))
        time.sleep(0)
        runCnt += 1
    return runCnt
