# Connect a GitHub repository

Local replay is independent of GitHub. For a connected installation, use a test repository, approved runner usage and a protected default branch. Review GitHub Actions minutes, storage and package allowances before enabling the watcher. No credentials are included.

## Local GitHub mode for a public personal repository

Use the existing single-node k3d setup and a signed-in GitHub CLI account that owns the public repository. In the repository Actions variables, set `PREVIEW_BOT_ID` to your numeric GitHub user ID (`gh api user --jq .id`) for this mode. The workflow trusts this dispatch identity. Change it to the GitHub App bot ID before switching to an App installation.

```powershell
.\scripts\watch-github.ps1 -Repo owner/repository -Interval 30
```

Keep the foreground watcher running while opening, updating and closing PRs. It reads the sample's public-on-loopback descriptor from the default branch. Set `-AppFile preview.yaml` for the default collaborator-protected contract after configuring OAuth. The local policy supports the three synthetic previews and one connected full-stack test. It disables outside PRs and application secrets. The CLI credential remains in the trusted controller process.

The watcher checks that the repository is public and owned by the signed-in account before dispatch. The two jobs use standard Ubuntu runners. The publisher preserves OCI digests in GHCR and reads each manifest back. The local watcher verifies the GitHub archive checksum and matches its manifest against the published digest before importing it into k3d. Closing the PR withdraws the route, removes the namespace, checks storage reclamation and retires the temporary Actions artifacts and imported image references. GHCR versions have separate retention as described below. By default the URL works on the cluster host. To share a demo with reviewers, use the [optional Cloudflare mode](access.md#automatic-github-preview-links).

See GitHub's [Actions billing](https://docs.github.com/en/billing/concepts/product-billing/github-actions) and [Container registry billing](https://docs.github.com/en/billing/concepts/product-billing/github-packages) before enabling connected builds. Use this mode only while these resources are free.

## Check a public link from a GitHub-hosted runner

The optional [Verify public preview](../.github/workflows/verify-public-preview.yml) workflow takes a PR number and a phase. Run it on `main` as the owner registered in `PREVIEW_BOT_ID`. Choose **open** after the owner comment shows **Open preview**. Choose **closed** after the same comment shows **Preview removed**. Substitute your own PR number.

```powershell
gh workflow run verify-public-preview.yml --ref main -f number=2 -f phase=open
# After closing the PR and waiting for automatic cleanup
gh workflow run verify-public-preview.yml --ref main -f number=2 -f phase=closed
```

The hosted check reads the owner's marked comment and the matching commit status. It contacts only the HTTPS Quick Tunnel hostname from the status, without cookies, redirects, repository checkout or GitHub credentials. It verifies the Cloudflare response and full commit header while open. After closure, it checks the old hostname no longer serves the app. It can only test the current head of the PR.

## Establish trust

1. Copy [preview-build.yml](../.github/workflows/preview-build.yml) and a reviewed [preview.yaml](../preview.yaml) to the target repository's default branch. The sample expects `examples/task-board` in the PR tree. Protect the workflow, policy and deployment files with required review. Restrict who can push workflow changes and dispatch jobs. Keep untrusted code off persistent self-hosted runners.
2. Create a [GitHub App](https://docs.github.com/en/apps/creating-github-apps/registering-a-github-app/registering-a-github-app). Install it only on the enrolled repository. Grant metadata, contents and pull requests read access, plus Actions and commit statuses read/write. Webhooks can stay disabled. Store the private signing key outside the repository.
3. Set the repository Actions variable `PREVIEW_BOT_ID` to the numeric **bot user ID** of that App. This differs from the App ID and installation ID. The build job checks the actor, the default branch and the first run attempt. The publisher uses its own job-scoped GitHub token with package write permission.
4. Set up [reviewer access](access.md). Configure a dedicated test-domain HTTPS origin for remote reviewers. The watcher posts an HTTPS target only when an active revision exists. A local URL would point at the reviewer's own computer.
5. Allow the workflow to publish packages under `ghcr.io/owner/repo/preview-<role>`. Use public test packages or provide a separate read-only pull credential. With private GHCR images set `image_pull_secret: true` and supply `PREVIEW_REGISTRY_CONFIG` as a Docker config JSON document with a scoped GHCR `auths` entry. Use a short-lived credential when available. Exclude personal Docker settings and credential helpers. Kubernetes passes the resulting Secret to the kubelet via `imagePullSecrets`.

## Run the outbound controller

Supply the following settings through a secret manager or private process environment. The cloud deployment reads them from the `preview-controller-config` Secret. The local process also needs the path to the signing key.

| Setting | Value |
| --- | --- |
| `PREVIEW_APP_ID` | GitHub App ID |
| `PREVIEW_INSTALLATION_ID` | Installation on the repository owner |
| `PREVIEW_APP_KEY_FILE` | Full path to the App's private PEM key. The cloud container mounts `/signing/key.pem`. |
| `PREVIEW_REPOSITORY` | `owner/repo` for the cloud container. The CLI takes `--repo`. |
| `PREVIEW_ORIGIN` | For example `https://{key}.preview.example.org`, with the literal placeholder. Omit for local replay. |
| `PREVIEW_REGISTRY_CONFIG` | Required when `image_pull_secret` is enabled |
| `PREVIEW_PACKAGE_CLEANUP_TOKEN` | Optional separate registry cleanup credential. Enable only for dedicated test packages. |

After loading the environment and the local cluster, start one watcher per enrolled repository.

```powershell
. .\scripts\env.ps1
python -m preview watch --repo owner/repo --interval 60
```

Keep the process running. `--once` performs one reconciliation pass. The poller follows the open PR list and individually fetches tracked PRs, including PRs that disappear from the list. A missing page, timeout, 404 or authorization failure does not authorize deletion. A confirmed closed PR includes merged PRs. An outage can delay removal until successful reconciliation. Inspect warnings if a PR stays pending.

## What a push does

1. Fetch the current head SHA, base repository ID, head repository ID and contributor. Internal automation requires same-repository code and verified write permission for the human PR author and GitHub-linked commit author and committer. Git commit metadata cannot establish the identity of the last network pusher. Restrict branch writes to trusted people. Treat unexpected or bot authors as external.
2. Outside commits require `external: approval` and a current approving review from another human with write permission for that exact SHA. `external: disabled` excludes them. New commits invalidate the approval. External deployments also require [verified isolation](cloud.md). They stay blocked on the local target.
3. The controller checks the trusted contract and available capacity. It calls [workflow dispatch](https://docs.github.com/en/rest/actions/workflows#create-a-workflow-dispatch-event) on the default branch using API version `2026-03-10` and stores the returned run ID. A server that cannot return the run ID is incompatible.
4. The first hosted job checks out the exact commit without persisted credentials, builds inside BuildKit and exports OCI archives. Each archive is limited to 512 MiB. A separate hosted job checks the archive set and checksums, revalidates the head and caller's authorization, then uses Skopeo to publish without starting the PR images. The controller verifies the commit, roles, registry paths and immutable digests against the release receipt from the expected successful run. Local GitHub mode also downloads the image archive and checks it before import.
5. A final head and authorization check gates promotion. The `preview/environment` commit status shows the attempted and serving SHAs. Push a new commit after a build or deployment failure. A reviewer waiting on a failed blue-green rollout can still use the previous revision.

GitHub Actions artifacts have one-day retention. Without the optional package cleanup credential, GHCR versions follow the operator's registry retention policy. With it, successful replacement or closure checks the [package version](https://docs.github.com/en/rest/packages/packages) against the verified receipt and removes only an exclusively tagged `run-<id>` digest. A user-owned repository requires a token belonging to its owner. Use read and delete package permissions confined to test packages. Shared tags, incomplete publications and unverified digests require separate inventory review. Never give the image build job these credentials.

## Connected acceptance test

For the local GitHub CLI mode, follow the [PR #1 test record](verification.md#live-github-test). Change a visible heading in the sample, open a same-repository PR and wait for `preview/environment` to report Ready. Open it from [the local dashboard](http://localhost:8080/) and check the heading and commit. Close the PR in GitHub and keep the watcher running. Refresh the original URL to check for HTTP 404 and verify the matching namespace and volume have disappeared. Leave the local CLI close command unused so this tests automatic removal.

For the extended test on an appropriately isolated target, use a disposable PR and check that one build starts, the status names the head SHA and the active pod image includes `@sha256:`. Push twice quickly, then close while a build runs. Confirm no stale result can promote. Repeat with an approved fork on an attested target, change its SHA and verify a second review is required. On merge, wait for the watcher to observe the closed PR and verify the gateway returns 404, the namespace and volumes disappear and the package retention rules apply.
