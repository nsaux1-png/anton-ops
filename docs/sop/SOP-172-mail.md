# SOP-172: Mail: alerts, weekly test results, job emails
**Status:** built 2026-11-28; off until the app password is in place

## Purpose
- **Postfix on anton sends mail through Google Workspace** (`mail_relay` in `config/nodes.yml`, `smtp.gmail.com:587`), encrypted, logged in as `mail_from` (`nicolas@copperandstone.ai`, decided 2026-11-28: "we'll have to use nicolas for now") with an **app password** in `/etc/cluster/secrets/smtp-password`. That file is put there by an admin, root-only, never in the repo. Until it exists, everything is set up but nothing is sent, and `./cluster health` says "mail: off".
- **Only root, slurm and the head admin may send** (`authorized_submit_users`): customers can't use the cluster to send mail. Postfix has **no SMTP listener at all** (mail goes in only through the `sendmail` command, where that rule applies): a listener even on `127.0.0.1:25` would let any local user relay through our account by talking SMTP. Job names and subjects lose their control characters, so a newline in a job name can't add a header.
- **What's sent, to `mail_to`:**
  - **alerts:** `cluster-health-alert.timer` runs `./cluster health --alert` every 15 minutes, and mails only when what's failing changes: a problem once it has failed **two runs in a row**, and its clearing once it has passed two in a row, so a flapping check can't mail every 15 minutes. If the check itself crashes (an SSH timeout, say), that's mailed once. It leaves no run log each time; each alert is in the journal (`journalctl -t cluster-health`).
  - **a daily summary at 8:00** ("daily: all OK" or the problems). **If it doesn't come, something is wrong with anton itself** (down, or its mail broken): nothing on anton can tell you that.
  - **the weekly test results:** `./cluster test --mail` (the Sunday 03:00 run, SOP-191): passed or failed, the failures, the skips, and where the whole log is.
- **Slurm's job emails** (`--mail-type`) go through `cluster-slurm-mail` (Slurm's `MailProg`), **only to the address we have for the job's user** in `customers.yml`, whatever `--mail-user` says, **at most 20 per user per hour** (then one note that more were dropped), so a big array with `--mail-type=ALL` can't use up the account's daily sending limit. While mail is off, job emails are dropped, not queued (they'd all go out at once later). A user's address must be one plain address (no lists). A user with no address gets nothing (logged: `journalctl -t cluster-slurm-mail`). The address list is `/etc/cluster/mail-users`, readable only by root and slurm.

Role: `ansible/roles/mail` (anton). Code: `clusterlib/mail.py`, `cluster` (`health --alert`, `test --mail`).

## Turning it on: the app password
1. With 2-Step Verification on for the account, make an app password at **myaccount.google.com/apppasswords** (name it "anton cluster"). Google shows it once.
2. On anton: `sudo sh -c 'umask 077; cat > /etc/cluster/secrets/smtp-password'`, paste it, Enter, Ctrl-D.
3. `./cluster apply --tags mail`, then `./cluster health` shows "mail: to …; queue: empty", and `echo test | mail -s test nicolas@copperandstone.ai` arrives.

Changing the password: the same steps. A Google account password change revokes app passwords: make a new one.

## Checks
- **Code tests:** `./cluster test --code -k test_mail`.
- **Live tests:** `./cluster test --live -k test_mail`: postfix on localhost only; through the relay, encrypted; a customer can't send; the password root-only; mail on exactly when the password is there; Slurm's MailProg sends only to the user's own address (asked to send to `attacker@example.com`, it doesn't); the timers.
- **By hand:** `mailq` (anything stuck), `sudo journalctl -u postfix --since today`.

## History
- 2026-11-28: first version.
