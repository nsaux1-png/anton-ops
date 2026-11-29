# 2026-11-28: admin logins locked down (SOP-108), more than one key per customer user

## Why
The office router already forwards `47.36.77.48:52200` to anton's SSH (found 2026-11-27), and outside scanners were trying passwords on it. `papaya` logged in with a password and had no key.

## What was done
1. **The owner made a key on each device**, as `papaya`'s admin keys: the Mac (`~/.ssh/anton_admin`, "nicolas admin mac") and the iPhone (Termius, "nicolas admin personal phone"). Neither is also a customer key (`nj95` has its own).
2. **Step 1** (commit `3f90a4b`): `config/admins.yml`, `clusterlib/admins.py` with code tests, role `admin_access`. Every machine got exactly those keys in root-owned files (plus anton's own key on douglas1), root logins off, Kerberos and keyboard-interactive off. Passwords stayed on. `./cluster apply --tags admin_access,fail2ban`: 82 s, settled.
3. **The phone key tested**, 16:03: `Accepted publickey for papaya from 108.67.148.46 … SHA256:Wf4Yvs…` (the phone's fingerprint). The Mac key was not yet tested at the time of writing.
4. **Step 2**: `PasswordAuthentication no` for everyone. Applied 16:18 (71 s, settled). `test_admin_logins`: 11/11, including real connections to the office address, the public address and both cluster addresses, offered only `publickey`.
5. **The full suite** at 16:20: 210 of 212 passed. The two failures were GPU tests that waited for GPUs while `nj95`'s job arrays (1097-1100) held them: `job 1111 didn't start: PENDING Resources`, and the two-GPU NCCL test getting no output. Not a fault in the change, but the weekly run must cope with customers' jobs (to-do).
6. **The advisor's review** (Fable, a second agent reading the code and the machines without being told the conclusions): no way in for an outsider and no lockout. Fixed in commit `41203e3`:
   - key files of removed admins and customers are deleted on every apply (before, a removed admin's file would have stayed and kept working)
   - OpenSSH 9.9's own `PerSourcePenalties` exempt anton's addresses, like fail2ban, so the tests' refused logins can't slow down Ansible or the health check
   - Cockpit's port closed in the public firewall zone (Cockpit wasn't running)
   - if the sshd change or the fresh login from anton fails, the role puts the old settings back over its open connection (douglas1 has no remote console yet)
   - the refusal tests now need sshd's own `Permission denied (publickey)` (a timeout or dropped connection used to count as a refusal); root's refusal must show in the log; the `~/.ssh` test first proves the same key works from the root-owned file; the public port's host key must be anton's
7. **More than one key per customer user** (same commit): `ssh_key` became `ssh_keys`, a list. Keys must really decode (before, `ssh-ed25519 not a key!` passed), no key may be shared between two people, and private keys are refused. `./cluster user key add|remove|list`. `nj95` moved to the new format; its key file is unchanged.

## Checks
- `./cluster apply --dry-run` before the review fixes: only the Cockpit rule, the new drop-in and its reload, and the billing tool's copy of the config code changed. No key file was due for deletion.

## Still to do
- The owner tests the Mac key (`ssh -i ~/.ssh/anton_admin -o IdentitiesOnly=yes -p 52200 papaya@47.36.77.48`).
- The IPv6 check from outside (`nc -vz -w5 2600:6c82:100:d8:ae1f:6bff:fee8:1122 22` from the Mac).
- GPU tests that cope with customers' jobs.
