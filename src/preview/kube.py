"""Small JSON adapter on top of the Kubernetes client's TLS and authentication."""

import json
import os
import time

SYSTEM = "preview-system"
MANAGER = "preview-controller"
MANAGED = "app.kubernetes.io/managed-by"
API = {
    "rolebindings": "rbac.authorization.k8s.io/v1",
    "deployments": "apps/v1",
    "networkpolicies": "networking.k8s.io/v1",
    "jobs": "batch/v1",
    "leases": "coordination.k8s.io/v1",
    "runtimeclasses": "node.k8s.io/v1",
}


class KubeError(RuntimeError):
    def __init__(self, status, reason):
        self.status = status
        super().__init__(f"Kubernetes {status}: {reason}")


def endpoint(resource, ns="", name=""):
    prefix = "/apis/" + API[resource] if resource in API else "/api/v1"
    return prefix + (f"/namespaces/{ns}" if ns else "") + "/" + resource + ("/" + name if name else "")


class Kube:
    def __init__(self):
        from kubernetes import client, config

        if os.getenv("KUBERNETES_SERVICE_HOST"):
            config.load_incluster_config()
            self.api = client.ApiClient()
        else:
            if not os.getenv("KUBECONFIG"):
                raise RuntimeError("Set KUBECONFIG to the dedicated preview cluster.")
            self.api = config.new_client_from_config(config_file=os.environ["KUBECONFIG"])

    def request(self, method, path, body=None, params=None):
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/merge-patch+json" if method == "PATCH" else "application/json",
        }
        args = self.api.param_serialize(
            method,
            path,
            query_params=list((params or {}).items()),
            body=body,
            header_params=headers,
            auth_settings=["BearerToken"],
        )
        res = self.api.call_api(*args, _request_timeout=(6, 30))
        data = res.read()
        if res.status == 404 and method in {"GET", "DELETE"}:
            return None
        try:
            result = json.loads(data or b"{}")
        except ValueError:
            raise KubeError(res.status, "Invalid response") from None
        if res.status >= 300:
            msg = result.get("message", "Request failed")
            if "/secrets" in path:
                msg = "Secret operation failed"
            raise KubeError(res.status, msg[:320])
        return result

    def get(self, kind, ns="", name=""):
        return self.request("GET", endpoint(kind, ns, name))

    def items(self, kind, ns="", labels=""):
        obj = self.request("GET", endpoint(kind, ns), params={"labelSelector": labels})
        if obj is None:
            raise KubeError(404, f"Cannot list {kind}")
        return obj["items"]

    def create(self, kind, ns, doc):
        return self.request("POST", endpoint(kind, ns), doc)

    def patch(self, kind, ns, name, doc):
        return self.request("PATCH", endpoint(kind, ns, name), doc)

    def delete(self, kind, ns, name, uid=None):
        opts = {
            "propagationPolicy": "Background" if kind in {"configmaps", "namespaces"} else "Foreground"
        }
        if uid:
            opts["preconditions"] = {"uid": uid}
        return self.request("DELETE", endpoint(kind, ns, name), opts)

    def ensure(self, kind, ns, obj):
        name = obj["metadata"]["name"]
        live = self.get(kind, ns, name)
        if not live:
            return self.create(kind, ns, obj)
        if live["metadata"].get("labels", {}).get(MANAGED) != MANAGER:
            raise RuntimeError(f"Refusing to change unmanaged {kind}/{name}")
        return live

    def read_state(self, key):
        o = self.get("configmaps", SYSTEM, key)
        if not o or o["metadata"].get("deletionTimestamp"):
            return None
        if o["metadata"].get("labels", {}).get("preview-kind") != "record":
            raise RuntimeError("Invalid record owner")
        return {**json.loads(o["data"]["state"]), "_version": o["metadata"]["resourceVersion"]}

    def save(self, s):
        data = {
            "state": json.dumps(
                {k: v for k, v in s.items() if not k.startswith("_")}, separators=(",", ":")
            )
        }
        if "_version" in s:
            o = self.patch(
                "configmaps",
                SYSTEM,
                s["key"],
                {"metadata": {"resourceVersion": s["_version"]}, "data": data},
            )
        else:
            o = self.create(
                "configmaps",
                SYSTEM,
                resource("ConfigMap", s["key"], {"preview-kind": "record"}, data=data),
            )
        s["_version"] = o["metadata"]["resourceVersion"]

    def states(self):
        return [
            dict(json.loads(o["data"]["state"]), _version=o["metadata"]["resourceVersion"])
            for o in self.items("configmaps", SYSTEM, "preview-kind=record")
        ]


def resource(kind, name, labels=None, **fields):
    version = {
        "RoleBinding": "rbac.authorization.k8s.io/v1",
        "Deployment": "apps/v1",
        "NetworkPolicy": "networking.k8s.io/v1",
        "Job": "batch/v1",
        "Lease": "coordination.k8s.io/v1",
    }.get(kind, "v1")
    return dict(
        apiVersion=version,
        kind=kind,
        metadata={"name": name, "labels": {MANAGED: MANAGER, **(labels or {})}},
        **fields,
    )


def wait_for(check, timeout, what):
    deadline = time.monotonic() + timeout
    while True:
        value = check()
        if value:
            return value
        if time.monotonic() >= deadline:
            raise TimeoutError(f"Timed out waiting for {what}")
        time.sleep(1)
