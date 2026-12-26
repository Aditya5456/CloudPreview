# Cloud deployment

These overlays target an existing Kubernetes cluster. They do not provision a cloud account, virtual machines, DNS records, certificates, a registry or paid services. Use a dedicated preview cluster and a non-production network. Confirm quotas and costs for nodes, load balancers, persistent storage, traffic and images with the provider.

| Overlay | Purpose |
| --- | --- |
| `deploy/overlays/local` | k3d, loopback Traefik ingress, local images and a host controller |
| `deploy/overlays/shared` | Trusted PRs plus approved outside commits using a verified sandbox runtime |
| `deploy/overlays/external` | Only approved external commits on a second, separately verified cluster |

For two-cluster operation set `isolation: dedicated` on the shared target too. Its watcher skips external commits. The external watcher skips trusted internal commits. Use the same repository installation and different preview domains. Keep the two networks, credentials and storage independent.

## Prepare the target

1. Provide Kubernetes with `admissionregistration.k8s.io/v1` ValidatingAdmissionPolicy support, restricted Pod Security Admission, an enforcing NetworkPolicy CNI, a default ReadWriteOnce storage class with Delete reclamation, CoreDNS and Traefik on its HTTPS entrypoint. Check that DNS pods use the labels in [workloads.py](../src/preview/workloads.py). Keep cluster API access private and block node-local metadata from workloads.
2. Build the trusted platform image from the root Dockerfile. Publish it through your controlled registry process. Set `images.newName` to the actual platform image and replace `newTag` with `digest: sha256:...` in the target kustomization. Ensure the platform's service accounts can pull that image separately from app images.
3. Replace the example domain in all four overlay patches. Point wildcard DNS at ingress, including the `auth` host. Install a wildcard certificate as `preview-tls` in `preview-system`. Use a separate registrable domain from sensitive services and disable plaintext access. Adapt the class and annotations for a different ingress controller.
4. Review `policy.yaml`. Set the budgets for the actual node pool. Use `image_pull_secret: false` only when application packages are accessible without credentials. Enable Kubernetes Secret encryption at rest and avoid logging request bodies.
5. Apply the admission guard before granting bootstrap privileges. Verify its binding is enforcing and has no expression warnings. The [permissions manifest](../deploy/cloud/permissions.yaml) grants cluster-level namespace and binding operations to the controller, while workload rights are bound inside each preview. The gateway only has read access to route ConfigMaps.

Run the following in a separate shell configured for the intended cloud cluster. Confirm the context first. Use `external` instead of `shared` on the dedicated target.

```powershell
kubectl config current-context
kubectl kustomize deploy/overlays/shared
kubectl apply -f deploy/cloud/admission.yaml
kubectl get validatingadmissionpolicies -o yaml
kubectl create namespace preview-system
kubectl label namespace preview-system 'pod-security.kubernetes.io/enforce=restricted' 'app.kubernetes.io/managed-by=preview-controller' --overwrite
```

Create the following through a secret manager before starting the controller. Skip the namespace creation if it already exists and you have verified ownership.

| Secret in `preview-system` | Required content |
| --- | --- |
| `preview-controller-config` | Environment settings from [GitHub setup](github.md), including `PREVIEW_REPOSITORY` |
| `preview-github-signing` | PEM file in key `key.pem` |
| `preview-gateway-config` | Settings from [reviewer access](access.md) |
| `preview-tls` | TLS key and wildcard certificate for ingress |

```powershell
kubectl apply --dry-run=server -k deploy/overlays/shared
kubectl apply -k deploy/overlays/shared
kubectl -n preview-system rollout status deployment/preview-gateway
kubectl -n preview-system rollout status deployment/preview-controller
kubectl -n preview-system logs deployment/preview-controller --tail=50
```

Validate permissions using a server-side dry run as the controller service account. Creation of an unrelated namespace and access to unrelated Secrets must fail. If the admission guard stops working, remove the bootstrap ClusterRoleBinding until enforcement is restored.

## External isolation is fail-closed

The shipped overlays have an empty `verified_cluster_uid`. External builds stay blocked until the operator verifies actual enforcement and supplies a time-limited attestation. The attestation records human-operated infrastructure checks. A runtime class name alone cannot prove sandbox enforcement.

* On the shared target, install a sandbox runtime such as gVisor and a RuntimeClass. Verify an actual restricted probe on every schedulable node uses the intended handler. Verify unsupported nodes refuse the pod. The controller applies `runtimeClassName` to application, worker, database and migration pods.
* On the dedicated target, verify the cluster UID differs from the shared cluster, check separate network and credentials, and confirm no route to internal data or shared control planes.
* For either mode, verify allowed service paths, denied cross-preview connections, DNS policy, cluster API isolation and cloud metadata blocking. Record the current node UIDs. Any inventory change invalidates the attestation.
* Approve each outside commit after reviewing the exact revision. Only fresh test data is allowed. Operator application secrets are denied. A registry pull Secret goes to the kubelet only.

Read the identifiers using `kubectl get namespace kube-system -o jsonpath='{.metadata.uid}'`, `kubectl get nodes -o custom-columns=NAME:.metadata.name,UID:.metadata.uid` and `kubectl get runtimeclass`. Put the observed cluster UID into the overlay policy. After the checks, create the following operator-owned ConfigMap. Replace placeholders with verified values. Leave the attestation absent when the target is unverified.

```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: preview-isolation
  namespace: preview-system
data:
  cluster: "<kube-system UID>"
  nodes: "<comma-separated node UIDs without spaces>"
  mode: sandbox
  runtime: gvisor
  handler: runsc
  network: verified
  metadata: blocked
  expires: "<future Unix timestamp in seconds>"
```

For dedicated mode use `mode: dedicated`, add `shared: "<shared kube-system UID>"` and omit `runtime` and `handler`. Reapply the corresponding overlay after editing policy. The controller checks this evidence before dispatch and promotion and during subsequent polls. Keep an independent revocation procedure for outages. The controller's admission policy prevents it from writing the attestation itself.

Review [Kubernetes admission policies](https://kubernetes.io/docs/reference/access-authn-authz/validating-admission-policy/), [RBAC binding restrictions](https://kubernetes.io/docs/reference/access-authn-authz/rbac/), [RuntimeClass](https://kubernetes.io/docs/concepts/containers/runtime-class/) and [network policies](https://kubernetes.io/docs/concepts/services-networking/network-policies/) against the installed cluster version.
