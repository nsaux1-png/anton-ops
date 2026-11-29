# SOP-144: Shared software (`/cluster/software`)
**Status:** proved 2026-10-21 ([ops log](../ops-log/2026-10-21-douglas1-setup.md))

## Purpose
Software every customer can use without spending their own storage on it (decided 2026-10-21: "it's not fair to force people to use up 20 GB of their storage on software"). It lives on the RAID, and every node sees it over NFS. It's read-only for customers, and free.

| What | Where | How customers use it |
|---|---|---|
| Miniforge (conda and mamba) | `/cluster/software/miniforge/<version>` | `module load miniforge`, then `conda create -p ~/envs/x …`. Their environments and conda's cache go in their own folder. |
| PyTorch: a conda environment with PyTorch's own wheels | `/cluster/software/pytorch/<version>` | `module load pytorch`. Their own packages go on top: `python -m venv --system-site-packages ~/envs/mine`. Their versions come first, ours fill in. |
| Container images (Apptainer) | `/cluster/software/containers/<name>.sif` | `apptainer exec --nv <image> python train.py` |
| Module files and a README | `/cluster/software/modulefiles`, `/cluster/software/README.md` | `module avail` |

Each stack is a conda environment (a Python of its own), not a venv. A venv made from a venv wouldn't see the first venv's packages, so layering a customer's venv on top wouldn't work.

**What's built** is set in `config/versions.yml` (`software:`): versions, checksums, the image digest. Each version is built once into its own folder and never changed. A new version is a new entry, built next to the old one, and becomes the default when it's marked `default: true`. A failed build removes what it half built.

**The pieces:**
- `clusterlib/software.py`: what to build, and the module files and README. It has code tests.
- `clusterlib/software_cli.py`: the root tool `cluster-software`, installed by the `shared_software` role on the storage server.
- `./cluster software list | build [name] | check`

## Round 2 (planned 2026-11-28)
Asked for 2026-11-28: "typical HPC software", so people use less of their storage. Thought through with the advisor's independent list (Fable), against what's on conda-forge and PyPI that day.

**What eats a customer's storage:** a PyTorch environment is 6-8 GB, most of it NVIDIA's libraries. Model weights (5-50 GB each) and pip, conda and Hugging Face caches are the rest. Shared stacks save 10-20 GB per user and the hour it takes to install them.

**The rules for choosing:**
- It must run on these GPUs: Blackwell (`sm_120`) needs code built with CUDA 12.8 or newer, and the driver (R580, 580.105.08) runs CUDA up to 13.0. Anything built for CUDA 13.1+ waits for a newer driver.
- **One CUDA major per environment.** Mixing CUDA 12 and 13 libraries in one Python loads two sets and wastes gigabytes.
- **conda-forge and PyPI only.** Anaconda's `defaults` channel needs a paid licence for commercial use.
- Worth the upkeep for one node and one admin: prebuilt packages, no Spack or EasyBuild. Each stack has a live test that really uses a GPU.
- No licensed codes (VASP, Gaussian, ORCA, AMBER, MATLAB): customers bring their own.

**Round 2:**

