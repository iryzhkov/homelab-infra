# PlantUML diagrams for the agent fleet

The `uml` Swarm stack gives agents a diagram tool. Agents render PlantUML, look
at the image and keep useful diagrams under a stable name.

| Name | Service | Port | What |
| --- | --- | --- | --- |
| `https://uml.ryzhkov.dev` | `uml_plantuml` | 8094 | The upstream PlantUML server and its web editor; stateless |
| `https://mcp-uml.ryzhkov.dev/mcp` | `uml_mcp` | 8180 | The [uml-mcp](https://github.com/iryzhkov/uml-mcp) streamable-HTTP MCP endpoint |
| `https://mcp-uml.ryzhkov.dev/` | `uml_mcp` | 8180 | Saved diagrams; `/d/<name>[.svg\|.png\|.puml][?rev=N]` |

The MCP renders through `http://plantuml:8080` on the stack's own overlay
network, not through Traefik. Its tools and the `!include_saved` syntax are
described in the uml-mcp README. chaldea-fleet-config registers the endpoint as
`uml` for Claude Code, Codex and OpenCode on the agent hosts.

## Access

Both names have no authentication, by Igor's decision (2026-11-28). Anyone on the
LAN can read, overwrite and hide saved diagrams. The safeguards are:

- Both routes are `lan_only` (docs/traefik-routing.md). The negated Cf-Ray
  match keeps the Cloudflare Tunnel connectors out. There is no public DNS
  record. AdGuard's `*.ryzhkov.dev` wildcard resolves the names on the LAN.
- uml-mcp accepts only the `Host` `mcp-uml.ryzhkov.dev`, `localhost` and
  `127.0.0.1` on its MCP endpoint. This blocks DNS rebinding through a browser.
- uml-mcp never deletes a revision. Delete only hides a diagram. Every
  revision is in the hourly snapshot.
- The server instructions tell agents never to put secrets in a diagram.
- PlantUML runs with `PLANTUML_SECURITY_PROFILE=SANDBOX`. The standard library
  and `!theme` still work, but URL and file includes are refused, so the server
  is not an open fetch proxy on homelab. Shared fragments use uml-mcp's
  `!include_saved` instead.
- uml-mcp limits one render to 64 includes and 1 MiB of expanded source. Pages
  and served diagrams carry a restrictive Content-Security-Policy and `nosniff`,
  because this host is same-site with the Authentik-protected services.

The edge reaches the ports through the UniFi port group `traefik-homelab-ports`
(7ba14ba7-6dc0-4efe-ba5a-64287f2ffe1b), which is managed in UniFi, outside
Ansible. TCP 8094 and 8180 were appended to it on 2026-11-28; readback showed no
other member changed. Rollback removes only those two. Like the other Swarm
stacks, `traefik-normandy-ports` does not carry these ports. Traefik's normandy
backends therefore stay marked down, and requests reach the tasks through
homelab's routing mesh.

## Deploy

```sh
ansible-playbook playbooks/swarm.yml --tags stacks -e only=uml --check --diff
ansible-playbook playbooks/swarm.yml --tags stacks -e only=uml
ansible-playbook playbooks/traefik.yml --check --diff
ansible-playbook playbooks/traefik.yml
ansible-playbook playbooks/backup.yml
```

`stacks/uml/swarm-prepare.yml` creates `/srv/swarm/uml/data`, owned by UID and
GID 10001 with mode 0700. That is the uml-mcp user.

## State and backup

The only state is uml-mcp's SQLite database `/srv/swarm/uml/data/diagrams.sqlite3`
(WAL mode) on the node labelled `pin.uml`. The hourly Swarm snapshot takes an
online SQLite backup of it, keeps 48 and mirrors them to the other worker. The
PlantUML service has no state.

To restore, stop the service with `docker service scale uml_mcp=0`. Replace
`diagrams.sqlite3` with the unpacked snapshot and delete any `diagrams.sqlite3-wal`
and `-shm` files beside it. Restore owner 10001:10001, then scale the service back to 1.

## Updating

PlantUML: take the new `plantuml/plantuml-server:jetty` digest and edit it in
`stacks/uml/stack.yml`. Also update the digest in uml-mcp's CI
(`.github/workflows/ci.yml`), so its integration tests use the same server.

uml-mcp: build the merged commit on homelab and push it to the Forgejo registry
under its final name. A local-only tag is pruned by the weekly `docker-update`.

```sh
git -C ~/build clone https://github.com/iryzhkov/uml-mcp uml-mcp-COMMIT   # or copy a git archive
cd ~/build/uml-mcp-COMMIT && git checkout COMMIT
docker build -t git.ryzhkov.dev/igor/uml-mcp:COMMIT .
docker push git.ryzhkov.dev/igor/uml-mcp:COMMIT
docker inspect --format '{{index .RepoDigests 0}}' git.ryzhkov.dev/igor/uml-mcp:COMMIT
```

Pin `COMMIT@sha256:DIGEST` in `stacks/uml/stack.yml`, then redeploy. The
repository is private, so cloning on homelab needs a credential. Copying a
`git archive` of the commit there works without one.

## Verify

```sh
curl -fsS https://mcp-uml.ryzhkov.dev/healthz
curl -fsS -o /dev/null -w '%{http_code}\n' https://uml.ryzhkov.dev/favicon.ico
```

Calling `render_diagram` from an agent should return an image.
