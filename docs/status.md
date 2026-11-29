# Where things stand

**2026-11-28.** The cluster is ready for customers end to end, tested on the real machines: logins locked down, scratch and storage limits, prices per person, job tiers, limits in layers, shared software for ML and chemistry with monthly tested updates, and mail that turns on with the app password. What's left before the first *real* customer is mostly your decisions (bottom). Step-by-step status: [`build-plan.md`](build-plan.md). Every procedure: [`sop/`](sop/README.md). Every script and command: [`code-index.md`](code-index.md). Today's work: [ops log](ops-log/2026-11-28-build-day.md).

## What a customer gets
- **Logins** with their own SSH keys (one per device), never passwords, at `ssh -p 52200 <user>@47.36.77.48`. Files go in with scp, rsync or sftp. The login node is for installing and submitting: 4 cores and 6 GB per user. Admins log in the same way (SOP-108); root never does.
- **Storage:** a private home folder and a company project folder, with one limit per company (150 GB default), billed on the month's peak.
- **GPU jobs** through Slurm, in four **tiers**: `gpu-low` (0.5×, can be stopped and requeued), `gpu` (1×, the default), `gpu-debug` (1×, 1 GPU, 2 hours), `gpu-high` (1.5×, first in the queue). Each GPU comes with 5 cores and 24 GB; one job's GPUs, memory and processes are private.
- **Limits in layers:** GPUs at once, jobs queued and running, a job's longest time: the user's own, else the company's, else the default (4 GPUs, 500 jobs, 7 days). `./cluster user show <user>` says where each comes from.
- **Scratch:** each job's private `/tmp` on douglas1's 4 TB NVMe, 350 GiB per GPU it holds, deleted when the job ends.
- **Shared software, free, outside their quota** (47 GB): `ml` (PyTorch + Hugging Face), `jax`, `chem` (PySCF/gpu4pyscf, xtb, Psi4, OpenMM, RDKit...), `llama.cpp`, `cuda/13.0`, `pytorch`, `miniforge`, an Apptainer image. Each is tested on the GPUs; `ml` and `chem` are rebuilt monthly and become the default only if every test passes (SOP-144). GROMACS is held back until it works on these GPUs.
- **Prices per person:** a company or a user can have their own prices or discount; each job is charged at its user's price; `prices` shows only your own.
- **Credits:** prepaid, used oldest first, expire after 12 months. When credit runs out, a running job gets 10 minutes and a warning signal. Customers see their own credit, usage, prices and storage.
- **No internet in jobs.** The login node has internet, but not the office network or the admin side.
- **The guide:** `/cluster/docs/guide.md`, and `~/AGENTS.md` for AI agents.

## Adding a customer (SOP-210)
```bash
./cluster user ask-for-key                                                         # the message asking for their key
./cluster customer add --name "Acme Robotics" --billing-email ap@acme.example     # picks the code, commits, applies
./cluster user add c4821 --name "Alice Chen" --email alice@acme.example --key-file alice.pub --manager
./cluster credits topup c4821 500 --ref INV-1042                                  # once they've paid
```
`user add` prints the welcome message to send them. Each change applies only the parts that read `customers.yml` (minutes).

## Checking on it
- `./cluster health`: one screen, exit code 1 if anything's wrong (disks' wear included). Every 15 minutes it mails when something changes, and a summary daily at 8:00, once mail is on (SOP-172).
- `./cluster test`: the whole suite, code tests plus live tests on the machines. It also runs every Sunday at 03:00, and mails its result.
- douglas1 drains itself if a GPU goes missing (SOP-155).

## Before the first real customer
**2026-11-27.** Decided: customers log in over SSH through a port forward to anton (MFA later); alerts go by email; prepaid only; anton is the login node. See the top of [`todo.md`](todo.md) for the details and who does what:
1. ~~The SSH lockdown (1.6)~~ done 2026-11-28 (SOP-108). A login name (DNS) for the public address; it goes in the guide.
2. An app password for `nicolas@copperandstone.ai` in `/etc/cluster/secrets/smtp-password` (SOP-172): mail is built and waiting for it.
3. Prices (D29) and what a credit is worth (D40), the terms, and a support contact: Claude's proposal is in `todo.md`.
4. Where off-site backups go (D39). Until then, customers' files aren't backed up.
5. douglas1's BMC (Linear COP-44): Albert's IPMI zone, once there's a secure way in. Until then, a reboot that goes wrong needs someone at the machine.
