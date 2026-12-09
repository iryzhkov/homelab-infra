# Proxmox guest backups

## Where PBS runs

PBS 4.2.15 runs in Debian 13 VM 109 (`pbs`, `192.168.1.4:8007`) on proxmox-a (`hp-elite-mini-01`, `192.168.1.5`). The VM isolates PBS packages and services from PVE. It has four vCPUs, 6 GiB RAM and a 16 GiB boot disk on `local-lvm`. Proxmox-b is `hp-workstation-01` at `192.168.1.29`. Both nodes use the cluster-wide PBS storage `pbs-guests`.

The NAS holds the backup data. PVE storage `pbs-disks` mounts `192.168.40.40:/var/nfs/shared/services_backup/pbs-vm` over hard NFSv3. It holds `images/109/vm-109-disk-0.qcow2`, a thin 1 TiB virtual disk. PBS sees that disk as ext4 mounted by UUID at `/srv/pbs` with `relatime`. Datastore `pve` is at `/srv/pbs/pve`. Each PBS systemd service requires the mount and checks that the path is mounted. The VM is the sole writer to the virtual disk. There is no NAS export ACL change.

Direct NFS failed the ownership check with `Operation not permitted`. A file created by the PBS `backup` user appeared as UID 977/GID 988, and a read did not refresh its deliberately old access time in the client-side probe. PBS passed its access-time check on ext4. The virtual-disk design still depends on the NAS for I/O and availability. A hard NFS outage can stall the VM's datastore I/O. The guest images and backups are on separate physical storage, so a lost PVE boot disk or `tank` does not take the PBS restore points with it.

## Configuration and recovery

The VM was cloned from `9000`. Use the equivalent `9001` template if rebuilding on proxmox-b. The VM uses `vmbr0` and a static address outside the UniFi DHCP pool. PBS was installed as `proxmox-backup-server` from the signed Trixie `pbs-no-subscription` repository. The package's enterprise source is disabled. The qemu-guest-agent is installed. The data drive uses serial `pbs-datastore`, discard and an I/O thread, with `backup=0`. The VM is excluded from its own backup job. It starts on host boot and has PVE deletion protection.

The data filesystem was initialized once with `mkfs.ext4 -L pbs-datastore -m 0 -i 524288 -E nodiscard`. When reusing the NAS disk, skip filesystem initialization. Attach the existing image exclusively to the replacement PBS VM and identify its ext4 UUID with `lsblk -f`. Mount it at `/srv/pbs` by UUID. Install the following drop-in as `datastore.conf` under both `/etc/systemd/system/proxmox-backup.service.d/` and `/etc/systemd/system/proxmox-backup-proxy.service.d/`, then reload systemd.

```ini
[Unit]
RequiresMountsFor=/srv/pbs
ConditionPathIsMountPoint=/srv/pbs
```

Register the existing directory with `proxmox-backup-manager datastore create pve /srv/pbs/pve --reuse-datastore true`. If proxmox-a is down, fence it before attaching the image on proxmox-b. Verify the volume path with `pvesm path pbs-disks:109/vm-109-disk-0.qcow2`. Bring up a replacement with an unused management IP or reclaim `192.168.1.4` after the old VM is offline. Recreate the backup account and ACLs if rebuilding PBS configuration. PVE uses `pve@pbs!cluster`. Both `pve@pbs` and its token have only `DatastoreBackup` on `/datastore/pve`. Recreating the same token ID preserves the auth ID on the existing groups. Supply its new secret to PVE through the password prompt. If a fresh installation creates a new TLS certificate, read its fingerprint on that server with `proxmox-backup-manager cert info` over a trusted connection, update PVE and refresh the escrow capsule.

### Encryption key and TLS pin

PVE generated one client encryption key before the first backup. Both nodes use `/etc/pve/priv/storage/pbs-guests.enc` from the cluster filesystem. The PBS server does not need the client key for storage or ciphertext verification.

The offsite bundle includes `pbs-recovery.tar.age`. It contains `pbs-guests.enc` and `pbs-tls-fingerprint.txt`. The inner archive was age-encrypted on proxmox-a to the existing recovery recipient before it was sent to `/mnt/backup/offsite/contributed/`. The existing bundle job includes that directory. The December 9 10:34 Pacific bundle reached Google Drive and OCI. Both copies matched the NAS SHA-256 (`9d48d2fff70042307b7350784b53c14f5502646f6a7e49584d39f67571a37a02`). The outer ciphertext was verified against both remote copies. The offline recovery identity was not used during rollout. Recover the outer bundle and age identity as described in [The offsite bundle](offsite-bundle.md), then unpack the inner archive in a private working directory.

```sh
umask 077
mkdir -m 0700 pbs-recovery
age -d -i /secure/path/homelab-recovery.key pbs-recovery.tar.age |
    tar -xf - -C pbs-recovery
proxmox-backup-client key show pbs-recovery/pbs-guests.enc
```

Use the recovered key as `--encryption-key /secure/path/pbs-guests.enc` when adding the PVE storage. Compare the escrowed TLS fingerprint with the certificate on the surviving PBS VM before connecting. The key, rather than the old TLS pin, is what an original snapshot requires for decryption.

