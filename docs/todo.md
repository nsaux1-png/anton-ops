# To do

**Owner** says who does it: **you** = a person at a terminal or in a web UI; **Claude** = can be done from Claude Code once access is in place.
Tick items off here and commit, so the history shows when each was done.

## The whole list (rewritten 2026-11-28)
In order. Done items move to the "Done" sections below, or are recorded in the ops log and git history.

### Top: before the first real customer (added 2026-12-17)
1. [ ] **Claude: per-user storage limits** (asked 2026-12-17). An optional `storage_gb` on a user in `customers.yml`; unset means only the organization's limit applies. Refused if it's larger than the organization's. Set as an XFS user quota on `/raiddrive` (it counts every file the user owns there, home and project folder). Shown in `./cluster user show` and `mystorage`. Billing doesn't change (the organization pays for its total). Tests: code tests, and live tests that fill a test user past their limit ("Disk quota exceeded") while a colleague still writes. SOP-130 and the ops log.
2. [ ] **Claude: a friendlier first login** (the owner, 2026-12-17: "there's no guidance at all"). The login message rewritten in plain words, with "your files are not backed up" at every sign-in; a one-page `start` (the first 10 minutes: where you are, files, a first GPU job, checking it, what it costs); and a `dashboard` command (credit left, this month's spend, storage used of the limit, your jobs, GPUs free now). Tests for each.
3. [ ] **Claude: recording payments.** Customers pay the owner directly, outside the system (2026-12-17); the owner runs `./cluster credits topup`. Add a `--note` (how they paid), `./cluster credits history <customer>` to check entries against payments, a low-balance warning at login (mail is paused), and the SOP.
4. [x] **Claude, 2026-12-28: a fast path for price changes**, and for every change to an existing account: the quick sync (SOP-210). `user set`, `user key`, `user suspend|resume|remove` and `customer set` take 15 to 30 seconds instead of 8 minutes; for a hand edit to `rates.yml` or `customers.yml`, commit and `./cluster sync`. Thorough tests in the suite (`tests/live/test_quick_sync.py`), not on every change ([ops log](ops-log/2026-12-28-quick-sync.md)).
5. [ ] **Claude: faster `user add` and `customer add`** (the owner, 2026-12-28: "we will immediately go into making this a shorter process"). They still take the full accounts path (about 8 minutes): drop the third pass (a nightly or weekly full preview instead), and make the remaining per-user steps one command each (sub-ID ranges, home folders, login-node limits), which also keeps every account command from slowing down as users are added. Tests that a quick add leaves the machines as a full apply would.

**Decided 2026-12-17 (the owner):** `gpu-low` costs 0.8× (was 0.5×). One person, one organization; no allocations for now. Storage limits stay per organization, with optional per-user limits (item 1). No off-site backups (customers warned at every login, item 2). Mail is paused. The GeForce driver licence question is dropped. There's no UPS. douglas1's BMC: another time.

### A. In progress: admin logins (SOP-108, build plan 1.6)
- [x] **Claude, 2026-11-28:** step 1. The keys in `config/admins.yml` (your Mac and your phone), in root-owned files on every machine; root logins off; keys in `~/.ssh/authorized_keys` ignored. Applied and tested.
- [x] **you, 2026-11-28:** phone key tested (Termius, logged as "nicolas admin personal phone").
- [ ] **you:** Mac key tested: `ssh -i ~/.ssh/anton_admin -o IdentitiesOnly=yes -o PasswordAuthentication=no -p 52200 papaya@47.36.77.48`. Then `IdentityFile ~/.ssh/anton_admin` and `IdentitiesOnly yes` under `Host anton` in the Mac's `~/.ssh/config`.
- [ ] **you:** from the Mac, `nc -vz -w5 2600:6c82:100:d8:ae1f:6bff:fee8:1122 22`: is anton's IPv6 address open to the internet?
- [x] **Claude, 2026-11-28:** step 2: password logins off for everyone; SOP-108. Reviewed by the advisor (Fable): stale key files now deleted, sshd's own penalties exempt anton's addresses, Cockpit closed on the outside, an automatic rollback if a node stops taking logins, and refusal tests that can't pass for the wrong reason.
- [ ] **Claude:** remove the temporary passwordless sudo (`/etc/sudoers.d/90-papaya-temp`, build plan 11.3) once Ansible has another way to become root, e.g. sudo with a password it asks for once per run.
- **Later:** MFA for SSH logins (customers and admins).

### B. Claude, next, in this order (no decisions needed)
1. [x] **2026-11-28, scratch quotas on douglas1** (SOP-132; applied with douglas1 drained, then resumed): each job's `/tmp` limited to about 350 GB per GPU, with tests that fill past the limit and get "Disk quota exceeded" while other jobs carry on. Needs a remount of `/scratch` with no jobs running there.
2. [x] **2026-11-28, clear instructions for new users** (`./cluster user ask-for-key`, the welcome message `user add` prints, the guide):
   - a "how to get access" message: making a key on a Mac, Linux or Windows, which file to send (the `.pub` line), never the private key, and "answer **n** if it asks to overwrite"
   - a welcome message that `./cluster user add` prints, filled in with the username, login address, port and company folder, plus an `~/.ssh/config` entry, ready to paste into an email (or sent automatically once email works, D below)
   - the user guide with the real address and port, and "adding a second computer"
   - a code test that the welcome text matches the real setup (username, port, folders)
3. [x] **2026-11-28, more than one key per customer user** (laptop plus phone). `ssh_key:` becomes `keys:`, a list with the device in each key's comment, as in `admins.yml`. Also check that customer keys really decode, as admin keys now do (today `ssh-ed25519 not a key!` passes).
4. [x] **2026-11-28, faster `customer add` and `user add`** (only the roles tagged `accounts`; `--full` for everything): only the account steps, not the whole playbook twice (14 minutes each on 2026-11-27). Tests that a quick run leaves the machines as a full run would.
5. [x] **2026-11-28, price overrides per user, and each person sees only their own prices** (a user's discount comes off the company's price; reviewed three times) (asked 2026-11-28):
   - The order: default prices (`rates.yml`) → the company's (`rates:` / `discount_percent:` in `customers.yml`, exists today) → the user's own (new, same fields). Set by an admin only.
   - A user's override covers compute (GPU-hours, CPU-hours). Storage stays a company price, since the company's files share one limit.
   - The bill still comes out of the company's credit; each job is charged at the price of the user who ran it.
   - `prices` shows only the prices that apply to the person asking (with the job tiers' multipliers, item 6), not the defaults or colleagues' prices. Managers see their own too. `./cluster user show` gives admins each price and where it came from.
   - Slurm's credit limit for the company is worked out at its highest user price, so no one can run past the balance.
   - Tests: each layer wins over the one before; a colleague's override doesn't leak into `prices`; a job is charged at its user's price; statements add up.
6. [x] **2026-11-28, job tiers and limits in layers** (the proposed numbers; change any in `customers.yml` or `slurm_common`'s defaults) (proposals in `slurm-design.md`, "Job tiers" and "Limits in layers"):
   - tiers as price multipliers: `gpu-low` 0.5×, `gpu` 1×, `gpu-debug` 1× (short, small), `gpu-high` 1.5×; at most 10 high-priority jobs in the queue in all (one per GPU), and maybe 3 per company
   - limits: defaults → company → user, set by an admin: max GPUs (4), queued jobs (500), running jobs (none), job length (7 days), high-priority jobs (3)
   - **you:** OK the numbers, or Claude goes with these
7. [ ] **More shared software** (asked 2026-11-28, "typical HPC software", so people use less of their storage). Plan in SOP-144, "Round 2". Each one a module, built once and never changed, with a live test on a GPU:
   - `cuda/13.0`: NVIDIA's toolkit (nvcc, cuDNN) for building GPU code
   - `ml`: PyTorch 2.14.1 for CUDA 13.0 with the Hugging Face stack (transformers, datasets, accelerate, peft), Lightning, bitsandbytes, JupyterLab, and the usual numpy/scipy/pandas/scikit-learn/matplotlib
   - `jax`: JAX 0.12 for CUDA 13
   - `chem`: PySCF with gpu4pyscf, xtb, tblite, CREST, ASE, RDKit, Open Babel, OpenMM, OpenFF, MDAnalysis, mdtraj, pymatgen, phonopy, Psi4
   - `gromacs`: GROMACS 2026.3, GPU build
   - `llama.cpp`: GPU build, for running GGUF models
   - more everyday tools on every machine: `ninja`, GCC 14 (`gcc-toolset-14`), `pigz`, `nvtop`, `rclone`, `aria2`
   - **Later, when someone asks:** CUDA 12.9, vLLM, machine-learned potentials (MACE and similar), TensorFlow and RAPIDS images, LAMMPS for GPUs, CP2K and Quantum ESPRESSO, shared model weights (licences first). Licensed codes (VASP, Gaussian, ORCA, AMBER) customers bring themselves.
8. [x] **2026-11-28, an agent guide** (`docs/agents-guide.md`, at `/cluster/docs/AGENTS.md`, linked as `~/AGENTS.md`): `AGENTS.md` in each home folder and a line in the login message, telling an AI agent how to use the cluster (submit jobs, where to install, no internet in jobs, what costs credits).
9. [x] **2026-11-28, statements and usage say their times are UTC.**
10. [ ] **Things the system promises but doesn't do yet** (found 2026-11-28):
    - [x] **2026-11-28: weekly tests cope with customers' jobs:** a test whose job can't get a GPU (customers' jobs hold them) skips, saying so, instead of failing (`tests/live/helpers.py`); the weekly mail lists the skips.
    - [x] **2026-11-28: Slurm drains a node with a broken GPU** (`cluster-node-check`, SOP-155): a missing GPU, one fallen off the bus, or `/scratch` without its quotas.
    - **Files deleted 30 days after the balance goes negative, with warnings first** is in the proposed terms, but nothing does it. Build it (with the email warnings) or take it out of the terms.
    - **OS updates on anton**, and a drain step for `./cluster upgrade` (SOP-201 covers only the compute nodes, and only while idle).
    - [x] **2026-11-28: disk wear** (SMART's verdict; NVMe critical warnings, media errors, wear over 80%) in `./cluster health`, so in the alerts.
11. [x] **2026-11-28, monthly software updates, tested first** (asked 2026-11-28): `./cluster software refresh` on a timer, the 2nd of each month (SOP-144).
12. [ ] **GROMACS on these GPUs:** conda-forge's 2026.3 GPU build (CUDA 12.9) segfaults in most GPU runs on the RTX 5070 Ti, never on the CPU (2026-11-28); it's held back from customers (`publish: false`). Build it from source for `sm_120` with `cuda/13.0` (a source-build kind for cluster-software), or use NVIDIA's GROMACS image, then its live test.
13. [ ] **Tidy-ups:** Slurm rebuilt with `libyaml-devel` and `json-c-devel` for `--json`/`--yaml` (SOP-151); the stale parts of `status.md` and `build-plan.md`.

### C. Needs a decision or something from you
- [ ] **you: the mail app password** (D34, SOP-172). Decided 2026-11-28: send from `nicolas@copperandstone.ai` for now, and alerts go there. **Claude, 2026-11-28:** built: postfix through Google, alerts on change every 15 minutes, the weekly results by mail, Slurm's job emails only to each user's own address; off until **you** put the app password in `/etc/cluster/secrets/smtp-password` (SOP-172 has the steps). Then **Claude**: send-only mail on anton; health alerts; the weekly test results; Slurm's job emails (slurmctld logs `Configured MailProg is invalid` today); welcome emails. Also with email: low-balance warnings to each company's managers, monthly statements to the billing email, and a way to message every user (maintenance). **Today nobody hears when something breaks or a weekly test fails.**
- [ ] **you: prices** (D29), what 1 credit is worth (D40), the terms (11.2). Prepaid only (decided 2026-11-27). Claude's proposal:
  - **$0.40 per GPU-hour**, with its 5 cores and 24 GB. Vast.ai's RTX 5070 Ti listings had a median of about $0.31 in Nov 2026, without storage, and from hosts of mixed reliability.
  - **$0.05 per GiB-month** of storage, on the month's peak, as now. **1 credit = $1.** Minimum top-up $100.
  - **Terms:** prepaid credit, expires 12 months after purchase, no cash refunds. Jobs stop at zero, after a 10-minute grace period. Files are deleted 30 days after the balance goes negative, with email warnings first. **Files aren't backed up: keep your own copies.** Job scripts kept 60 days. No regulated data (health records, export-controlled data). Best effort, no uptime guarantee. Jobs lost to a node failure are refunded automatically. No mining, and no attacks on other networks.
  - **Support:** `nicolas@copperandstone.ai` (2026-11-27: there's no `support@` address).
  - Have the terms reviewed.
- [ ] **you / Albert: a DNS name** for the login address, e.g. `login.copperandstone.ai`. Then **Claude** puts it in the guide and the welcome message.
- [ ] **you: off-site backups** (D39). Today the ledger and config are backed up nightly to `/raiddrive` (same building); **customers' files aren't backed up at all** (accepted 2026-11-27). The guide and the terms say so.
- [ ] **you: allocations like NERSC's?** One person charging to more than one project. Today a customer is one allocation, and a user belongs to one customer.
- [ ] **you: how customers pay.** Prepaid: an invoice (Mercury?) or a card payment (Stripe?), then `./cluster credits topup … --ref <invoice>`. Then **Claude** writes the SOP.
- [ ] **you: the GeForce driver's licence.** As far as we know, NVIDIA's licence for GeForce drivers has a "no datacenter deployment" clause. Whether renting out these cards counts is a business and legal question, worth checking before advertising.
- [ ] **you: power.** Does each machine turn itself back on after a power cut (a BIOS setting), and is there a UPS? Slurm and the services come back by themselves; the tests can check that after the BMC work.
- [ ] **you, optional:** a guard that stops customers opening their home folders to colleagues (`chmod`).

### D. Hardware and people
- [ ] **Albert: douglas1's BMC** (Linear COP-44): its port on the cluster switch, a fixed address, its login recorded, so its console and power button can be reached remotely. Then **Claude**: keep it out of reach of customer jobs (its own network, or the compute nodes' block list); a supervised reboot test, the self-recovering way (hardware watchdog `sp5100_tco` plus a one-time GRUB entry); drop `initcall_debug`; the driver's proof runs (SOP-111).
- [ ] **you:** what Albert saw and changed at douglas1's console on 10-20: screen messages, GPU `0000:01:00.0` reseated, the 4 TB NVMe fitted, BIOS settings?
- [ ] **Claude, with you around: the package mirror** (build plan 3.1, 3.2): tens of GB over the office network, before a second node or the first paying customer.
- [ ] **you: a month's dry run of billing** with real jobs, and review a test statement (build plan 7.3).
- [ ] **you: the first friendly customer** (build plan 11.4).
- [ ] **you:** RAM for douglas1 (Linear COP-43): all 8 slots hold 32 GB DDR4-2133, so this means replacing them, e.g. 8× 64 GB DDR4-3200 = 512 GB. Then **Claude** raises the memory per GPU.
- [ ] **you:** a 10 Gb card for anton plus a Cat6a cable to douglas1 (Linear COP-42). Then **Claude** moves cluster traffic onto it.

### E. Your own loose ends
- [ ] Rename the saved SSH connection named "douglas1" on your own computer that actually goes to anton (192.168.5.200), e.g. in `~/.ssh/config` or iTerm profiles. Check the router/DNS for a "douglas1" name pointing at anton.
- [ ] Archive or delete the old GitLab project `nicolas478/anton-ops`, and remove anton's key from the GitLab account.

### F. Later
- WireGuard VPN for admin logins (design Q3), then admin SSH only through it. Test the VPN and a way back in (console or BMC) before switching off direct admin logins.
- A separate login node (plan D6) and a bigger storage server (D22) as the cluster grows.

## Done
- **2026-11-28:** the one-hour full-load test of all 10 GPUs (D47, build plan 2.3) is dropped: not needed (the owner).
- **2026-12-17:** Vladimir Ladygin added to Azulene Labs as `kh60` (a regular user, one key: his MacBook Pro).
- **2026-11-27:** your own account, as a normal customer: **Azulene Labs (`c6780`)**, you as `nj95`, its manager. 500 GB, up to 10 GPUs, a 10,000-credit grant ([ops log](ops-log/2026-11-27-azulene-labs.md)). Q8: anton stays the login node. The port forward `47.36.77.48:52200` → anton's SSH was found already in use, with outside scanners trying passwords (fail2ban had banned 12), which made the lockdown (A) urgent.
- **2026-10-17 to 10-22, the original plan (its sections 4 to 9):** time sync, firewall zones, NFS, customer accounts with fixed IDs, munge, the NVIDIA driver, Slurm (controller, database, node, GPUs, cgroups), billing and credits, test customers and `./cluster test` (weekly on a timer; code tests run on the cluster, not GitHub), customer software (venv, conda, PyTorch, Apptainer) with live tests, onboarding. Details in `build-plan.md`, `status.md` and the ops logs. Checked against the repo 2026-11-28.

### Done: douglas1 (2026-10-19 hang, back 2026-10-20)
- [x] **you:** Someone at douglas1's console got it running on 2026-10-20 (up since 16:17).
- [x] **Claude:** douglas1's logs read (2026-10-21): the driver loads fine; the 10-19 reboot stopped before any boot started, probably hardware around GPU `0000:01:00.0`.
- [x] **Claude, 2026-10-22:** SOP-155 proof run; the whole suite, 133 code tests and 198 live tests passing.
- [x] **Claude, 2026-10-21:**
  - persistent journal (SOP-106) and kernel options (SOP-107)
  - accounts, logins, `/cluster` on douglas1
  - Slurm on douglas1 (SOP-155: `pam_slurm_adopt` with a substack and an SELinux module)
  - `slurmd -C` figures in `nodes.yml`
  - GPU jobs, real-job charging and the grace period, tested live
  - job scratch on the new NVMe (SOP-132)
  - what customers get (SOP-143), shared software (SOP-144), the login node (SOP-145)
  - onboarding proved live (SOP-210)
  - a new customer's first day tested (17 tests)

### Done: 1. Finish renaming anton (remove every "douglas1" that refers to this machine)
- [x] Hostname → `anton` (2026-10-17)
- [x] RAID array renamed `douglas1:0` → `anton:0` (2026-10-18, `scripts/bootstrap/01-anton-fixes.sh`)
- [x] Searched all of `/etc` as root (2026-10-18). Only remaining hits: `/etc/hosts` (the real douglas1) and LVM's history files (see below).
- [x] `/etc/hosts` on anton: 172.16.50.11 is named `douglas1` again (was `douglas1_gpu`), 2026-10-18.
- Not to rename: `~/.ssh/known_hosts` "douglas1" (the real douglas1's key, checked); `~/.bash_history` (old history); `/etc/lvm/backup/rl` and `/etc/lvm/archive/` `creation_host = "douglas1"` (a record of where the OS disk's volumes were created at install time; it has no effect, and changing it would mean reinstalling).

### Done: 2. Mount the RAID at /raiddrive
- [x] fstab UUID typo fixed and `/raiddrive` mounted (2026-10-18). See `ops-log/2026-10-18-raiddrive.md`.
- [x] Contents checked: empty (3.7 TB, 26 GB is filesystem overhead).

### Done: 3. Access
- [x] Temporary passwordless sudo on anton and douglas1 (2026-10-18).
- [x] anton's GitLab key added to gitlab.com account @nicolas478 (2026-10-18).
- [x] Repo pushed to https://gitlab.com/nicolas478/anton-ops (private); every commit now pushes automatically (2026-10-18).
- [x] Empty private repo `nsaux1-png/anton-ops` created on GitHub; anton's key (`~/.ssh/id_ed25519_github.pub`) added as a deploy key with write access (2026-10-19).
- [x] `origin` switched to GitHub and full history pushed; the post-commit hook now pushes there (2026-10-19).
- [x] GitLab removed from anton: `~/.ssh/id_ed25519_gitlab` key pair deleted, `gitlab.com` dropped from `~/.ssh/config` and `known_hosts` (2026-10-19). The key can no longer be used, but still delete it from the GitLab account (E above).
