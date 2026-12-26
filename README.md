# Branchline

Branchline creates a temporary Kubernetes environment for each GitHub pull request. A reviewer opens one URL, tests the change in a browser and keeps the same link across commits. The controller withdraws the route and deletes the environment when the PR closes or merges.

Run the three local examples with Docker Desktop and PowerShell. They work without a GitHub account or a public endpoint. For a personal public repository, the [local GitHub watcher](docs/github.md#local-github-mode-for-a-public-personal-repository) uses GitHub CLI and GitHub Actions. The shared deployment uses a GitHub App.

**Live test** · [PR #2](https://github.com/Aditya5456/CloudPreview/pull/2) received an automatic public preview link. A GitHub-hosted runner verified the exact commit over HTTPS and confirmed the app was unreachable after the PR closed. [View screenshots and both remote checks](docs/verification.md#public-preview-test).

![Branchline local dashboard with three running previews](docs/images/dashboard.png)

## Try it on Windows

Use a 64-bit Windows machine with [Docker Desktop](https://docs.docker.com/desktop/setup/install/windows-install/) running Linux containers, PowerShell, Python 3.12, kubectl and internet access for the initial downloads. Allow about 8 GB of Docker memory for the full test suite. Keep loopback ports 8080 and 16552 available. Docker Desktop's built-in Kubernetes option can stay off.

From the repository root, run these commands in PowerShell.

```powershell
.\scripts\setup.ps1
.\scripts\demo.ps1
```

Setup verifies the k3d download, creates a Python environment, builds the three images and installs the gateway on a dedicated, loopback-only k3d cluster. To pick an interpreter, pass `-Python 'C:\path\to\python.exe'` to setup. Run setup again after changing platform code.

Open [the dashboard](http://localhost:8080/) on the same computer. The sample PRs use synthetic commits. They exercise the real Kubernetes deployment path with prebuilt local images.

| Sample | Browser link | Try this |
| --- | --- | --- |
| Web, API, worker, Redis and PostgreSQL | [PR #42](http://preview-r1-pr42.localhost:8080/) | Add a task, move it to Done and run a report. |
| Web with private PostgreSQL | [PR #43](http://preview-r1-pr43.localhost:8080/) | Check that #42's new task is absent. |
| Single web container | [PR #44](http://preview-r1-pr44.localhost:8080/) | Compare the commit shown in the page with the dashboard. |

![Boardwalk task board after running a worker report](docs/images/task-board.png)

### Replay an update and a close

```powershell
. .\scripts\env.ps1
python -m preview list
python -m preview open 44 --sha 0123abcd
python -m preview close 44
python -m preview close 44
python -m preview open 47 --file examples/task-board/preview.yaml --sha 9fff2310
```

After the update, refresh the same #44 URL. After the close, expect a 404. Check that #42 and #43 are still usable. The local policy allows three simultaneous namespaces. Additional PRs queue until a slot opens. `open` with a new SHA changes the displayed revision. To test a code change, rebuild and import the changed image first.

To remove the samples and their data, run `.\scripts\demo.ps1 -Close`. If you also opened #47, run `python -m preview close 47`. To pause the dedicated cluster and keep the remaining data, use `k3d cluster stop pr-preview` after loading `env.ps1`. See [operations](docs/operations.md) for recovery and full teardown.

## How it works

```mermaid
flowchart LR
    GH[GitHub PR] -->|Watcher polls GitHub| C[Controller]
    C -->|Commit status| GH
    C -->|Approved head| B[Actions build]
    B -->|OCI archives| P[Separate publisher]
    P -->|Digest| R[GHCR]
    R -->|Pull by digest| N
    C -->|Declare workloads| N[PR namespace]
    C -->|Promote healthy revision| S[Route records]
    U[Reviewer] --> G[Access gateway]
    S --> G
    G -->|Web and API| N
    C -->|Close or merge| D[Revoke route and verify cleanup]
```

* The numeric repository ID and PR number determine the hostname and namespace. A random owner token and Kubernetes UID distinguish a reopened PR from an old environment.
* A typed application contract selects the services, allowed dependencies, health checks, credentials and update policy. Trusted templates generate the Kubernetes resources.
* Each revision gets its own private services, network rules, database credentials and queue. Apps run as non-root users with read-only root filesystems, no service account token and explicit limits.
* The scheduler checks capacity before dispatch and deployment. It serializes rollouts, renews a lease and stores non-secret state in Kubernetes. Cleanup reconnects to interrupted operations.
* Browser traffic passes through a read-only FastAPI gateway. Only the local root host serves the dashboard. Cloud ingress uses HTTPS and a separate hostname for authentication.

## Test a real GitHub pull request locally

For a public personal repository, follow [local GitHub setup](docs/github.md#local-github-mode-for-a-public-personal-repository) and start the watcher in PowerShell.

```powershell
.\scripts\watch-github.ps1 -Repo owner/repository -Interval 30
```

Open a same-repository PR from a trusted branch. After GitHub Actions publishes the images, check the preview on the local dashboard. Close the PR without merging and keep the watcher running until the environment disappears.

### Give reviewers a public HTTPS link

To let other people test the PR without installing the project, start one watcher with Cloudflare enabled. Stop any previous watcher for the same repository first.

```powershell
.\scripts\watch-github.ps1 -Repo Aditya5456/CloudPreview -Interval 20 -Cloudflare
```

The first run downloads a checksum-verified Windows build of `cloudflared` into `.tools`. The watcher verifies that the temporary HTTPS URL serves the exact PR commit, then posts **Open preview** in one GitHub comment. Close or merge the PR to shut down the tunnel and remove the environment. The watcher edits the same comment to show that the link expired.

Anyone with the URL can use this sample app. Keep the host, Docker and the watcher running. Only trusted PRs using public access and fresh data qualify. The dashboard stays local. See [sharing and troubleshooting](docs/access.md#automatic-github-preview-links) and the [independent remote check](docs/github.md#check-a-public-link-from-a-github-hosted-runner).

To stop that watcher from another PowerShell window, run the following command. Let the watcher process closed PRs first so it can remove their environments.

```powershell
.\scripts\watch-github.ps1 -Repo Aditya5456/CloudPreview -Stop
```

## Use your own project

1. Follow [the application contract](docs/applications.md) to configure a Dockerfile, a `/ready` endpoint and a trusted `preview.yaml`.
2. Use [GitHub setup](docs/github.md) to configure a protected workflow, read-only registry pulls and the outbound watcher.
3. Choose [reviewer access and sharing](docs/access.md). The connected example defaults to GitHub collaborators. Demo boards use public access on loopback.
4. For a cloud cluster, review [deployment and isolation](docs/cloud.md) before installing any templates. Cloud resources and GitHub usage may incur charges.

## Verify changes

```powershell
. .\scripts\env.ps1
python -m preview validate --file preview.yaml
.\scripts\check.ps1
.\scripts\check.ps1 -Cluster
```

The default check runs lint, formatting, unit tests and Kustomize rendering. The cluster option runs server dry runs and creates short-lived test previews with reserved repository IDs 99001–99005. Allow several minutes for real PostgreSQL copies, failed migrations and volume reclamation. The optional restricted service-account test has its own setup in [the verification guide](docs/verification.md).

| Folder | Purpose |
| --- | --- |
| `src/preview` | CLI, watcher, scheduler, gateway, database jobs, retention and isolation |
| `config` | JSON schemas and local operator policy |
| `deploy` | Gateway, admission policies, controller RBAC and three Kustomize targets |
| `examples` | Stateless Hello and Boardwalk applications |
| `.github/workflows` | Verification and the two-job preview image pipeline |
| `tests` | Offline tests and opt-in k3d integration checks |
| `scripts` | Windows setup, demo, checks and schema generation |
