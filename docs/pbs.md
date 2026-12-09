# Proxmox guest backups

## Where PBS runs

PBS 4.2.15 runs in Debian 13 VM 109 (`pbs`, `192.168.1.4:8007`) on proxmox-a (`hp-elite-mini-01`, `192.168.1.5`). The VM isolates PBS packages and services from PVE. It has four vCPUs, 6 GiB RAM and a 16 GiB boot disk on `local-lvm`. Proxmox-b is `hp-workstation-01` at `192.168.1.29`. Both nodes use the cluster-wide PBS storages `pbs-guests` and `pbs-normandy`. Both point to the same datastore and use the same encryption key.

The NAS holds the backup data. PVE storage `pbs-disks` mounts `192.168.40.40:/var/nfs/shared/services_backup/pbs-vm` over hard NFSv3. It holds `images/109/vm-109-disk-0.qcow2`, a thin 1 TiB virtual disk. PBS sees that disk as ext4 mounted by UUID at `/srv/pbs` with `relatime`. Datastore `pve` is at `/srv/pbs/pve`. Each PBS systemd service requires the mount and checks that the path is mounted. The VM is the sole writer to the virtual disk. The NAS export ACL stayed in place. Hosts allowed to write to the parent NAS share still have filesystem-level access to the image, independent of PBS ACLs.

Direct NFS failed the ownership check with `Operation not permitted`. A file created by the PBS `backup` user appeared as UID 977/GID 988, and a read did not refresh its deliberately old access time in the client-side probe. PBS passed its access-time check on ext4. The virtual-disk design still depends on the NAS for I/O and availability. A hard NFS outage can stall the VM's datastore I/O. The guest images and backups are on separate physical storage, so a lost PVE boot disk or `tank` does not take the PBS restore points with it.

## Configuration and recovery

The VM was cloned from `9000`. Use the equivalent `9001` template if rebuilding on proxmox-b. The VM uses `vmbr0` and a static address outside the UniFi DHCP pool. PBS was installed as `proxmox-backup-server` from the signed Trixie `pbs-no-subscription` repository. The package's enterprise source is disabled. The qemu-guest-agent is installed. The data drive uses serial `pbs-datastore`, discard and an I/O thread, with `backup=0`. The PBS jobs exclude VM 109. A separate NAS job backs up its OS and EFI disks, including `/etc/proxmox-backup` on the OS disk. It starts on host boot and has PVE deletion protection.

The data filesystem was initialized once with `mkfs.ext4 -L pbs-datastore -m 0 -i 524288 -E nodiscard`. When reusing the NAS disk, skip filesystem initialization. Follow the failed-node procedure below before attaching the existing image to a replacement VM. Identify its ext4 UUID with `lsblk -f`. Mount it at `/srv/pbs` by UUID. Install the following drop-in as `datastore.conf` under both `/etc/systemd/system/proxmox-backup.service.d/` and `/etc/systemd/system/proxmox-backup-proxy.service.d/`, then reload systemd.

```ini
[Unit]
RequiresMountsFor=/srv/pbs
ConditionPathIsMountPoint=/srv/pbs
```

When rebuilding PBS configuration from scratch, register the existing directory with `proxmox-backup-manager datastore create pve /srv/pbs/pve --reuse-datastore true`. A VM restored from the NAS OS backup already has its saved datastore configuration. To rebuild the cluster credential, use `pve@pbs!cluster`. Both `pve@pbs` and its token have only `DatastoreBackup` on `/datastore/pve`. Recreating the same token ID preserves the auth ID on existing groups. Supply its new secret to PVE through the password prompt. After restoring an older OS backup, check whether the saved TLS pin and token still match the PVE storage configuration.

### Recover VM 109 on proxmox-b

**The datastore image must never appear in two VM configurations, including unused disk entries.** A second writer can corrupt ext4. Fence proxmox-a and confirm it is powered off before changing ownership. Confirm the surviving cluster has quorum with `pvecm status`.

Run on proxmox-b to transfer ownership of the existing VM 109 configuration.

