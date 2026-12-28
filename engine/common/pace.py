import time


def wait_until(moment):
    wait = moment - time.time()
    if wait > 0:
        time.sleep(wait)
