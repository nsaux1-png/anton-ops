# SOP-210: Adding and changing customers and users
**Status:** proved live 2026-10-21 with test customer c0003 and user zz05 ([ops log](../ops-log/2026-10-21-douglas1-setup.md)); code tests in a sandbox.

## Purpose
The day-to-day way to change who can use the cluster. Each command:
1. shows the change to `config/customers.yml` and asks
2. commits it (the commit is pushed to GitHub)
3. applies it to every machine

`--dry-run` only shows the change. `--yes` doesn't ask, for cron and agents. Every run is logged (SOP-001).

**Step 3 is the quick sync**, `ansible/sync.yml`: 15 to 20 seconds for any of these commands (it was 8 minutes or more). New customers and users first get their IDs (`config/uids.yml`, committed: "Give out IDs"), and test users their key. Then it runs, once, every step an account needs, each one command for every customer or user at once:

| Where | What | Tool |
|---|---|---|
| every machine | groups and users, fixed IDs, no sub-ID ranges | `cluster-accounts` |
| every machine | key files, login shells, expiry | `cluster-customer-logins` |
| every machine | sshd's rules for customers' groups | (`/etc/ssh/sshd_config`, checked by `sshd -t`) |
| head node | home folders (with the standard shell settings and the agents' guide) and project folders | `cluster-customer-folders` |
| head node | storage limits | `cluster-quota` |
| head node | Slurm accounts and limits | `cluster-slurm-accounts` |
| head node | job-email addresses | (file `/etc/cluster/mail-users`) |
| head node | billing's config, prices, credit limits | `cluster-billing sync` |
| login nodes | each user's CPU, memory and task limits | `cluster-login-limits` |
| compute nodes | `/scratch` limits | `cluster-scratch-limits` |

No preview and no second check run: each tool reads back what it changed and fails the run if anything didn't stick, and one that finds an ID it mustn't change (a user or group numbered differently here) stops for a person instead. No code tests either: the thorough tests run in the test suite (`./cluster test`), not on every change. These are the same task files `./cluster apply` runs, so the two can't disagree: `tests/live/test_quick_sync.py` and `test_quick_add.py` check that a full preview finds nothing left after a quick sync, and `tests/code/test_sync_playbook.py` that every Ansible task reading the customers is in it and that no role takes a step per customer or user.

`--full` on any of the commands applies everything (`./cluster apply`) instead.

`./cluster sync` runs the quick sync on its own, from the commit: after a hand edit to `customers.yml` or `config/rates.yml` (default prices), commit it, then `./cluster sync` (`--dry-run` to preview).

## Commands
| Task | Command |
|---|---|
| Add a customer | `./cluster customer add --name "Acme Robotics" --billing-email ap@acme.example [--storage-gb 500] [--max-gpus 8]`. It picks the code (`c` + four digits). `--test` makes a test customer (c0001-c0099), whose users are test users: zzNN, with a generated key and no `--key`. |
| Change a customer | `./cluster customer set c4821 storage_gb 1000`. Fields: name, billing_email, storage_gb, discount_percent, the limits its users get unless they have their own (max_gpus, max_queued_jobs, max_running_jobs, max_job_days), and its totals for all its users (company_max_gpus, company_max_queued_jobs, company_max_running_jobs). Quick sync. |
| Add a user | `./cluster user add c4821 --name "Alice Chen" --email alice@acme.example --key "ssh-ed25519 AAAA…"` (or `--key-file alice.pub`); repeat either for each device (laptop, phone). Plus `--manager` or `--max-gpus 6` if needed. **It picks the username** and prints it; send it to the person. |
| Change a user | `./cluster user set kx47 max_gpus 6`. Fields: name, email, role, discount_percent, max_gpus, max_queued_jobs, max_running_jobs, max_job_days. Quick sync. |
| A user's own prices | A discount: `./cluster user set kx47 discount_percent 10`. A fixed price: add `rates:` under the user in `customers.yml` by hand (`gpu_hour.rtx5070ti: 0.40`, `cpu_core_hour: …`; not storage, which is the company's), commit, `./cluster sync`. A user's discount comes off the company's price (SOP-161). Check with `./cluster user show kx47`. |
| One user, all of it | `./cluster user show kx47 [--json]`: account, keys, and each price with where it comes from. |
| New-user messages | Before the account: `./cluster user ask-for-key` prints the message asking for their key (how to make one on a Mac, Linux or Windows). After: `user add` prints the welcome message to send them (username, login command, `~/.ssh/config` entry, folders); `./cluster user welcome kx47` prints it again. Both read the login address, port and support contact from `config/nodes.yml`. |
| A user's SSH keys | `./cluster user key list kx47` (fingerprint and comment of each). A new device: `./cluster user key add kx47 --key-file phone.pub`. A lost or old one: `./cluster user key remove kx47 SHA256:…` (or part of the key's comment). The last key can't be removed: suspend the user instead. A key that's already someone else's is refused: a shared key is a shared account. A private key is refused, with a reminder to ask for the `.pub` file. |
| Suspend / resume | `./cluster user suspend kx47`, `./cluster user resume kx47`. A suspended user can't log in or run jobs, and their files are kept. |
| Remove | `./cluster user remove kx47`. Login and jobs are blocked for good; files are kept until the retention period ends (plan D18); the username and UID are never reused. |
| See | `./cluster user list [c4821] [--json]`, `./cluster customer list [--json]`. Not logged: they only read the file. |