```sh
mv /etc/pve/nodes/hp-elite-mini-01/qemu-server/109.conf /etc/pve/nodes/hp-workstation-01/qemu-server/
qm set 109 --onboot 0
pvesm path pbs-disks:109/vm-109-disk-0.qcow2
```

Restore the latest VM 109 archive from `nas-backup` to an unused temporary VMID with `qmrestore <archive-volume-id> <temporary-vmid> --storage local-lvm --unique 1 --start 0`. Run `qm set <temporary-vmid> --onboot 0 --protection 0` and keep it stopped. Confirm the active config has restored `scsi0` and `efidisk0` and no datastore reference. PVE comments out the excluded `scsi1` entry when restoring. With VM 109 stopped, save its moved config outside `/etc/pve`. Edit the moved config to remove the old `scsi0`, `efidisk0` and `ide2` entries without issuing any volume deletion commands. Those local volumes live on proxmox-a. Keep the existing `scsi1` entry. Move the restored disks into VM 109 and recreate the cloud-init drive.

```sh
qm disk move <temporary-vmid> scsi0 --target-vmid 109 --target-disk scsi0
qm disk move <temporary-vmid> efidisk0 --target-vmid 109 --target-disk efidisk0
qm set 109 --ide2 local-lvm:cloudinit
```

If using a separate replacement config, first stop VM 109, run `qm set 109 --onboot 0` on its owning node, lift the VM's protection with `qm set 109 --protection 0` (PVE refuses to remove a drive from a protected VM), and detach `scsi1` with `qm set 109 --delete scsi1`. Remove any resulting `unusedN` reference by editing the stopped VM's config directly. Deleting an unused disk through PVE can delete the image itself. If the old config cannot be updated, use the fenced config move above. Attach the existing volume to the replacement with `backup=0`, discard, an I/O thread and serial `pbs-datastore`.

Before starting PBS, check that `grep -lE '^[[:alnum:]]+: .*pbs-disks:109/vm-109-disk-0\.qcow2([,[:space:]]|$)' /etc/pve/nodes/*/qemu-server/*.conf` lists just the intended config. Reclaim `192.168.1.4` after the old instance is offline. Check that `/srv/pbs` is mounted and both PVE storages can list snapshots before re-enabling automatic startup. If using a new VMID, update the PBS guest exclusion and the NAS OS backup job.

### Encryption key and TLS pin

PVE generated one client encryption key before the first backup. Both nodes use `/etc/pve/priv/storage/pbs-guests.enc` from the cluster filesystem. The PBS server does not need the client key for storage or ciphertext verification.

The offsite bundle includes `pbs-recovery.tar.age`. It contains `pbs-guests.enc` and `pbs-tls-fingerprint.txt`. The inner archive was age-encrypted on proxmox-a to the existing recovery recipient before it was sent to `/mnt/backup/offsite/contributed/`. The existing bundle job includes that directory. The December 9 10:34 Pacific bundle reached Google Drive and OCI. Both copies matched the NAS SHA-256 (`9d48d2fff70042307b7350784b53c14f5502646f6a7e49584d39f67571a37a02`). The outer ciphertext was verified against both remote copies. Igor owns capsule refresh after a PBS TLS certificate or PVE encryption key change. Read the new fingerprint on PBS over a trusted connection with `proxmox-backup-manager cert info` and update both PVE storage pins. On a PVE node, package the current `pbs-guests.enc` with a `pbs-tls-fingerprint.txt` containing the verified fingerprint. Encrypt the tar stream with `age -r` to the configured offsite recovery recipient before copying it off the node. Atomically replace `/mnt/backup/offsite/contributed/pbs-recovery.tar.age` as the offsite bundle account and run `homelab-offsite-bundle --stage-only`.

The offline round trip is deferred to Igor. Retrieve the identity from Vaultwarden or paper and open the outer bundle as described in [The offsite bundle](offsite-bundle.md). Run the following from the extracted bundle in a Bash shell on a trusted machine with `age` and `proxmox-backup-client`. Compare the displayed key fingerprint with the active PVE key fingerprint. Compare the recorded TLS fingerprint with the certificate on PBS.

