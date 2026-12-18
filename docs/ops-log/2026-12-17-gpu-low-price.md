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
