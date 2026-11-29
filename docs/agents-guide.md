# AGENTS.md: for AI agents working on this GPU cluster

You are on a shared Slurm GPU cluster run by Copper and Stone. The person you work for pays for every GPU-hour
and every GiB stored, out of their company's prepaid credit. The full guide for people is
`/cluster/docs/guide.md`; this is the short version, with the rules that matter most to an agent.

## Where you are
- **The login node** (where you are now) is for editing, installing, downloading and submitting jobs. Each
  user gets 4 cores and 6 GB here; anything bigger is stopped. **Never train, run benchmarks or process data
  here: submit a job.**
- **GPU work runs in Slurm jobs** on the GPU node (10× RTX 5070 Ti, 16 GB each). Each GPU comes with 5 cores
  (Slurm counts 10 CPUs) and 24 GB of memory; you can't ask for more per GPU. Need more memory? More GPUs.
- **Jobs have no internet.** Download data, models and packages on the login node first, into the home or
  project folder; `pip install` inside a job fails.
- No sudo, no root, no Docker. Containers: Apptainer (`apptainer exec --nv image.sif ...`).

## Running a job
```bash
sbatch --gpus=1 --time=02:00:00 --wrap "python train.py"     # or a script with #SBATCH lines
squeue --me                    # your jobs; the last column says why one is waiting
sacct -j <jobid>               # a finished job's state, time and exit code
scancel <jobid>
srun --gpus=1 --time=30 --pty bash   # interactive, for debugging only: it's billed while open
```
- Always give `--time`: 1 hour if you don't, 7 days at most (your account may allow less).
- **Pick a tier with `-p`:**

  | Partition | Price | Use for |
  |---|---|---|
  | `gpu-low` | 0.5× | Work that can be stopped and restarted. It **can be stopped** for other jobs: it gets `SIGTERM`, 10 minutes, then is requeued. Save checkpoints and resume from the newest. |
  | `gpu` | 1× | The default |
  | `gpu-debug` | 1× | Quick tests: 1 GPU, 2 hours, 1 job at a time; goes ahead in the queue |
  | `gpu-high` | 1.5× | Urgent only: first in the queue; 3 jobs per person |

- A job over a limit is refused when submitted (the message says which), or waits (`squeue --me` shows
  why). Don't resubmit in a loop: fix the request.
- Jobs are killed at their time limit (`SIGTERM`, then `SIGKILL` 60 s later). Ask for a warning with
  `#SBATCH --signal=B:USR1@600` and save a checkpoint when it comes. See section 5 of the guide.
- A job that runs out of memory is killed (`OUT_OF_MEMORY` in `sacct`).

## Files and storage
| Path | What |
|---|---|
| `~` (`/cluster/home/<user>`) | Private to the user |
| `/cluster/projects/<company>` | Shared with the user's colleagues |
| `/tmp` inside a job | Fast local disk, private to the job, **deleted when it ends**; about 350 GiB per GPU |
| `/cluster/software` | Shared software, read-only, free |

- The company has **one storage limit** for all its users' files, billed on the month's peak. Check with
  `mystorage`; `df -h ~` shows the limit. Clean up caches you made (`pip cache purge`, `conda clean -a`,
  `~/.cache/huggingface`).
- **Nothing is backed up.** Don't delete or overwrite the user's data without being asked; keep results the
  user will want somewhere they can find them.

## Software
- `module avail`, then e.g. `module load pytorch` (PyTorch for these GPUs) or `module load miniforge` (conda).
  The shared stacks don't use the user's storage.
- Add packages on top of a shared stack instead of reinstalling it:
  `module load pytorch && python -m venv --system-site-packages ~/envs/mine && source ~/envs/mine/bin/activate`.
- These GPUs are Blackwell (`sm_120`): code built for CUDA older than 12.8 fails with "no kernel image".

## Money
- `credits`: the company's available credit. `prices`: this user's own prices, per tier. `myusage`: jobs and
  what each cost.
- When the credit runs out, new jobs wait and running ones get 10 more minutes. **Ask the user before
  starting anything big or long**: GPUs × hours × the tier's price, and check `credits` first.
- A job is billed for what it reserves, whether it uses it or not: don't ask for GPUs a job won't use.

## Never
- Mine cryptocurrency, attack or scan other systems, or try to get around limits, quotas or another user's
  files: the account is closed.
- Put regulated data here (health records, personal data, export-controlled data).
- Share the account or its SSH keys.

Help: nicolas@copperandstone.ai (include the username, the job ID and what you expected).