```sh
(
  set -euo pipefail
  umask 077
  verify_dir=$(mktemp -d)
  trap 'rm -rf "$verify_dir"' EXIT
  age -d -i /secure/path/homelab-recovery.key ./pbs-recovery.tar.age |
      tar -xf - -C "$verify_dir"
  proxmox-backup-client key show "$verify_dir/pbs-guests.enc"
  cat "$verify_dir/pbs-tls-fingerprint.txt"
)
```

Use the recovered key as `--encryption-key /secure/path/pbs-guests.enc` when adding the PVE storage. Compare the escrowed TLS fingerprint with the certificate on the surviving PBS VM before connecting. The original snapshots require the recovered client key. The TLS pin identifies the server presenting them. Use the same client key on the `pbs-normandy` storage, which has `--namespace normandy`.

## Schedule and retention

| PVE job | Guests | Schedule | Retention |
|---|---|---|---|
| `nightly-pbs-guests` | All guests and templates except PBS VM 109 and Normandy VM 202 | Daily 02:30 | Seven daily and four weekly points in the root namespace. Prune daily at 03:30. |
| `weekly-pbs-normandy` | VM 202 system disk | Sunday 03:15 | Four weekly and three monthly points in `normandy`. Prune Sunday at 04:00. |
| `weekly-nas-pbs-os` | VM 109 OS and EFI disks | Sunday 05:30 | Four weekly archives on `nas-backup`, independent of PBS. |

All jobs request snapshot mode. The two PBS jobs leave pruning to PBS. PBS verifies unverified snapshots across both namespaces on Saturday at 04:30 with four read threads and re-verifies snapshots after 30 days. GC runs Sunday at 04:30. All times are in `America/Los_Angeles`.

The nightly PBS job uses sparse local `tank` for VM fleecing on both nodes. Available space at setup was about 1.30 TiB on proxmox-a and 519 GiB on proxmox-b. Proxmox-a's `local-lvm` had about 111 GiB free and the nightly job includes a 192 GiB VM disk. The Normandy job uses proxmox-b's `local-lvm`, with about 107 GiB free at setup for its 100 GiB system disk. Fleecing holds pre-write blocks on local storage while a backup catches up. During a NAS outage, the PBS datastore's hard NFS mount can stall. Running VM writes to backed-up blocks can continue while fleecing has capacity and local I/O works. If local space runs out, guest writes or the backup can still be affected. Fleecing applies only to VMs and cannot keep backups or restores available during the outage.

The first independent OS archive was `nas-backup:backup/vzdump-qemu-109-2026_12_09-12_47_06.vma.zst` (681,073,145 bytes). The job included `scsi0` and `efidisk0` and skipped `scsi1` (`backup=no`).

On December 9, both PBS schedules were enabled after the restores and PBS verification. The old `nightly-all-guests` job was disabled. Both PVE schedulers reported active, and both nodes could list both PBS storages. The legacy dump directory still measured 2,458,974,451,211 bytes including sidecars. The disabled legacy job is the rollback configuration. To roll back, disable `nightly-pbs-guests` and `weekly-pbs-normandy`, then enable `nightly-all-guests` with `pvesh set /cluster/backup/<job-id> --enabled <0|1>`. Recheck `pvesh get /cluster/backup` before the next 02:30 run.

VM 202 has a rebuildable LUKS system disk. The incremental test reported 2.6 GiB dirty after 83 minutes, and ciphertext compresses poorly. Weekly system-disk snapshots reduce how many versions of those changed blocks stay live. The other disk is excluded with `backup=0`, and `normandy-backup.timer` separately captures application data daily. The namespace gives VM 202 its own retention policy while keeping chunk deduplication datastore-wide.

PBS pruning removes snapshot indexes first. GC reclaims chunks after the access-time grace period. Use both allocated and apparent bytes to measure the datastore without counting spare capacity in the virtual disk.

```sh
sudo du -sB1 /srv/pbs/pve
sudo du -sb /srv/pbs/pve
sudo proxmox-backup-manager garbage-collection status pve
```

### Cutover measurements

