# 2026-12-28: the quick sync, for changes to existing accounts

## Why
Raising Vladimir's GPU limit (`./cluster user set kh60 max_gpus 10`, [ops log](2026-12-28-kh60-max-gpus.md)) took 501 s. A timed preview of the `accounts` part (`20261228-104515-apply.log`, with Ansible's per-task timer) showed why: each pass checks about 90 steps on anton and douglas1 (~155 s), `./cluster` runs three passes (preview, apply, check), and the step that sets Slurm's limits takes 1 s. About 70 s of each pass are steps repeated once per user, so it would get slower with every customer. The owner asked for it to be shorter, with thorough tests that run in the test suite, not on every change.

## Done
- **`ansible/sync.yml`**, the quick sync: only what a change to an existing customer or user needs, each one command for every customer or user, once, from a frozen copy of the commit, under the apply lock. Key files, login shells and expiry (every machine); Slurm accounts and limits, job-email addresses, storage limits, billing's config, prices and credit limits (anton); `/scratch` limits (compute nodes). The same task files `site.yml`'s roles import.
- **`./cluster user set`, `user key add|remove`, `user suspend|resume|remove`, `customer set`** commit, then run the quick sync: no preview, no settle pass, no code tests. `user add` and `customer add` still take the full `accounts` path; `--full` still applies everything. **`./cluster sync`** runs it on its own (`--dry-run` previews). A customer or user with no IDs is refused (before anything is committed, for the commands).
- **New tools**, one call for everyone, each reading back what it changed (the run fails if anything didn't stick): `cluster-customer-logins` (replaces a copy/file step per user and the user module's `shell`/`expires`) and `cluster-scratch-limits` (replaces an `xfs_quota` step per user). `cluster-slurm-accounts` and `cluster-quota` now check their own work too.
- **`--test-customers-file`** on `sync` and `apply --dry-run`: a customers.yml that may differ from the commit only in test customers' settings, so the live tests change test users on the machines without committing.
- **A bug the live tests found:** `./cluster user set zz06 …` was refused ("isn't in customers.yml") because zz06's line in `customers.yml` ends in a comment. Fixed in `clusterlib/config.py`, with a code test.
- Deployed with `./cluster apply --tags accounts --yes` (`20261228-130849-apply.log`, 435 s, settled): the preview showed only the four new or changed tool files; before that, both new tools run in `--check` on anton and douglas1 found nothing to change, so they agree with what the old per-user steps left. A second apply installed the `config.py` fix.

## Timings
| | Before | After |
|---|---|---|
| `user set kh60 max_gpus 10` | 501 s | — |
| `./cluster sync` (all 30 runs during testing) | — | 10 s |
| `./cluster user set zz06 max_queued_jobs …` (commit, push, sync), in the live test | — | 12 s |

