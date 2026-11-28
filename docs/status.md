# Where things stand

**2026-10-22.** The cluster is ready for customers to be added and to work, end to end, as proven with a test customer onboarded through the real commands. What's left before the first *real* customer is mostly your decisions (bottom). Step-by-step status: [`build-plan.md`](build-plan.md). Every procedure: [`sop/`](sop/README.md). Every script and command: [`code-index.md`](code-index.md).

## What a customer gets
- **Logins** with their own SSH key, no passwords. Files go in with scp, rsync or sftp. The login node is for installing and submitting: 4 cores and 6 GB per user.
- **Storage:** a private home folder and a company project folder, with one limit per company (150 GB default), billed on the month's peak.
- **GPU jobs** through Slurm. Each GPU comes with 5 cores and 24 GB; one job's GPUs, memory and processes are private. Interactive sessions and job arrays work.
- **Scratch:** each job's private `/tmp` on douglas1's 4 TB NVMe, deleted when the job ends.
- **Software:**
  - shared and free: `module load pytorch` (PyTorch 2.14.1 for CUDA 13.0), `module load miniforge` (conda), and NVIDIA's PyTorch container image
  - their own packages on top of ours
  - Apptainer for any container image
  - compilers and Python 3.12
- **Jupyter** through a second SSH hop into their own job.
- **Credits:** prepaid, used oldest first, expire after 12 months. When credit runs out, a running job gets 10 minutes and a warning signal. Customers can see their own credit, usage, prices and storage.
- **No internet in jobs.** The login node has internet, but not the office network or the admin side.
- **The guide:** `/cluster/docs/guide.md` on the login node (from [`user-guide.md`](user-guide.md)).

## Adding a customer (SOP-210)
```bash
./cluster customer add --name "Acme Robotics" --billing-email ap@acme.example     # picks the code, commits, applies
./cluster user add c4821 --name "Alice Chen" --email alice@acme.example --key-file alice.pub --manager
./cluster credits topup c4821 500 --ref INV-1042                                  # once they've paid
```
Then send them their username, the login address and the guide.

## Checking on it
- `./cluster health`: one screen, exit code 1 if anything's wrong.
- `./cluster test`: the whole suite, code tests plus live tests on the machines. It also runs every Sunday at 03:00.

## Before the first real customer
**2026-11-27.** Decided: customers log in over SSH through a port forward to anton (MFA later); alerts go by email; prepaid only; anton is the login node. See the top of [`todo.md`](todo.md) for the details and who does what:
1. Your SSH key, then the SSH lockdown (1.6), then the port forward and a login name. The login address goes in the guide.
2. A Google Workspace account to send alerts and job emails from.
3. Prices (D29) and what a credit is worth (D40), the terms, and a support contact: Claude's proposal is in `todo.md`.
4. Where off-site backups go (D39). Until then, customers' files aren't backed up.
5. The one-hour full-load test of all 10 GPUs (D47), with someone near the machine.
6. douglas1's BMC (Linear COP-44): Albert's IPMI zone, once there's a secure way in. Until then, a reboot that goes wrong needs someone at the machine.