## Before you start
- The repo has no uncommitted changes (`git -C ~/cluster status`).
- For a new user: their **SSH public key** (it starts with `ssh-ed25519` or `ssh-rsa`), one per device, their name and email.

## Expected result
"Done in N s: the machines match commit …". A new user can log in with their key: `ssh <username>@<login address>`.

## Checks
- `./cluster user list` shows the user with a UID.
- `./cluster test --live -k test_customers`.
- The quick sync: `./cluster test --live -k test_quick_sync` (about 15 minutes; it changes test customer c0002 and its users zz03 and zz06 on the machines, checks each change everywhere it must reach, then puts everything back and checks that nothing else moved) and `-k test_quick_add` (about 3 minutes; it takes test customer c0004 and its user zz07 off the machines entirely, makes them again with `./cluster sync`, and checks every part came back exactly as before). Both run in the weekly test run.

## If something goes wrong
- **"customers.yml has problems":** the message lists each one. Fix them and commit; nothing was changed.
- **"isn't laid out the way ./cluster edits it":** someone hand-edited the file in another style. Make this change by hand, then `./cluster apply`.
- **The change committed but the apply failed or was declined:** the file is right; run `./cluster sync` (a change to existing accounts) or `./cluster apply --tags accounts` (a new one) again.
- **"The quick sync FAILED":** the output names the step and the user. The commit stands, so the repo says what's wanted; fix the cause and run `./cluster sync`, or `./cluster apply --tags accounts` to do it the full way.
- **"fix by hand" (cluster-accounts):** a group or user on a machine has a different ID from `uids.yml`, or its ID belongs to someone else. Nothing about it was changed. Find out why before changing any ID: files belong to the number, not the name.

## History
- 2026-10-20: commands written; 10 end-to-end code tests (`tests/code/test_cluster_users.py`) in a sandbox copy of the repo.
- 2026-12-28, later: new customers and users take the quick sync too (`cluster-accounts`, `cluster-customer-folders`, `cluster-login-limits`, and sshd's rule for customers' groups in it). `./cluster customer add --test` (c0004) took 20 s, `./cluster user add c0004` (zz07) 19.5 s, and a full preview afterwards found nothing to change. c0004 and zz07 stay, for `tests/live/test_quick_add.py`. No role takes a step per customer or user any more.
- 2026-12-28: the quick sync. A GPU limit change took 8 minutes (three Ansible passes over about 90 steps, for three changes); now `user set`, `user key`, `user suspend|resume|remove` and `customer set` run `ansible/sync.yml` once, and `./cluster sync` runs it on its own. Key files, shells and expiry (`cluster-customer-logins`) and `/scratch` limits (`cluster-scratch-limits`) became one command each for every user, in place of a step per user, in `./cluster apply` too. Tests: `tests/code/test_quick_sync_command.py`, `test_sync_playbook.py`, `test_customer_logins.py`, `test_scratch_limits.py`, `test_quota.py`; on the cluster, `tests/live/test_quick_sync.py` ([ops log](../ops-log/2026-12-28-quick-sync.md)).
- 2026-10-21: `customer add --test` (lowest free c0001-c0099) and test users (lowest free zzNN, with a key the next apply makes). The sandbox now fakes `sudo` and keeps its own test-key folder, so code tests never touch `/etc`. **First live use:** `./cluster customer add --test --name "Test customer 3" --storage-gb 25 --max-gpus 2` (c0003), then `./cluster user add c0003 --manager` (zz05). Each committed, gave out IDs, applied and settled. Then `credits grant c0003 50`. As zz05: `test_new_user` 17/17.