| Module | How | What's in it | Why |
|---|---|---|---|
| `cuda/13.0` | NVIDIA's runfile, toolkit only, plus cuDNN | `nvcc`, the CUDA libraries and headers, cuDNN | For building GPU code: CUDA extensions, custom kernels, packages without wheels. PyTorch and the others bring their own runtime. |
| `ml/<date>` | conda env, PyTorch's own wheels and PyPI | PyTorch 2.14.1 (CUDA 13.0), torchvision, transformers, datasets, accelerate, peft, safetensors, tokenizers, sentencepiece, huggingface_hub, bitsandbytes, Lightning, einops, TensorBoard, JupyterLab, numpy, scipy, pandas, scikit-learn, matplotlib, OpenCV (headless) | What most ML customers install first. `pytorch` stays as it is, the small one. |
| `jax/<version>` | conda env, PyPI | JAX 0.12 with its CUDA 13 plugin | Research ML, and ML for chemistry and physics |
| `chem/<date>` | conda env, conda-forge (CUDA 13.0 builds) plus gpu4pyscf from PyPI | PySCF, gpu4pyscf, geomeTRIC, DFT-D3/D4, xtb, tblite, CREST, ASE, RDKit, Open Babel, OpenMM, PDBFixer, OpenFF toolkit, MDAnalysis, mdtraj, pymatgen, phonopy, spglib, Psi4 | Computational chemistry and materials (the owner's own field). GPU: gpu4pyscf, OpenMM. |
| `gromacs/2026.3` | conda env, conda-forge's GPU build (it brings CUDA 12.9) | GROMACS, single node, thread-MPI | The most-used MD code, and fast on consumer GPUs (mixed precision) |
| `llama.cpp/<build>` | conda env, conda-forge's CUDA 13.0 build | `llama-cli`, `llama-server` | Running GGUF models fits 16 GB cards |
| every machine | dnf | `ninja-build`, GCC 14 (`gcc-toolset-14`), `pigz`, `nvtop`, `rclone`, `aria2` | Builds, compression, transfers. The rest (cmake, git-lfs, tmux, htop…) is there already (SOP-143). |

**Left for later, when a customer asks:** CUDA 12.9 (for source builds that need CUDA 12), vLLM (it pins its own PyTorch), machine-learned potentials (MACE and similar pin their own PyTorch, and some weights are academic-only), TensorFlow and RAPIDS images, LAMMPS for GPUs, CP2K and Quantum ESPRESSO (double precision, which these cards are slow at), shared model weights (each model's licence first), R and Julia.

**Risks, and what the tests check:**
- `sm_120`: a package with its own GPU code built before CUDA 12.8 fails with "no kernel image". Every stack's test runs real GPU work, not just an import.
- gpu4pyscf is double precision, which these cards do at 1/64 of their single-precision speed: fine for small molecules. Tell customers before they plan big jobs on it.
- Start-up over NFS: a big environment is tens of thousands of small files. The tests time a cold start, as they do for `pytorch`.

## Monthly updates, tested first (2026-11-28)
The owner, 2026-11-28: "a cron job or something that periodically updates these packages and tests the updates". `cluster-software-refresh.timer` runs `./cluster software refresh` every night at 01:00; most nights it has nothing to do:
1. **Rolling envs** (`rolling: true` in `versions.yml`: `ml`, `chem`) get a **candidate** with this month's packages, `ml/2026.12`, written to `config/software-rolling.yml` and committed. Pinned packages in them (PyTorch 2.14.1+cu130, gpu4pyscf, PySCF...) stay pinned.
2. It's built (as the unprivileged build user, like every round-2 build) and **tested on the GPUs** with the same live tests as the current version (`CLUSTER_SOFTWARE_TEST=ml/2026.12 ... -k test_software_round2`).
3. **Every test passed, none skipped:** it becomes the default. If some were skipped (the GPUs were busy), it stays a candidate and is tested again the next night. A skipped test is never a pass (`module load ml`). The previous version stays (status `kept`), so running jobs and customers' own environments built on it keep working; `module load ml/2026.11` still works.
4. **Anything failed:** the candidate is removed and the default stays as it was.
5. **Pinned envs** (`jax`, `gromacs`, `llama.cpp`, and `cuda`) are never upgraded on their own: their pins encode what the driver runs (CUDA 13.0 at most) and these GPUs need. The refresh checks conda-forge for newer versions of what they `watch:` and lists them, for a person to decide (a new `versions.yml` entry, built and tested like any other).
6. Versions of a rolling env beyond the newest 3 are listed as removable; removing one is a person's decision (`./cluster software remove ml/2026.09`), since a customer may still use it.
7. The result is mailed to the alert address (SOP-172), and every step is a logged `./cluster` run with its commits.

Disk: round 2 is about 45 GB; with 3 versions of the rolling envs kept, about 90-130 GB of the RAID's 3.6 TB.

## When
- First setup, and whenever `config/versions.yml` gets a new version.
- Choosing a new PyTorch: the newest release with a build for the CUDA version the driver supports (R580: up to 13.0) and for these GPUs (Blackwell: 12.8 or newer). For example, 2.14.1 has builds for 12.6, 13.0 and 13.2: 12.6 can't run on Blackwell and 13.2 needs a newer driver, so it's 13.0. torchvision's matching release goes with it. torchaudio is left out while its releases lag behind torch's.

## Steps
1. Edit `config/versions.yml` and commit.
2. `./cluster apply`: installs the new `versions.yml` for the tool.
3. `./cluster software build`: downloads and builds whatever isn't built yet. PyTorch is about 4 GB of downloads, an image about 3 GB, so expect tens of minutes.
4. `./cluster software check`, then the tests.

## Checks
- **Code tests:** `./cluster test --code -k test_software`
- **Live tests:** `./cluster test --live -k test_software`, run as a test user:
  - the modules are there, and `module load pytorch` picks the default
  - PyTorch on one GPU (Blackwell, the right version; the result matches the CPU's)
  - two GPUs talking over NCCL
  - the start-up time over NFS (logged; must be under 2 minutes)
  - a customer's venv on top: the job sees both, their versions win, and only the extras use their storage
  - the shared conda makes environments in their folder, used in a job
  - the container image runs with its GPU
  - customers can't change the shared software or pip-install into it

## Undo
- A version: delete its folder, its `.cluster-built` file and its module file, and take it out of `config/versions.yml`. Only after telling customers, since jobs may use it.
- Everything: remove the `shared_software` role from `ansible/site.yml`, then delete `/cluster/software/*` except the folder itself.

## History
- 2026-11-28: round 2's builds run as the unprivileged `cluster-swbuild` user (downloaded install scripts never run as root on the head node), pip takes wheels only, versions pinned in an earlier pip step can't change in a later one (checked after the build), `pip check` is recorded, and an interrupted build leaves nothing behind (the advisor's review 6).
- 2026-11-28: round 2 in `versions.yml` (`envs:` and `cuda:`): `ml`, `jax`, `chem`, `gromacs`, `llama.cpp` as conda environments, each with its CUDA version fixed while solving, and `cuda/13.0` from NVIDIA's runfile (MD5 checked). Live tests: `tests/live/test_software_round2.py`, real GPU work for each.
- 2026-10-21: first version. Built Miniforge 26.7.2-1, PyTorch 2.14.1 for CUDA 13.0 and the matching image in 270 s; 12 live tests. Proof run: Miniforge and all module files deleted, `check` failed, one `build` restored them.