## Schedule and retention

The PVE job `nightly-pbs-guests` uses snapshot mode at 02:30 Pacific and excludes VM 109. PBS retains up to seven daily and four weekly points per guest by pruning at 03:30. PBS verifies new and expiring snapshots on Saturday at 04:30, revisiting prior successes after 30 days. GC runs Sunday at 04:30. All times are in `America/Los_Angeles`. The PVE job leaves retention to PBS. The legacy `nightly-all-guests` job is retained as the rollback configuration. To roll back, first disable `nightly-pbs-guests` and then enable `nightly-all-guests` with `pvesh set /cluster/backup/<job-id> --enabled <0|1>`. Recheck `pvesh get /cluster/backup` before the next 02:30 run.

VM 202's encrypted system disk is expensive to seed. Its other disk remains `backup=0`, and the daily Normandy application dump is separate. The schedule keeps VM 202 in the same daily job initially so its daily snapshot and change rate are observable. If its retained chunks dominate growth, move it to a weekly job with a separate namespace and weekly retention while keeping the daily application dump.

PBS pruning removes snapshot indexes first. GC reclaims chunks after the access-time grace period. Use both allocated and apparent bytes to measure the datastore without counting spare capacity in the virtual disk.

```sh
sudo du -sB1 /srv/pbs/pve
sudo du -sb /srv/pbs/pve
sudo proxmox-backup-manager garbage-collection status pve
```

### Cutover measurements

The legacy archive baseline was 210,847,909,315 bytes for the latest set across 16 guests and templates (196.37 GiB). The 176 archives covering eleven points per guest totalled 2,458,973,826,941 bytes (2.24 TiB). The other files in the 528-file dump directory were sidecars. An empty PBS datastore allocated 269,561,856 bytes before the first guest backup.

## Backblaze B2 plan

Use a private B2 bucket and a scoped application key for a second, native S3-backed PBS datastore, `pve-b2`. Keep `pve` on the NAS for local restores. PBS 4.2 supports the S3 backend. Provision a dedicated 64 GiB ext4 cache volume. Configure `s3.<region>.backblazeb2.com` in PBS with the bucket's region and path-style addressing. Give the key list, read, write and delete access for that bucket. Enable `listAllBucketNames` if the endpoint's bucket discovery needs it. If B2 rejects conditional PUT requests, enable `skip-if-none-match-header` for this endpoint. [B2 app-key documentation](https://www.backblaze.com/docs/cloud-storage-s3-compatible-app-keys), [PBS Backblaze compatibility patch](https://lore.proxmox.com/all/20250806160129.649607-1-c.ebner%40proxmox.com/) Add a local pull sync from `pve` to `pve-b2` with `--encrypted-only true`, leaving `--remove-vanished false`. Run a verified seed and a subsequent incremental sync before setting a daily schedule. Put prune and GC on the destination on a separate schedule. Let PBS manage live objects and set a B2 lifecycle policy for superseded versions only. Escrow the bucket location and scoped key in the offsite bundle.

```sh
proxmox-backup-manager datastore create pve-b2 /srv/pbs-b2-cache \
  --backend type=s3,client=b2,bucket=BUCKET
proxmox-backup-manager sync-job create pve-to-b2 --store pve-b2 \
  --remote-store pve --encrypted-only true --verified-only true --remove-vanished false
proxmox-backup-manager sync-job run pve-to-b2
```

The pilot should test listing, chunk uploads, verification, pruning and GC with the destination application key. On a fresh PBS installation, register the same bucket and datastore name with a clean cache and `--reuse-datastore true`. Use `--overwrite-in-use true` only after fencing the old PBS writer. Restore a VM and an LXC with the escrowed client key and record elapsed time and bytes read. Check B2's usage meter after the seed, one week and the first full retention cycle. Before scheduling verified-only sync daily, set a daily source verification job or enable `verify-new`, then place sync after that verification window. Include a large VM in the pilot to establish that read retries and elapsed recovery time are acceptable.

An rclone copy of the filesystem datastore is a workable fallback only from a consistent snapshot or an offline datastore. A live directory sync can publish indexes without their chunks or propagate deletes while PBS prunes and runs GC. A fallback run would take a quiesced filesystem snapshot, copy chunks and metadata from that fixed view, keep prior versions, then download a complete copy onto POSIX storage before reattaching it to PBS and testing restores. Native S3 is recommended because PBS owns consistency, deduplication, retention and recovery at both ends.

At the requested budgeting rate, multiply stored decimal TB by $6 per month. [Backblaze's posted pay-as-you-go rate](https://www.backblaze.com/cloud-storage/pricing) is $6.95/TB-month with the first 10 GB free. Superseded versions and retained points affect the bill. Use PBS apparent bytes as a starting estimate and the B2 usage meter for the actual bill. [PBS S3 datastore documentation](https://pbs.proxmox.com/docs/storage.html#datastores-with-s3-backend)

Keep the legacy NAS images until the B2 recovery drill and at least one full NAS retention cycle pass, unless space is needed earlier. To reclaim space after that, review the original snapshot inventory and remove only explicitly approved legacy generations after preserving any images needed for rollback. The PVE host-configuration backup is a separate recovery path.
