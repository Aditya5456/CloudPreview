"""One scheduling decision at a time, including during blue-green overlap."""

import secrets
import time
from contextlib import contextmanager
from threading import Event, Thread

from .kube import SYSTEM, KubeError, resource


@contextmanager
def schedule(k, timeout=90, lease="preview-scheduler"):
    token = secrets.token_hex(12)
    end = time.monotonic() + timeout
    stop = Event()

    def renew(old):
        data = {"owner": token, "until": str(time.time() + 60)}
        if old:
            return k.patch(
                "configmaps",
                SYSTEM,
                lease,
                {"metadata": {"resourceVersion": old["metadata"]["resourceVersion"]}, "data": data},
            )
        return k.create("configmaps", SYSTEM, resource("ConfigMap", lease, data=data))

    while True:
        lock = k.get("configmaps", SYSTEM, lease)
        if not lock or float(lock["data"]["until"]) < time.time():
            try:
                lock = renew(lock)
                break
            except KubeError as exc:
                if exc.status != 409:
                    raise
        if time.monotonic() > end:
            raise TimeoutError("Controller busy. Retry after current operation.")
        time.sleep(1)

    def heartbeat():
        nonlocal lock
        while not stop.wait(15):
            try:
                lock = renew(lock)
            except Exception:  # noqa: BLE001 - lease renewal must fail closed
                stop.set()
                return

    t = Thread(target=heartbeat, daemon=True)
    t.start()

    def valid():
        if stop.is_set() or time.time() >= float(lock["data"]["until"]):
            raise RuntimeError("Scheduler lease expired")

    try:
        yield valid
    finally:
        stop.set()
        t.join(timeout=5)
        try:
            if lease.startswith("watch-"):
                k.request(
                    "DELETE",
                    "/api/v1/namespaces/" + SYSTEM + "/configmaps/" + lease,
                    {"preconditions": {"resourceVersion": lock["metadata"]["resourceVersion"]}},
                )
            else:
                k.patch(
                    "configmaps",
                    SYSTEM,
                    lease,
                    {
                        "metadata": {"resourceVersion": lock["metadata"]["resourceVersion"]},
                        "data": {"until": "0"},
                    },
                )
        except KubeError:
            pass