## Tests
- Code (`./cluster test --code`): 314 pass. New: `test_quick_sync_command.py` (every user and customer field, keys, suspend/resume/remove take the quick sync; one `sync.yml` run from a frozen copy; no code tests; refusals; `--test-customers-file`), `test_sync_playbook.py` (every `accounts` role is in the sync or listed as new-accounts-only with the reason; the sync's task files are the ones `apply` imports; no per-user steps; syntax check), `test_customer_logins.py`, `test_scratch_limits.py`, `test_quota.py`, and `test_slurm_accounts.py`'s self-check.
- Live (`./cluster test --live -k test_quick_sync`, also in the weekly run): 10/10 (816 s, `20261228-134517-test.log`). Test customer c0002 and users zz03 and zz06: each user and company limit (in Slurm's database and in slurmctld's own view), `/scratch` limits, storage limits and `df`, prices each person sees and the credit limit, email, role (the manager's statement) and name (never on the machines), suspend and remove (no login, no jobs, nologin and expired on every machine) and resume (login and a job again), two keys added then one removed (real logins with each). After each test the sync from the commit puts everything back, checked against a snapshot of all of it. A full preview finds nothing left to change after a quick sync of all of those at once. And the real `user set` end to end, a commit each way, `customers.yml` back to the byte.
- First runs found: the zz06 bug above, two mistakes in the test itself, and that a company's credit limit can change on a sync with nothing edited (it moves while the company's jobs run: Azulene Labs' did). Second run: 9/10; the last failure was the `config.py` fix not installed yet (code, which the quick sync never installs), so the test now checks the machines match the commit before it starts.
- Full suite (`./cluster test`, `20261228-135915-test.log`, 41 min): 314 code tests and 282 live tests pass; 2 skipped, both unrelated (GROMACS held back from customers; the preemption test needs every GPU, and douglas1 was running customers' jobs).

## Next
`user add` and `customer add` (todo item 5): about 8 minutes still.

## Later the same day: new customers and users too
The owner: "yes go" (make `user add` and `customer add` shorter as well).

### Done
- **Three more tools**, one call for everyone, each reading back what it changed: `cluster-accounts` (groups and users with their fixed IDs, no sub-ID ranges; in place of Ansible's group and user modules and a step per user; a new user is made locked and `cluster-customer-logins` opens it; an ID that differs from `uids.yml`, or belongs to someone else, stops the run for a person instead of being changed), `cluster-customer-folders` (home folders with the standard shell settings and the agents' guide where missing, project folders; in place of four steps per user) and `cluster-login-limits` (each user's login-node limits, the same bytes the template wrote, so the switch rewrote nothing).
- sshd's rule for customers' groups moved to its own task file, which the quick sync runs: a new customer's users can't log in without it.
- `./cluster` gives out IDs (committing `uids.yml`) and makes test users' keys before every quick sync, so `user add`, `customer add`, and `./cluster sync` after a hand-added account all take the quick sync. No role in `site.yml` takes a step per customer or user any more; `test_sync_playbook` checks that, and that every task reading the customers is in the quick sync (one listed exception, `admin_access`'s cleanup of key files, with the reason).
- Before deploying, the three tools in `--check` on anton and douglas1 found nothing to change. Deployed with `./cluster apply --tags accounts --yes` (`20261228-152740-apply.log`, settled, 328 s; the same apply took 435 s in the morning).
- **Proved with the real commands:** `./cluster customer add --test --name "Test customer 4 (made again by test_quick_add)" --storage-gb 1 --yes` → **c0004**, 20 s; `./cluster user add c0004 --name "Test user 7 (made again by test_quick_add)" --email test-zz07@localhost --yes` → **zz07**, 19.5 s. zz07 logged in (home folder, shell settings, the guide, the project folder) and submitted a job; a full preview afterwards: "Nothing to change". Both stay, for the test below.
- **A bug the new test found** (from before today): `cluster-slurm-accounts` decided whether a Slurm account existed by `sacctmgr show account`, which still lists an account whose association on the cluster is gone; it then skipped adding it, and adding the user failed. It now looks for the account's association on the cluster. Code test added; deployed (`20261228-153954-apply.log`), which also made c0004 and zz07 whole again after the failed run.

### Tests
- Code: 341 pass. New: `test_accounts_tool.py`, `test_customer_folders.py`, `test_login_limits.py`; `test_quick_sync_command.py` now has adds taking the quick sync with IDs committed first.
- Live, new: `tests/live/test_quick_add.py`. It takes c0004 and zz07 off every machine (Slurm associations and the credit QOS, the user and group, key file, home and project folders, storage, `/scratch` and login-node limits, the job-email line), checks they're gone, makes them again with `./cluster sync` (15 s, 11 changes), and checks every part is exactly as before, a real login and a job, and that a full preview finds nothing to change. First run: the Slurm bug above; second run: pass (`20261228-154523-test.log`).
- Full suite (`./cluster test`, `20261228-154850-test.log`, 45 min): 341 code tests and 283 live tests pass; the same 2 unrelated skips (GROMACS held back; the preemption test needs every GPU and douglas1 was running customers' jobs).
