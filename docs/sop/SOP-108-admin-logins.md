# SOP-108: Admin logins
**Status:** proved 2026-11-28 ([ops log](../ops-log/2026-11-28-admin-logins.md))

## Purpose
- **Admins log in with SSH keys only**, one key per device, listed in `config/admins.yml`. Every machine gets exactly those keys, in root-owned files (`/etc/ssh/authorized_keys/<account>`). A key in an admin's own `~/.ssh/authorized_keys` is ignored, the same as for customers (SOP-142), so nobody can add one on the side.
- **Nobody logs in with a password**, from anywhere: not admins, not customers, not test users. sshd doesn't even offer it, so password guessing through the public port (`47.36.77.48:52200`) gets nowhere.
- **root never logs in over SSH**, even with a key in its file. Admins use their own account and `sudo`.
- The other machines also take anton's own key for `papaya` (`~papaya/.ssh/id_ed25519.pub` on anton), which `./cluster`, Ansible and the tests log in with. It's added automatically.
- `./cluster` refuses an `admins.yml` with no admins, an admin with no keys (nobody could log in), a key without a device comment, a key listed twice, something that isn't a real public key, and a key that's also a customer's: an agent that logs in as a customer must not be able to log in as an admin.
- **Only current admins and active customer users have key files.** A removed admin's or customer's file is deleted on the next apply, so it can't keep working.
- **SSH is the only way in from outside:** Cockpit's port is closed in the public firewall zone (Cockpit isn't running either).
- fail2ban never bans anton's own addresses (the office address, the public address and the cluster network). A login through the public address from inside the office arrives from the public address itself; outsiders keep their own addresses and are banned as before. sshd's own penalties for refused logins (`PerSourcePenalties`, OpenSSH 9.8+) exempt the same addresses, so the tests' refused logins never slow down Ansible or the health check.
- **A change that breaks logins is undone by itself.** After writing the key files and settings, the role logs in afresh from anton to each other machine. If that fails, it puts the previous settings and `papaya`'s previous key file back over the connection it still has open, and stops. anton's key is read from its private key (`ssh-keygen -y`), not the `.pub` file next to it, which could be stale. sshd is reloaded on every run, so a run stopped halfway can't leave it on old settings.
- **`papaya` must stay listed** (it's `head_admin` in `config/nodes.yml`): `./cluster` refuses an `admins.yml` without it, and its key file is never deleted. Removing it would lock `./cluster` and Ansible out of douglas1.
- **One apply at a time:** `./cluster` holds a lock (`/var/log/cluster-ops/apply.lock`) while it changes the machines, so two runs with different config can't undo each other.

Role: `ansible/roles/admin_access` (every machine), with `clusterlib/admins.py` checking the file. It writes `/etc/ssh/sshd_config.d/01-cluster-logins.conf`, checked with `sshd -t` before it's saved. sshd uses the first value it reads for each setting, and this file is read first, so it wins over `50-redhat.conf` and the rest of `sshd_config`. No `Match` block turns passwords back on.

## When
- A new admin, a new device, or a lost device: edit `config/admins.yml`, commit, then `./cluster apply --tags admin_access`.
- Automatically on every `./cluster apply`.

## Before you start
- **Never take away the key you're logged in with until another one is tested.** Keep a window open while you apply.
- The new device's key is made on that device (Mac: `ssh-keygen -t ed25519 -f ~/.ssh/anton_admin -C "<name> admin <device>"`; iPhone: Termius → Keychain → generate an Ed25519 key). Only the `.pub` line goes into the file.

## Steps
1. Add the key's line under the account's `keys:` in `config/admins.yml`, with the device in its comment. To remove a device, delete its line.
2. Commit, then `./cluster apply --tags admin_access` (about a minute and a half).
3. Test from the new device in a new window, with passwords refused:
   `ssh -i ~/.ssh/anton_admin -o IdentitiesOnly=yes -o PasswordAuthentication=no -p 52200 papaya@47.36.77.48`
4. Check which key it used: `sudo journalctl -u sshd --since -10min | grep Accepted`, and compare the fingerprint with `ssh-keygen -lf <(grep <device> config/admins.yml | sed 's/^ *- //')`.

### Removing an admin, or a lost device
1. Delete the device's key line (or the whole admin) from `config/admins.yml`, commit, `./cluster apply --tags admin_access`. The key file is rewritten, or deleted for a removed admin.
2. A removed admin also: `sudo usermod -L -e 1 <account>` and remove their sudo rule, on every machine. (Admin accounts other than `papaya` aren't managed by Ansible yet; add that with the second admin.)
3. `./cluster test --live -k test_admin_logins`.

## Checks
- **Automated:** `./cluster test --live -k test_admin_logins`:
  - every machine has exactly the listed keys (plus anton's key on the others), in root-owned files, and no key file for root
  - the key files on each machine are exactly the current admins' and the active customer users'
  - no admin key is also a customer's
  - the sshd settings (no passwords, no keyboard-interactive, no Kerberos, no root, the root-owned key files) for admins, root, test users and unknown users, from an outside, office, cluster and local address
  - sshd's penalty exemptions; Cockpit closed in the public zone
  - the public port really is anton (same host key)
  - real SSH connections to the office address, the public address and each cluster address are offered nothing but `publickey`, for `papaya`, root and a made-up user
  - root can't log in even with a key in its file (and sshd logs `ROOT LOGIN REFUSED`)
  - a fresh key works from a test user's root-owned file (restricted to local logins running `/bin/true`, and the file put back with `install` and `mv`, never emptied), and is refused from `papaya`'s `~/.ssh/authorized_keys`
  - an unlisted key is refused. Every refusal must be sshd's `Permission denied (publickey)`, not a timeout or a dropped connection
  - a fresh login from anton to the other machines still works
  - fail2ban's exemptions
- **Code tests:** `./cluster test --code -k test_admins` (every refusal in `clusterlib/admins.py`, and the repo's own file passing).
- **By hand:** `sudo sshd -T -C user=papaya,host=x,addr=203.0.113.5 | grep -E 'passwordauth|kbdinter|permitroot|authorizedkeysfile'`

## Undo
- Passwords back on for admins (emergency only, at the console): delete `PasswordAuthentication no` from `/etc/ssh/sshd_config.d/01-cluster-logins.conf`, then `sudo sshd -t && sudo systemctl reload sshd`. The next `./cluster apply` turns it off again, so fix `admins.yml` instead.
- Locked out (no working key): log in at anton's console as `papaya` with the password (console logins don't use sshd), add a working key to `/etc/ssh/authorized_keys/papaya`, then put it in `config/admins.yml` too.

## History
- 2026-11-28: second review: the key files inside the rollback, anton's key from its private key, `papaya` can't be removed, a reload every run, the positive control moved off `papaya`'s own file, root's refusal matched to the test's own address, and the apply lock.
- 2026-11-28: review by the advisor (Fable): stale key files deleted, sshd's penalty exemptions, Cockpit closed, the automatic rollback, and refusal tests that can't pass for the wrong reason.
- 2026-11-28: first version. Step 1 put the keys in place and turned root logins off, with passwords still on. After the phone key was tested (Termius, from 108.67.148.46), step 2 turned passwords off. Live tests 11/11.
