# Operations and recovery

Load the PowerShell environment with `. .\scripts\env.ps1`. It points kubectl and the CLI at `.preview/kubeconfig.yaml`. This file grants administrative access to the local cluster. Keep it private, including any synced folders or backups. The workspace configuration, tool downloads, caches and virtual environment are ignored by Git.

## Inspect a preview

```powershell
Assert-PreviewCluster
python -m preview list
kubectl -n preview-r1-pr42 get pods,deployments,services,jobs,pvc,networkpolicies
kubectl -n preview-r1-pr42 get events --sort-by=.metadata.creationTimestamp
kubectl -n preview-r1-pr42 describe resourcequota budget
kubectl -n preview-system get configmap preview-r1-pr42 -o jsonpath='{.data.state}'
kubectl get pv
```

The state includes the proposed SHA, active revision, rollout policy, ownership token, namespace UID, limits and recovery information. Keep the full output private. Review application logs locally before sharing them. Workload output is untrusted.

| Symptom | Recovery |
| --- | --- |
| Docker reports paused or connection refused | Resume Docker Desktop. Start the local cluster with `k3d cluster start pr-preview` if stopped. Rerun `.\scripts\setup.ps1 -SkipBuild` when images already exist. |
| Browser cannot resolve a local name | Check `http://localhost:8080/` and the exact dashboard URL. Test with `curl.exe -H "Host: preview-r1-pr42.localhost:8080" http://127.0.0.1:8080/`. |
| Status is queued | Close an unused preview or adjust the operator budget. Run `python -m preview resume`. The GitHub watcher retries eligible heads on each poll. |
| 401 or 403 | Check the selected mode, gateway configuration, OAuth callback, user ID, membership and invitation expiry. |
| 503 during a copy | Wait until promotion or recovery. Retry rejected edits only once the original or candidate board is serving. |
| Deployment failed | Inspect events, image-pull permissions, readiness, quotas, migrations and the worker. A failed in-place deployment retains a recovery DB. Keep its data policy when deploying the fix. |
| Watcher unavailable | Restart with the same policy and credentials. The watcher reconciles confirmed PR state and resumes incomplete work. A stale scheduler lease expires after 60 seconds. |
| Namespace stuck terminating | Inspect namespace conditions, pod termination, PVC protection, storage provisioner logs, finalizers and PV reclaim policy. Resolve the underlying cause before retrying. Never strip finalizers to hide a leak. |
| Ownership mismatch or orphan warning | Stop automatic work on that key. Compare the stored owner and UID with the namespace, audit records and provisioning history. A name match alone cannot authorize deletion. |

## Cleanup and cost

The default policy allows three namespaces. Each has limits of 5 CPU cores, 4096 MiB memory, 4096 MiB of requested storage, 32 pods, 24 services and four claims. The scheduler additionally checks total app limits of 9 CPU cores, 6144 MiB memory and 12288 MiB storage, including overlap for one serialized update. These are configurable admission budgets. System pods, image caches, network traffic, job logs and storage-provider billing are separate. Keep the sandbox small and verify provider quotas.

On close, the controller saves a deleting record with no active route, checks ownership and UID, requests namespace deletion and verifies namespace and PV reclamation before deleting the record. A timeout preserves the record for another attempt. The controller checks for incomplete retirements, pending deletion and orphaned namespaces at startup and during each poll. Local operators use `python -m preview resume`. A fully orphaned namespace without a matching record is flagged for inspection. Only confirmed resources are automatically reclaimed.

A sample preview uses revision-specific temporary database dumps and a fresh Redis queue. Closing destroys its application data. Registry artifacts and shared node caches have their own [retention rules](github.md). The controller never runs a global Docker prune. A long-open PR keeps its resources until closed, explicitly removed or excluded by policy.

## Stop or remove the disposable cluster

Stopping preserves the cluster. Restart with `k3d cluster start pr-preview`. To permanently remove **all** local previews and example databases on this dedicated cluster, confirm the context and inventory, then run the delete command.

```powershell
. .\scripts\env.ps1
Assert-PreviewCluster
python -m preview list
k3d cluster delete pr-preview
```

Shared Docker images remain available for the next setup. If a GitHub watcher is active, stop it before teardown. For cloud decommissioning, stop new builds, close previews and verify storage first. Remove bootstrap authorization before the admission guards. Remove only infrastructure owned by the preview installation.