The legacy archive baseline was 210,847,909,315 bytes for the latest set across 16 guests and templates (196.37 GiB). The 176 archives covering eleven points per guest totalled 2,458,973,826,941 bytes (2.24 TiB). The other files in the 528-file dump directory were sidecars. An empty PBS datastore allocated 269,561,856 bytes before the first guest backup.

| Measurement | Bytes | GiB |
|---|---:|---:|
| PBS after one full set | 205,565,161,472 | 191.45 |
| PBS after two full sets | 213,840,875,520 | 199.15 |
| Incremental allocated growth | 8,275,714,048 | 7.71 |
| Legacy latest two sets | 421,676,445,422 | 392.72 |
| PBS eleven equal-sized points, short-interval projection | 288,322,301,952 | 268.52 |

Both passes used `vzdump --all 1 --exclude 109 --mode snapshot --storage pbs-guests --prune-backups keep-all=1` in parallel on the two nodes. The seed took 1h 24m 58s on proxmox-a and 1h 10m 58s on proxmox-b. The second pass took 4m 05s and 3m 01s respectively. The PVE inventory reported the same encryption key fingerprint for all 32 snapshots. PVE used QEMU dirty bitmaps for running VMs. LXC backups reused chunks after scanning the container filesystem.

The two legacy sets occupied 1.97× the allocated space of the two PBS sets. The eleven-point PBS figure multiplies the same-day increment by ten and adds the seed. The old archive inventory occupies 8.53× that short-interval projection. Actual daily and weekly churn and the separate Normandy cadence will determine the mature retention size. Measure again after the two retention policies fill and PBS finishes a post-prune GC. The first GC reported a 4.84× factor, the ratio of 961.36 GiB referenced by the indexes to 198.64 GiB in stored chunks. This PBS metric includes the effects of compression and sparse data.

## Restore drill

The restore drill used both second-pass snapshots and unused VMIDs on proxmox-b. Automatic startup was disabled and the guests' NICs were removed before boot.

```sh
qmrestore pbs-guests:backup/vm/102/2026-12-09T20:02:00Z 9102 \
  --storage local-lvm --unique 1 --start 0
qm set 9102 --delete net0,ide2 --boot order=scsi0 --onboot 0
qm start 9102
qm guest cmd 9102 get-osinfo
qm guest cmd 9102 network-get-interfaces

pct restore 9110 pbs-guests:backup/ct/110/2026-12-09T20:02:55Z \
  --storage local-lvm --unique 1 --start 0
pct set 9110 --delete net0 --onboot 0
pct start 9110
pct exec 9110 -- cat /etc/os-release
pct exec 9110 -- ip link show
```

Black Pearl's VM disk restore read 32 GiB in 69.91 seconds. The QEMU agent reported Debian 12 and only loopback. The healthcheck container restore processed 131.41 MiB in 1.8 seconds. The container booted Alpine 3.23.8 with only loopback. Both jobs used the saved client encryption key. Both test guests were removed after shutdown.

The earlier restore of VM 108 to VMID 9108 on proxmox-a also completed its 16 GiB disk in 18.51 seconds. Its isolated boot returned `Guest agent did not answer on isolated boot` in the allotted time. The drill removed that guest and used Black Pearl for the successful OS-level VM check.

## Verification and cutover

`proxmox-backup-manager verify-job run pve-verify` verified 32 snapshots across 16 groups in 35m 23s. It finished `TASK OK`. Verification job identifier: `UPID:pbs:00003301:00002936:00000021:6B19B40F:verificationjob:pve\x3apve\x2dverify:root@pam:`.

`proxmox-backup-manager garbage-collection start pve` passed the atime safety check and finished `TASK OK`. It scanned 100,043 stored chunks and removed zero. After verification and GC, the two VM 202 snapshots were moved into `normandy` with PBS's `move-group` API. Both retained their verification status and the cluster token as owner. PVE listed 30 encrypted snapshots through `pbs-guests` and two through `pbs-normandy` before the schedule switch.

## Follow-ups

