# 2026-12-17: gpu-low goes from 0.5x to 0.8x

**Asked by:** the owner, 2026-12-17: "gpu-low should be 0.8x".

## Before
- `./cluster health`: everything OK except mail (off on purpose: no app password; mail is paused by the owner's choice, 2026-12-17).
- No jobs in `gpu-low` (`squeue -p gpu-low` empty).

## Change
- `config/rates.yml`: `tiers: gpu-low: 0.8` (was 0.5). Slurm's billing weights for `gpu-low` follow: a GPU is 8 units (was 5).
- The login message, the user guide, the agents guide, `status.md` and `slurm-design.md` say 0.8x.
- Jobs are charged from the billing units Slurm recorded when they ran, so jobs that already ran in gpu-low keep the 0.5x price.

## Applied and tested
(results below)

## Later the same day
- The full apply for gpu-low finished cleanly (1127 s). Slurm's weights: gpu-low `GRES/gpu=8, CPU=0.8`; gpu 10 / 1.0; gpu-high 15 / 1.5.
- **Vladimir Ladygin added to Azulene Labs (c6780) as `kh60`**: a regular user, one key (his MacBook Pro, `SHA256:P6ka2Kd55nH/r640WeVZpX9g0CQ1SHX04EQTkbzEji0`). `./cluster user add` (accounts parts only, 477 s); its second preview found nothing left to change. On both machines (uid 10107) and in Slurm (account c6780, QOS cust-c6780).
- **Azulene Labs' own prices** (the owner, 2026-12-17): 0.05 per GPU-hour, 0.01 per core-hour, 0.01 per GiB-month. Jobs started from the next sync are charged at them; storage this month stays at the price of the month's first reading (0.05).
