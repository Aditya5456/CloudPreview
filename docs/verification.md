# Implementation roadmap and verification record

The release uses the same controller for local replay and connected PRs. The local run used real containers and Kubernetes. The GitHub and identity tests used controlled responses. The workspace had no configured Git remote or published project commit, so the example SHAs below identify synthetic test revisions.

## Delivery stages

| Stage | Implementation | Evidence |
| --- | --- | --- |
| 1. Local lifecycle | Dedicated loopback k3d, gateway and Hello image | Two live previews, repeated close, removed route returned 404, other still returned its SHA. |
| 2. Reusable platform | Typed service contract, quotas, lease and namespaced resources | The same PR number in two repository IDs served different commits. A second descriptor used port 8123. A cross-namespace connection to PostgreSQL was blocked. |
| 3. GitHub and registry | Outbound GitHub App watcher, protected dispatch, separate build and publisher, digest receipt and commit status | Simulated open, synchronize, duplicate, close, reopen, merge, stale build and API outage. Actionlint passed both workflows. Bash scripts passed syntax checks and embedded Python compiled. No live GitHub run. |
| 4. Applications | Hello, Boardwalk with PostgreSQL, and separate web, API, worker, PostgreSQL and Redis | All three served HTTP 200. A task added in #42 stayed absent from #43. The worker reported two of eight complete after the temporary task was added. |
| 5. Updates and data | Two update strategies, three data policies, revision-specific migration and copy jobs | Six live combinations passed. Both migration failure paths passed. A separate process resumed after a simulated crash following a real copy. |
| 6. Access and sharing | Host checks, OAuth, passwords, expiring invitations, single-preview relay | Offline gateway tests covered allowed and denied users, wrong passwords, throttling, rotation, revoked access, expired invitations and a changed owner. Browser tested public mode. No live OAuth or public tunnel. |
| 7. External isolation and limits | Runtime and cluster gates, RBAC, admission, budgets and queue | Simulated target checks passed. On k3d the restricted controller created and removed an owned preview. Admission denied an unrelated namespace. RBAC denied unrelated Secrets. The queue promoted the newest commit after restart. |
| 8. Cleanup and release | Route revocation, owner and UID checks, PV verification, retry, recovery and cloud overlays | Real transient test namespaces and claims disappeared. All overlays rendered and passed server-side dry runs on k3d. Cloud execution remains unverified. |

## Local run

Windows PowerShell, Python 3.12, Docker Desktop Linux engine, k3d v5.9.0, Kubernetes v1.35.5+k3s1, Traefik and the default local-path storage class. The source includes the exact Python dependency pins. The dev test client emitted a Starlette deprecation warning about its HTTPX adapter.

| Check | Observed |
| --- | --- |
| Offline suite | 17 passed |
| Live lifecycle, queue, scoped RBAC and six-way rollout suite | 4 passed in 482.11 seconds |
| Separate restart after a completed copy and before migration | 1 passed in 120.29 seconds |
| Formatting, lint, dependency consistency and package build | Passed. The wheel includes `preview/static/index.html`. |
| Browser | Checked 1440 × 900 and 390 × 844. Tested search, the quick-start dialog, opening a preview in a new tab, task creation, movement, deletion and worker report. |
| Deployment templates | `local`, `shared` and `external` passed `kubectl kustomize` and `kubectl apply --dry-run=server`. |

The release demo leaves #42 at `ab1cd234`, #43 at `e9a6ff01` and #44 at `52fa710d`. The two board databases own one claim each. The test runs used separate repository IDs. The temporary RBAC resources were removed after testing.

[Dashboard on desktop](images/dashboard.png) · [Dashboard on mobile](images/dashboard-mobile.png) · [Board on desktop](images/task-board.png) · [Board on mobile](images/task-board-mobile.png)

### Data matrix

The live test wrote a unique row before each update. Each new board served its expected commit. The `fresh` case had no copy of the row. Both copy policies retained it.

| Strategy | Fresh | Snapshot | Preserve | Failed migration |
| --- | --- | --- | --- | --- |
| Blue-green | Pass | Pass | Pass | Previous active database and revision recovered |
| In-place | Pass | Pass | Pass | 503 while unavailable, fixed revision recovered the saved row |

The interruption test injected an exception after an actual PostgreSQL dump and restore. It checked a rejected write during the pause, abandoned the candidate and invoked `python -m preview resume` in a new process. The restarted controller removed the incomplete claim and served the original row exactly once. The test does not simulate host power loss or prove a precise snapshot boundary under arbitrary concurrent writes.

## Repeat the checks

```powershell
. .\scripts\env.ps1
.\scripts\check.ps1
.\scripts\check.ps1 -Cluster
```

The standard cluster command skips the optional RBAC check. For that check use only a disposable k3d cluster where the two bootstrap manifests are absent. Verify the context before installing them. Remove the permissions before removing the admission guard.

```powershell
Assert-PreviewCluster
kubectl apply -f deploy/cloud/admission.yaml
kubectl apply -f deploy/cloud/permissions.yaml
$env:RUN_PREVIEW_RBAC = '1'
python -m pytest tests/integration/test_rbac.py -q
Remove-Item Env:RUN_PREVIEW_RBAC
kubectl delete -f deploy/cloud/permissions.yaml
kubectl delete -f deploy/cloud/admission.yaml
```

For connected verification, use the [GitHub acceptance test](github.md#connected-acceptance-test). Live publishing, registry retention, trusted OAuth, an outside browser through Cloudflare, production TLS, sandbox node enforcement, a dedicated external cluster and provider billing all require separately authorized infrastructure. No public sharing or cloud resources were enabled in this run.
