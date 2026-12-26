"""Only trusted templates create Kubernetes objects. Applications supply typed settings."""

from .kube import MANAGED, MANAGER, SYSTEM, resource, wait_for


def env_list(values):
    return [
        {"name": k, "value": str(v)} if not isinstance(v, dict) else {"name": k, "valueFrom": v}
        for k, v in values.items()
    ]


def isolate(k, s):
    ns = s["key"]
    labels = {
        "preview-id": ns,
        "preview-owner": s["owner"],
        "pod-security.kubernetes.io/enforce": "restricted",
    }
    live = k.get("namespaces", "", ns)
    if live and (
        live["metadata"].get("deletionTimestamp")
        or live["metadata"].get("labels", {}).get(MANAGED) != MANAGER
        or any(live["metadata"].get("labels", {}).get(key) != value for key, value in labels.items())
    ):
        raise RuntimeError("Namespace is not owned by this preview")
    if not live:
        if s.get("uid"):
            raise RuntimeError("Owned namespace disappeared. Close the preview before reopening it.")
        live = k.create("namespaces", "", resource("Namespace", ns, labels))
    uid = live["metadata"]["uid"]
    if s.get("uid", uid) != uid:
        raise RuntimeError("Namespace identity changed")
    if s.get("bind_controller"):
        k.ensure(
            "rolebindings",
            ns,
            resource(
                "RoleBinding",
                "preview-workloads",
                roleRef={
                    "apiGroup": "rbac.authorization.k8s.io",
                    "kind": "ClusterRole",
                    "name": "preview-workloads",
                },
                subjects=[{"kind": "ServiceAccount", "name": "preview-controller", "namespace": SYSTEM}],
            ),
        )
    s["uid"] = uid
    k.save(s)
    k.ensure(
        "networkpolicies",
        ns,
        resource(
            "NetworkPolicy",
            "default-deny",
            spec={"podSelector": {}, "policyTypes": ["Ingress", "Egress"]},
        ),
    )
    k.ensure("resourcequotas", ns, resource("ResourceQuota", "budget", spec={"hard": s["quota"]}))
    k.ensure(
        "networkpolicies",
        ns,
        resource(
            "NetworkPolicy",
            "dns",
            spec={
                "podSelector": {},
                "policyTypes": ["Egress"],
                "egress": [
                    {
                        "to": [
                            {
                                "namespaceSelector": {
                                    "matchLabels": {"kubernetes.io/metadata.name": "kube-system"}
                                },
                                "podSelector": {"matchLabels": {"k8s-app": "kube-dns"}},
                            }
                        ],
                        "ports": [{"port": 53, "protocol": p} for p in ("UDP", "TCP")],
                    }
                ],
            },
        ),
    )


def network(k, ns, rev, edges):
    for role, targets in edges.items():
        label = {"rev": rev, "role": role}
        ing = []
        if role in {"web", "api"}:
            ing.append(
                {
                    "from": [
                        {
                            "namespaceSelector": {
                                "matchLabels": {"kubernetes.io/metadata.name": SYSTEM}
                            },
                            "podSelector": {"matchLabels": {"app": "preview-gateway"}},
                        }
                    ]
                }
            )

        def peer(r):
            return {"podSelector": {"matchLabels": {"rev": rev, "role": r}}}

        sources = [peer(a) for a, t in edges.items() if role in t]
        if sources:
            ing.append({"from": sources})
        spec = {
            "podSelector": {"matchLabels": label},
            "policyTypes": ["Ingress", "Egress"],
            "ingress": ing,
            "egress": [{"to": [peer(t) for t in targets]}] if targets else [],
        }
        k.ensure("networkpolicies", ns, resource("NetworkPolicy", role + "-" + rev, label, spec=spec))


def pod(
    s,
    role,
    rev,
    image,
    env,
    port=None,
    check=None,
    command=None,
    args=None,
    volumes=None,
    mounts=None,
    cpu=300,
    memory=256,
    uid=10001,
):
    name = role + "-" + rev
    labels = {"role": role, "rev": rev}
    container = {
        "name": role,
        "image": image,
        "imagePullPolicy": "IfNotPresent",
        "env": env_list(env),
        "resources": {
            "requests": {"cpu": f"{min(50, cpu)}m", "memory": f"{min(64, memory)}Mi"},
            "limits": {"cpu": f"{cpu}m", "memory": f"{memory}Mi"},
        },
        "securityContext": {
            "allowPrivilegeEscalation": False,
            "readOnlyRootFilesystem": True,
            "capabilities": {"drop": ["ALL"]},
        },
        "volumeMounts": [{"name": "tmp", "mountPath": "/tmp"}, *(mounts or [])],
    }
    if command:
        container["command"] = command
    if args:
        container["args"] = args
    if port:
        container["ports"] = [{"containerPort": port}]
    if check:
        container["readinessProbe"] = {
            **check,
            "periodSeconds": 2,
            "timeoutSeconds": 2,
            "failureThreshold": 2,
        }
    spec = {
        "automountServiceAccountToken": False,
        "enableServiceLinks": False,
        "terminationGracePeriodSeconds": 5,
        "securityContext": {
            "runAsNonRoot": True,
            "runAsUser": uid,
            "runAsGroup": uid,
            "fsGroup": uid,
            "seccompProfile": {"type": "RuntimeDefault"},
        },
        "containers": [container],
        "volumes": [{"name": "tmp", "emptyDir": {"sizeLimit": "96Mi"}}, *(volumes or [])],
    }
    if s.get("runtime"):
        spec["runtimeClassName"] = s["runtime"]
    if s.get("pull_secret"):
        spec["imagePullSecrets"] = [{"name": "registry"}]
    return name, labels, spec


def deploy(k, s, role, rev, image, env, port=None, check=None, **opts):
    ns = s["key"]
    name, labels, spec = pod(s, role, rev, image, env, port, check, **opts)
    if port:
        k.ensure(
            "services",
            ns,
            resource(
                "Service",
                name,
                labels,
                spec={"selector": labels, "ports": [{"port": port, "targetPort": port}]},
            ),
        )
    k.ensure(
        "deployments",
        ns,
        resource(
            "Deployment",
            name,
            labels,
            spec={
                "replicas": 1,
                "strategy": {"type": "Recreate"},
                "selector": {"matchLabels": labels},
                "template": {"metadata": {"labels": labels}, "spec": spec},
            },
        ),
    )
    return name


def ready(k, ns, name, timeout):
    def probe():
        d = k.get("deployments", ns, name)
        if d and d.get("status", {}).get("readyReplicas", 0) == 1:
            return True
        if d and any(
            c.get("type") == "ReplicaFailure" for c in d.get("status", {}).get("conditions", [])
        ):
            raise RuntimeError(f"Failed to schedule {name}. Check quota and admission policies.")

    wait_for(probe, timeout, name)


def retire(k, ns, rev):
    if not rev:
        return
    for resource_type in (
        "jobs",
        "deployments",
        "services",
        "secrets",
        "networkpolicies",
        "persistentvolumeclaims",
    ):
        for item in k.items(resource_type, ns, f"rev={rev}"):
            meta = item["metadata"]
            if meta.get("labels", {}).get(MANAGED) != MANAGER:
                continue
            k.delete(resource_type, ns, meta["name"], meta["uid"])
    wait_for(lambda: not k.items("pods", ns, "rev=" + rev), 65, "old pods to exit")
    wait_for(lambda: not k.items("persistentvolumeclaims", ns, "rev=" + rev), 65, "claim removal")
