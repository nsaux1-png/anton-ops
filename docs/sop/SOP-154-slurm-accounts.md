# SOP-154: Slurm accounts and limits from `customers.yml`
**Status:** proved on anton 2026-10-20 ([ops log](../ops-log/2026-10-20-phase6-slurm.md))

## Purpose
The `cluster-slurm-accounts` tool (role `slurm_accounts`; code `ansible/roles/slurm_accounts/files/`) makes Slurm's accounting match `config/customers.yml`:
- **each customer is a Slurm account** (`c4821`), carrying the company's totals for all its users together, where set: `company_max_gpus` (`GrpTRES=gres/gpu`), `company_max_queued_jobs` (`GrpSubmitJobs`), `company_max_running_jobs` (`GrpJobs`).
- **each user has one association**, in their customer's account, with **limits in layers** (2026-11-28): each one is the user's own setting, else their company's (on the customer, for all its users), else `defaults:` (`clusterlib.config.user_limits`):
  - `max_gpus`: GPUs held at once and per job (`GrpTRES` and `MaxTRESPerJob`, default 4)
  - `max_queued_jobs`: jobs waiting or running (`MaxSubmitJobs`, default 500)
  - `max_running_jobs`: jobs running at once (`MaxJobs`, default none)
  - `max_job_days`: a job's longest time limit (`MaxWall`, 1 to 7 days, default 7)
- **the job tiers' queue limits** (`slurm_partition_qos` in `slurm_common`'s defaults), made before anything else because `slurm.conf` names them: `part-gpu-high` (one job per GPU in the whole queue, 3 per user) and `part-gpu-debug` (1 GPU per job, 1 job per user, 2 GPUs in all). `DenyOnLimit`, so a job over one is refused at submission.
- **suspended and removed users** can't submit or run anything (`MaxSubmitJobs=0`, `MaxJobs=0`). Their login is blocked too (SOP-141).
- **admins** (`slurm_admins`, now `papaya`) are in the `admin` account with `AdminLevel=Administrator`.
- **nothing is ever deleted**, so old jobs keep their owner. Customers aren't Slurm "coordinators" (those could change limits and cancel jobs).

It prints one line per change and nothing when Slurm already matches, so `./cluster apply`'s preview shows exactly what would change in Slurm.

Credits and per-customer billing limits (a QOS per customer) come with billing (build plan phase 7).

## When
Automatically on every `./cluster apply`, and so after every `./cluster user …` or `./cluster customer …` change (SOP-210).

## Checks
- **Code tests:** `./cluster test --code -k slurm_accounts` (an empty and a settled Slurm, each user's and company's limits, the tiers' QOS first, changed and removed limits, suspended users, nobody deleted) and `-k test_config.Limits` (each layer wins over the one below).
- **Live tests:** `./cluster test --live -k "test_slurm.Accounts"` compares every customer and user against `customers.yml`, working each limit out layer by layer itself. `-k test_tiers` checks the tiers and zz06's own limits (its 3rd queued job and a job over its 1 day are refused). `-k Privacy` checks customers see only their own associations and jobs.
- **By hand:** `./cluster user show kx47` (each limit and where it comes from); `sudo sacctmgr show assoc format=account,user,grptres,maxtresperjob,maxsubmitjobs,maxjobs,maxwall,grpsubmit,grpjobs`.

## History
- 2026-11-28: limits in layers (the user, 2026-11-27: "overridden by company-wide settings, which can be overridden by individual user defaults... set by admin"), the company totals renamed `company_*` (a customer's `max_gpus` used to mean its total; it now means its users' default), and the tiers' QOS.
- 2026-10-20: first version; the test customers c0001 and c0002 and their users zz01 to zz04 were created.