- Failure notifications are deferred. The existing relay accepts a shared bearer token over HTTP. Both PVE nodes have Nebula, but VM 109 only has a LAN interface. PBS needs an encrypted path to the relay or a scoped alternative before wiring both products to it.
- Move `pbs-vm` to a dedicated NAS export restricted to the two PVE node IPs. Homelab currently has write and delete access to the image through the parent export.
- The last successful phone delivery was November 23, 2026. Phone delivery repair is outside this rollout.

## Backblaze B2 plan

Use a private B2 bucket and a scoped application key for a second, native S3-backed PBS datastore, `pve-b2`. Keep `pve` on the NAS for local restores. PBS 4.2 supports the S3 backend. Provision a dedicated 64 GiB ext4 cache volume. Configure `s3.<region>.backblazeb2.com` in PBS with the bucket's region and path-style addressing. Give the key list, read, write and delete access for that bucket. Enable `listAllBucketNames` if the endpoint's bucket discovery needs it. If B2 rejects conditional PUT requests, enable `skip-if-none-match-header` for this endpoint. [B2 app-key documentation](https://www.backblaze.com/docs/cloud-storage-s3-compatible-app-keys), [PBS Backblaze compatibility patch](https://lore.proxmox.com/all/20250806160129.649607-1-c.ebner%40proxmox.com/)

Add a local pull sync from `pve` to `pve-b2` with `--encrypted-only true`, leaving `--remove-vanished false`. Run a verified seed and a subsequent incremental sync before setting a daily schedule. Use the same per-namespace retention on the destination and schedule its prune and GC separately. Let PBS manage live objects and set a B2 lifecycle policy for superseded versions only. Escrow the bucket location and scoped key in the offsite bundle.

```sh
proxmox-backup-manager datastore create pve-b2 /srv/pbs-b2-cache \
  --backend type=s3,client=b2,bucket=BUCKET
proxmox-backup-manager sync-job create pve-to-b2 --store pve-b2 \
  --remote-store pve --max-depth 7 --encrypted-only true \
  --verified-only true --remove-vanished false
proxmox-backup-manager sync-job run pve-to-b2
```

The pilot should test listing, chunk uploads, verification, pruning and GC with the destination application key. On a fresh PBS installation, register the same bucket and datastore name with a clean cache and `--reuse-datastore true`. Use `--overwrite-in-use true` only after fencing the old PBS writer. Restore a VM and an LXC with the escrowed client key and record elapsed time and bytes read. Check B2's usage meter after the seed, one week and the first full retention cycle. Include a large VM in the pilot to establish that read retries and elapsed recovery time are acceptable. Once the verified seed and restore drill pass, schedule encrypted-only sync daily after the PVE backup window and set `--verified-only false` so daily copies do not wait for the weekly source verification. Schedule destination verification monthly. Track verification and recovery traffic against B2's included egress.

An rclone copy of the filesystem datastore is a workable fallback only from a consistent snapshot or an offline datastore. A live directory sync can publish indexes without their chunks or propagate deletes while PBS prunes and runs GC. A fallback run would take a quiesced filesystem snapshot, copy chunks and metadata from that fixed view, keep prior versions, then download a complete copy onto POSIX storage before reattaching it to PBS and testing restores. Native S3 is recommended because PBS owns consistency, deduplication, retention and recovery at both ends.

At the requested budgeting rate, multiply stored decimal TB by $6 per month. Backblaze posts $6.95/TB-month with the first 10 GB free. [Backblaze pricing](https://www.backblaze.com/cloud-storage/pricing)
 Superseded versions and retained points affect the bill. The two measured sets total 213.30 GB of apparent datastore data, about $1.28/month at $6/TB or $1.48/month at $6.95/TB. The eleven-point short-interval scenario is 287.66 GB apparent, about $1.73 or $2.00/month respectively. Use the B2 usage meter for the actual bill. [PBS S3 datastore documentation](https://pbs.proxmox.com/docs/storage.html#datastores-with-s3-backend)

The rollout created no B2 bucket, sync job or upload. Keep the legacy NAS images until the B2 recovery drill and at least one full NAS retention cycle pass, unless space is needed earlier. To reclaim space after that, review the original snapshot inventory and remove only explicitly approved legacy generations after preserving any images needed for rollback. The PVE host-configuration backup is a separate recovery path.
