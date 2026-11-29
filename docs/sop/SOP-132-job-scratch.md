# SOP-132: Job scratch on GPU nodes (each job's private `/tmp`)
**Status:** proved 2026-10-21 ([ops log](../ops-log/2026-10-21-douglas1-setup.md))

## Purpose
- **Each GPU node's own NVMe is its scratch disk.** douglas1 has a 4 TB one, fitted on 2026-10-20 (plan D5). It's formatted once (XFS) and mounted at `/scratch`.
- **Every job gets a private `/tmp` there, and its own fresh `/dev/shm`**, via Slurm's `namespace/tmpfs` plugin (`/etc/slurm/job_container.conf`). Both are deleted when the job ends.
- This means:
  - jobs never fill the node's 70 GB system disk
  - one customer's job can't see another's temporary files, even on the same node at the same time
  - jobs get fast local space for datasets, checkpoints and compile caches
- **Logins adopted into a job** (`pam_slurm_adopt`, SOP-155) join its namespace, so they see the job's `/tmp`.
- Slurm reports `/scratch` as the node's temporary space (`TmpFS`), so jobs can ask for it with `--tmp`.
- **Limits (XFS quotas, since 2026-11-28):** `scratch_gib_per_gpu` (350 GiB on douglas1: 10 × 350 GiB is 3.42 of the disk's 3.64 TiB) for each GPU, two ways:
  - **Each user** may use that much per GPU they can hold at once (their GPU limit, or their company's if lower, never more than the node has): an XFS **user quota**. This is the boundary between customers. A file's owner can't change who owns it, so it can't be escaped. 0 GPUs gets 1 GiB (an XFS limit of 0 means no limit).
  - **Each job** gets that much per GPU it holds: an XFS **project quota** on the job's folder, set when the job starts by `cluster-scratch-job-start` (Slurm's `CloneNSScript`, after the folder is made and before the job's programs start) and cleared by `cluster-scratch-job-end` (`CloneNSEpilog`). It keeps one user's jobs fair to each other. Its project ID is random, recorded in `/run/cluster-scratch/<job>` (root only): job IDs are easy to guess, and a user could otherwise put files in another job's project to fill it. A file's owner *can* change its project ID, which is why the user quota is the real boundary.
  - Writing past either fails with "Disk quota exceeded". `df -h /tmp` inside a job shows the job's limit.
  - `cluster-scratch-job` never stops a job: if it can't set the limit it says so in the journal (`journalctl -t cluster-scratch`), and the user quota still holds.

**The pieces:**
- Role `ansible/roles/scratch`: the disk and the mount. The disk is named by its stable `/dev/disk/by-id/…` name in `config/nodes.yml` (`scratch_device`). It's never reformatted: a disk that already has a filesystem is left as it is.
- `job_container.conf`, in role `slurm_node`.
- The plugin lines, in `slurm.conf` (role `slurm_common`).

The mount has `nofail` and a 30-second device timeout, so a dead scratch disk can never stop the node from booting. It's mounted through its systemd unit (`scratch.mount`), not from Ansible's own session: sshd has its own mount namespace (ProtectProc), so a mount made there never reaches the host or slurmd.

**Turning the quotas on, or changing `job_container.conf`, needs douglas1 drained and idle** (quota options only take effect on a fresh mount, and slurmd holds the jobs' base folder). The roles check this and stop with the commands to run if it isn't (`ansible/tasks/node_idle.yml`); they never stop running jobs.

## When
- A new GPU node, with its NVMe fitted.
- **`job_container.conf` changes only with the node idle.** Changing it while jobs run can disturb them (job_container.conf(5)). Drain first (`sudo scontrol update nodename=<node> state=drain reason="namespace change"`), wait for jobs to end, apply, then resume.

## Before you start
- The disk is the right one, and empty: `ls -l /dev/disk/by-id/ | grep <serial>`, then `sudo wipefs -n <device>` prints nothing.

## Steps
1. Put `scratch_device: /dev/disk/by-id/nvme-…` for the node in `config/nodes.yml`, and commit.
2. `./cluster apply --dry-run`, then `./cluster apply`.
3. `./cluster test --live -k test_scratch`

## Checks
- **Automated:** `./cluster test --live -k test_scratch`, run as two test users of different customers:
  - `/scratch` mounted with user and project quotas, enforced; every user's limit is their GPUs × `scratch_gib_per_gpu`
  - a 1-GPU job's `/tmp` is limited to 350 GiB (`df`), and filling it (`fallocate`) past that fails with "Disk quota exceeded", while another customer's job at the same time can still write
  - changing the folder's project ID (the escape) still meets the user quota
  - the job's limit is cleared when it ends
  - `/scratch` is the node's own disk, XFS, mounted with `nofail`
  - Slurm reports it as the node's temporary space
  - a job's `/tmp` is its own (owner, mode 700, empty at the start) and on the scratch disk
  - two customers' jobs at the same time can't see each other's `/tmp` or `/dev/shm`
  - a job's folder is gone when it ends
  - 2 GB written to a job's `/tmp` doesn't grow the system disk
  - a login into your own job sees its `/tmp`

## Undo
1. Drain the node and wait for its jobs to end.
2. Remove `NamespaceType` and `TmpFS` from `slurm.conf.j2`, and the `job_container.conf` task from `slurm_node`. Apply, which restarts slurmd.
3. `sudo umount /scratch`, and remove its line from `/etc/fstab`. The data on the disk stays.
4. Remove the role from `ansible/site.yml`.

## History
- 2026-11-28: the job limits never took effect at first: Slurm 26.05 reads `CloneNSScript` and `CloneNSEpilog` only on the `BasePath` line of `job_container.conf`, and silently drops them on lines of their own (its `read_jcconf.c`). Also, Slurm runs them with no `PATH`. Both fixed; found by the live tests (a job's `df /tmp` showed the whole disk).
- 2026-11-28: quotas: a user quota per user and a project quota per job (design reviewed by the advisor). Applied with douglas1 drained, after `nj95`'s jobs finished.
- 2026-10-21: first version. It first used `namespace/linux`, whose `namespace.yaml` needs Slurm's YAML serializer. Our build has none (no `libyaml-devel` at build time), so slurmd stopped: "could not find plugin for application/x-yaml". Switched to `namespace/tmpfs`, which reads a plain `job_container.conf`.
  - The mount first landed only in sshd's own mount namespace (ProtectProc), so the host and slurmd didn't see it. Mounts now go through systemd mount units.
  - Logins into a job joined its namespace only after SELinux module 1.1.
  - Proof run: unmounted, `fstab` line and `job_container.conf` removed; the tests failed; one apply restored it. 7/7.
