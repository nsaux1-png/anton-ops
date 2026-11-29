# SOP-210: Adding and changing customers and users
**Status:** proved live 2026-10-21 with test customer c0003 and user zz05 ([ops log](../ops-log/2026-10-21-douglas1-setup.md)); code tests in a sandbox.

## Purpose
The day-to-day way to change who can use the cluster. Each command:
1. shows the change to `config/customers.yml` and asks
2. commits it (the commit is pushed to GitHub)
3. applies it to every machine, with the usual preview and question

`--dry-run` only shows the change. `--yes` doesn't ask, for cron and agents. Every run is logged (SOP-001). Each change applies only the parts that read `customers.yml` (the roles tagged `accounts` in `ansible/site.yml`: accounts, logins, storage, Slurm accounts, billing, the login node, scratch limits), which takes minutes instead of a quarter of an hour; `--full` applies everything. A code test checks that every role reading `customers.yml` has the tag.

## Commands
| Task | Command |
|---|---|
| Add a customer | `./cluster customer add --name "Acme Robotics" --billing-email ap@acme.example [--storage-gb 500] [--max-gpus 8]`. It picks the code (`c` + four digits). `--test` makes a test customer (c0001-c0099), whose users are test users: zzNN, with a generated key and no `--key`. |
| Change a customer | `./cluster customer set c4821 storage_gb 1000`. Fields: name, billing_email, storage_gb, max_gpus, discount_percent. |
| Add a user | `./cluster user add c4821 --name "Alice Chen" --email alice@acme.example --key "ssh-ed25519 AAAA…"` (or `--key-file alice.pub`); repeat either for each device (laptop, phone). Plus `--manager` or `--max-gpus 6` if needed. **It picks the username** and prints it; send it to the person. |
| Change a user | `./cluster user set kx47 max_gpus 6`. Fields: name, email, role, max_gpus, discount_percent. |
| A user's own prices | A discount: `./cluster user set kx47 discount_percent 10`. A fixed price: add `rates:` under the user in `customers.yml` by hand (`gpu_hour.rtx5070ti: 0.40`, `cpu_core_hour: …`; not storage, which is the company's), commit, apply. A user's discount comes off the company's price (SOP-161). Check with `./cluster user show kx47`. |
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
"Done and settled", and the user can log in with their key: `ssh <username>@<login address>`.

## Checks
- `./cluster user list` shows the user with a UID.
- `./cluster test --live -k test_customers`.

## If something goes wrong
- **"customers.yml has problems":** the message lists each one. Fix them and commit; nothing was changed.
- **"isn't laid out the way ./cluster edits it":** someone hand-edited the file in another style. Make this change by hand, then `./cluster apply`.
- **The change committed but the apply failed or was declined:** the file is right; run `./cluster apply` again.

## History
- 2026-10-20: commands written; 10 end-to-end code tests (`tests/code/test_cluster_users.py`) in a sandbox copy of the repo.
- 2026-10-21: `customer add --test` (lowest free c0001-c0099) and test users (lowest free zzNN, with a key the next apply makes). The sandbox now fakes `sudo` and keeps its own test-key folder, so code tests never touch `/etc`. **First live use:** `./cluster customer add --test --name "Test customer 3" --storage-gb 25 --max-gpus 2` (c0003), then `./cluster user add c0003 --manager` (zz05). Each committed, gave out IDs, applied and settled. Then `credits grant c0003 50`. As zz05: `test_new_user` 17/17.
