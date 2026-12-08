# PancakeSlicer

[PancakeSlicer](https://github.com/ZimengXiong/PancakeSlicer) is a 3D printing
slicer with a web UI, built on the OrcaSlicer engine (AGPL-3.0). It runs as the
`pancake` Swarm stack at `https://slicer.ryzhkov.dev`, pinned to homelab, and
sends prints to the Bambu Lab P2S.

It was evaluated on 2026-12-02 at v0.5.8: the image passed the project's own
release check, and flat and curved-top slices of a test model for the P2S both
produced a `.gcode.3mf`. The project is young (started in May 2026, essentially
one author) and releases several times a week, so the image is pinned by digest.

## Access

The application has no user accounts, and whoever opens it can start prints and
heaters. The route is therefore `sso: forward`, with access declared as `slicer`
in `playbooks/vars/authentik.yml`, and `lan_only`, which closes it to the
Cloudflare Tunnel. Away from home it is reached over Nebula.

Like the other Swarm services, port 6868 is also published on both workers. A
machine that the firewall lets reach them directly bypasses Authentik, and
before 2026-12-08 that was enough to upload, slice and send a print. Since then
the server has an access token (`ORCA_WEB_BEARER_TOKEN`, the `pancake_env` key
of `secrets/homelab-pancake.sops.yaml`). Every request that changes something
needs it, either as `Authorization: Bearer <token>` or as the `orca_access`
cookie the UI sets from it; reads, including the camera, stay open.

A browser signed in through Authentik needs nothing more. The route carries the
`pancake-token` middleware (`roles/traefik/templates/pancake-token.yml.j2`,
rendered on the edges as a `0600` file), which sets the `Authorization` header
after `authentik-forwardauth` has let the request through, so the token never
reaches the browser or Authentik. Only direct clients, such as an agent calling
port 6868, send the token themselves. A browser can also be given it with
`/?token=<token>`, which the UI keeps as an HttpOnly cookie for 400 days.

To read the token on the laptop:

```sh
sops -d --extract '["pancake_env"]' secrets/homelab-pancake.sops.yaml | cut -d= -f2-
```

To rotate it, replace the value with `sops secrets/homelab-pancake.sops.yaml`,
then deploy the stack and run `playbooks/traefik.yml`; until both have run,
changes through the route are refused.

The edge reaches the port through the UniFi port group `traefik-homelab-ports`,
which is managed in UniFi, outside Ansible. Removing 6868 from it is the rollback.

## The printer

The P2S is `192.168.50.137` on the IoT VLAN, a fixed lease in UniFi.
`ORCA_WEB_PRINTER_NETWORK` in `stacks/pancake/stack.yml` allows that address
only, so a second printer needs an entry there. Network discovery does not cross
VLANs; the printer is added by address.

The server talks to the printer directly: MQTT on 8883 and FTPS on 990 (both
verified reachable from homelab). Sending prints needs two settings on the
printer's screen, **LAN Only** and **Developer Mode**. LAN Only disconnects the
printer from Bambu's cloud, so the Bambu Handy app and cloud printing stop
working until it is turned off again.

The serial number and access code are entered in the printer's Connection
settings in the web UI. The server stores the code in its data directory; it is
not in this repository.

## Non-planar slicing

Three of the four starter profiles (Everyday, Strong, Fine detail) ship with
Curved tops enabled. Upstream calls non-planar printing experimental and says to
supervise it and check the G-code preview. On 2026-12-02 all four were added to
this instance with the method set to flat layers (`nonplanar_mode` off), so
non-planar printing is a choice made per print. A reset of the library brings
the upstream defaults back.

## Deploy

```sh
ansible-playbook playbooks/swarm.yml --tags stacks -e only=pancake --check --diff
ansible-playbook playbooks/swarm.yml --tags stacks -e only=pancake
ansible-playbook playbooks/authentik.yml
ansible-playbook playbooks/traefik.yml
ansible-playbook playbooks/backup.yml
```

## State and backup

Everything is plain files in `/srv/swarm/pancake/data` on the node labelled
`pin.pancake`, owned by 65532:65532. The hourly Swarm snapshot mirrors it to the
other worker, without the slicing scratch (`jobs`) and the upload cache
(`library/blobs`).

To restore, run `docker service scale pancake_pancake=0`, copy the mirrored
directory back, restore the owner, and scale to 1.

## Verify

```sh
curl -fsS http://192.168.70.223:6868/api/healthz   # "artifact_state":"qualified"
curl -sS -o /dev/null -w '%{http_code}\n' https://slicer.ryzhkov.dev/   # 302 to Authentik
# 401 access_token_required: a change without the token is refused.
curl -sS -X POST -H 'Content-Type: application/json' -d '{}' http://192.168.70.223:6868/api/printer-connections/test
```
