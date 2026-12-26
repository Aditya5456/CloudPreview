# Reviewer access and optional sharing

Use a separate preview domain that shares no sensitive cookies with production. The gateway reads a Secret named `preview-gateway-config` in `preview-system`. Keep its contents outside source control. Restart `deployment/preview-gateway` after configuration changes. One gateway replica stores sessions and one-use OAuth tickets in memory. A restart signs reviewers out.

| Mode | Required gateway settings |
| --- | --- |
| `public` | No login. The operator must allow public previews. On the local target the listening port is bound to loopback. |
| `password` | `PREVIEW_PASSWORD_HASHES` contains a JSON object mapping the preview key to an Argon2 hash. Five failed attempts per preview within one minute trigger a cooldown. |
| `github` | `PREVIEW_OAUTH_ID` and `PREVIEW_OAUTH_SECRET` for identity, plus a separate read-only `PREVIEW_MEMBERS_TOKEN` covering the repository for [collaborator verification](https://docs.github.com/en/rest/collaborators/collaborators#check-if-a-user-is-a-repository-collaborator). |
| `invite` | OAuth identity settings and `PREVIEW_INVITES`. Map the preview key to a JSON object whose keys are numeric GitHub user IDs as strings and whose values are expiry times in Unix seconds. |

### Password example

Create a private copy of an app descriptor with `access: password`. Generate the hash interactively, then put the JSON in the gateway Secret. This example targets PR #47 in repository 1 and creates a new Secret. To keep other access modes, update the existing Secret through your secret manager instead.

```powershell
. .\scripts\env.ps1
$hash = python -c "from getpass import getpass; from argon2 import PasswordHasher; print(PasswordHasher().hash(getpass('Preview password ')))"
@{ 'preview-r1-pr47' = $hash } | ConvertTo-Json -Compress | Set-Content -LiteralPath .preview/passwords.json -Encoding ascii
kubectl -n preview-system create secret generic preview-gateway-config --from-file=PREVIEW_PASSWORD_HASHES=.preview/passwords.json
kubectl -n preview-system rollout restart deployment/preview-gateway
kubectl -n preview-system rollout status deployment/preview-gateway
```

Share the password privately. Rotating the hash and restarting the gateway invalidates previous sessions. Treat the generated file as private.

### OAuth and invitations

Register a GitHub OAuth app with the callback `https://auth.preview.example.org/_platform/callback`, substituting the same domain as the gateway. For a local development app use `http://auth.localhost:8080/_platform/callback`. The trusted auth host receives the callback, validates the browser state and transfers a one-use ticket to the original host. GitHub mode checks the immutable user ID and current collaborator permission on every request. A GitHub outage or rate limit can deny access. Invitation mode checks the verified user ID and expiry on every request.

An example invitation record with an intentionally expired timestamp is `{"preview-r1-pr47":{"12345678":1700000000}}`. Replace both the ID and timestamp before use. To revoke an invitation, remove the ID and roll the gateway. A forwarded link alone cannot authenticate another account. Closing the preview removes the route. Reopening generates a new owner key, invalidating old sessions. Cloud cookies use Secure, HttpOnly, SameSite=Lax and host-only scope. Local HTTP cookies work only in the development configuration.

### Optional Cloudflare Quick Tunnel

The dashboard and stable local URLs work without a tunnel. [Cloudflare Quick Tunnels](https://developers.cloudflare.com/tunnel/get-started/quick-tunnels/) are intended for temporary testing. Check current free availability before use. If usage would require payment, leave the preview local. No named tunnel, domain purchase or paid fallback is configured.

Install `cloudflared` on PATH only if needed. With a public demo or password-protected local preview and permission to expose it, run the foreground command.

```powershell
python -m preview share 42
```

The relay binds to a random loopback port. It accepts the single assigned hostname and forces the original PR host upstream. It rejects unexpected origins and stops if the record disappears, ownership changes, the access mode changes or the controller loses contact with Kubernetes. Press Ctrl+C to stop immediately. The local URL remains available. Missing binaries, conflicting Cloudflare configuration and OAuth callback requirements keep sharing local. A temporary URL is public on the internet. Use synthetic data and prefer password protection.
