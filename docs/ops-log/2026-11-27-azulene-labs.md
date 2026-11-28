# 2026-11-27: Azulene Labs (c6780) and its first user, nj95 (Nicolas)

## Why
Nicolas's own account, set up exactly like a customer's (SOP-210, SOP-211). The first non-test customer.

## Done
- `./cluster customer add --name "Azulene Labs" --billing-email nicolas@azulenelabs.com --storage-gb 500 --max-gpus 10 --yes` → **c6780**, GID 20003. 843 s (`20261127-223607-customer.log`).
- `./cluster user add c6780 --name "Nicolas Sawaya" --email nicolas@azulenelabs.com --key "ssh-ed25519 …Yxflob9ze5" --manager --max-gpus 10 --yes` → **nj95**, UID 10105. Key `SHA256:OWDtcPsxMgylLmgc6VPAw9aVR2+Zg5OpjY0EiogJuw4`. 859 s (`20261127-225031-user.log`).
- `./cluster credits grant c6780 10000 --ref AZULENE-2026-11` (ledger entry 413), expires 2027-11-28. `./cluster credits hourly` then set `cust-c6780` to `billing=12000000` (10,000 credits ÷ $0.50 per GPU-hour × 10 units × 60 minutes).

## Checked
- `nj95` and group `c6780` with the same IDs on anton and douglas1; `/cluster/home/nj95` is `0700 nj95:c6780`; `/cluster/projects/c6780` is `2770 root:c6780`; group quota 500 GiB.
- sshd for `nj95` from an office address: key only, from `/etc/ssh/authorized_keys/nj95`, no password.
- Slurm association `c6780/nj95`, QOS `cust-c6780`, `gres/gpu=10`.
- Two short jobs as `nj95` (529, 530): ran on douglas1 with an RTX 5070 Ti, 5 cores and 24 GB, `/tmp` on the scratch NVMe, the project folder writable.
- Not checked: a login from Nicolas's own computer (Claude doesn't have the private key).

## Notes
- Each of the two commands ran the whole playbook twice (preview, then apply): about 14 minutes each for a change that touches a few dozen tasks. To be sped up (todo).
