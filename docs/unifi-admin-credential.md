# UniFi console admin credential

Automation reaches the UDM Pro through the `unifi` command from homelab-cli,
which logs in with the console's login-cookie flow as the local super admin
`claude` (id `ade49637-6329-4fe9-9112-0d52d4fc2bde`, role `Super Admin`). A
UniFi Site Manager API key does not work against this console.

## Where the credential lives

The live copy of the `claude` password is the GNOME keyring entry with service
`unifi-local` on gaming-pc (omarchy-pc) and on the laptop, and nowhere else.
Those two machines are the only places UniFi work is done from.

`secrets/unifi-admin.sops.yaml` (`UNIFI_USER`, `UNIFI_PASSWORD`) holds a
durable, age-encrypted copy of the same password, so the account is not lost
with a keyring. Nothing deploys it. To restore a keyring entry, decrypt it on
a machine that holds the age key and store it with `secret-tool store` under
service `unifi-local`, passing the value on stdin. If the password is ever
changed in the console, re-encrypt this file in the same change.

## Worker hosts have no UniFi access

The agent worker hosts (agent-a, agent-b) deliberately have no UniFi
credential of any kind. This was decided on 2026-12-09. The Agents zone
(VLAN 130) cannot reach the console in any case: Agents to Gateway allows only
DHCP, NTP, DNS and ICMP, and nothing in Internal. The super admin must never
be installed on a worker host.

A read-only local account for the workers (`agents-readonly`, with a dedicated
network-read-only role) was created and verified on the same day and then
deleted together with its role once the decision was made; its encrypted
password was never merged. The network poller's own read-only account,
`unpoller` with role `Homelab monitoring`, is separate and is documented in
`roles/observability_unifi/README.md`.
