"""SOP-144, round 2: each shared module doing real work on a GPU, the way a customer would use it: in a job,
after `module load`. Run as test user zz01 (c0001). A job that can't get a GPU within 5 minutes (customers'
jobs hold them all) makes its test skip, saying so.

  cuda       nvcc builds a kernel for these GPUs (sm_120) and it runs
  ml         PyTorch on the GPU; a small transformer from transformers runs forward and backward on the GPU
  jax        JAX sees the GPU and multiplies on it
  chem       gpu4pyscf's Hartree-Fock energy of water on the GPU equals PySCF's on the CPU; OpenMM's CUDA
             platform runs; xtb, RDKit and Psi4 are there
  gromacs    a small water box runs on the GPU with gmx mdrun -nb gpu
  llama.cpp  sees the GPU through CUDA
"""

import os
import re
import shlex
import unittest

import yaml

from helpers import REPO, head, run

HEAD = head()
USER = "zz01"
with open(os.path.join(REPO, "config", "versions.yml")) as f:
    SOFTWARE = yaml.safe_load(f)["software"]
ENVS = {e["name"]: e for e in SOFTWARE.get("envs") or [] if e.get("default")}
CUDA = next(c for c in SOFTWARE.get("cuda") or [] if c.get("default"))
# ./cluster software refresh tests one candidate: CLUSTER_SOFTWARE_TEST=ml/2026.12. Then only that module's
# tests run, against that version; the others skip.
ONLY = os.environ.get("CLUSTER_SOFTWARE_TEST")
if ONLY:
    name, version = ONLY.split("/", 1)
    ENVS = {name: dict(ENVS[name], version=version)}


CANDIDATES = "/cluster/software/modulefiles-candidates"


def module(name):
    """What to load: the version under test (a candidate's module is in a folder of its own, which only these
    tests use), or the default."""
    if name not in ENVS and name != "cuda":
        raise unittest.SkipTest(f"testing only {ONLY}")
    loaded = f"{name}/{ENVS[name]['version']}" if name in ENVS else name
    candidate = os.path.join(CANDIDATES, loaded)
    hidden = ONLY or (ENVS.get(name) or {}).get("publish") is False        # a candidate, or held back
    return candidate if hidden and os.path.exists(candidate) else loaded    # module load takes a file's path too


def as_user(command, timeout=600):
    return run(HEAD, f"sudo -u {USER} bash -lc {shlex.quote('cd ~ && ' + command)}", timeout=timeout)


def in_job(test, command, gpus=1, minutes=15, timeout=1500):
    # A busy-GPU refusal makes helpers.run skip the test, but only when GPU nodes really are busy; anything else
    # (a credit or limit refusal) is a failure. The software refresh never promotes after such a skip.
    return as_user(f"srun --immediate=300 --job-name=cluster-test --time={minutes} --gpus={gpus} "
                   f"bash -lc {shlex.quote('cd /tmp && ' + command)}", timeout=timeout)


def setUpModule():
    r = run(HEAD, "sudo /usr/local/sbin/cluster-software check", timeout=120)
    if r.returncode != 0:
        raise AssertionError(f"shared software isn't all built: ./cluster software build (SOP-144)\n{r.stdout}")


class EveryModule(unittest.TestCase):
    def test_each_is_listed_and_loads_its_own_python(self):
        avail = as_user("module -t avail 2>&1").stdout
        for name, e in ENVS.items():
            with self.subTest(module=name):
                candidate = module(name).startswith(CANDIDATES)
                # A candidate isn't listed for customers (only these tests load it, by its file); the others are.
                self.assertEqual(f"{name}/{e['version']}" in avail, not candidate, avail)
                r = as_user(f"module load {module(name)} && command -v python && python -c 'import sys; print(sys.version)'")
                self.assertIn(f"/cluster/software/{name}/{e['version']}/bin/python", r.stdout, r.stderr)
                self.assertIn(e["python"], r.stdout)
        self.assertIn(f"cuda/{CUDA['version']}", avail)

    def test_customers_cant_change_them(self):
        for name, e in ENVS.items():
            with self.subTest(module=name):
                as_user(f"touch /cluster/software/{name}/{e['version']}/bin/x 2>&1")
                self.assertNotEqual(run(HEAD, f"test -e /cluster/software/{name}/{e['version']}/bin/x").returncode, 0)


class Cuda(unittest.TestCase):
    KERNEL = r'''
#include <cstdio>
__global__ void add(int *x) { x[threadIdx.x] += threadIdx.x; }
int main() {
  int *d, h[32] = {0};
  cudaMalloc(&d, sizeof h); cudaMemcpy(d, h, sizeof h, cudaMemcpyHostToDevice);
  add<<<1, 32>>>(d); cudaMemcpy(h, d, sizeof h, cudaMemcpyDeviceToHost);
  int s = 0; for (int i = 0; i < 32; i++) s += h[i];
  printf("SUM %d %s\n", s, cudaGetErrorString(cudaGetLastError()));
}
'''

    def test_nvcc_builds_for_these_gpus_and_it_runs(self):
        script = (f"module load {module('cuda')} && cat > k.cu <<'EOF'\n{self.KERNEL}\nEOF\n"
                  "nvcc --version | tail -2 && nvcc -arch=sm_120 -o k k.cu && ./k")
        r = in_job(self, script)
        self.assertIn(f"release {CUDA['version']}", r.stdout, r.stderr)
        self.assertIn("SUM 496 no error", r.stdout, r.stderr)


class ML(unittest.TestCase):
    def test_pytorch_and_a_transformer_on_the_gpu(self):
        code = ("import torch, transformers, datasets, accelerate, peft, lightning, sklearn, pandas\n"
                "from transformers import BertConfig, BertForMaskedLM\n"
                "m = BertForMaskedLM(BertConfig(hidden_size=64, num_hidden_layers=2, num_attention_heads=2,"
                " intermediate_size=128)).cuda()\n"
                "ids = torch.randint(0, 1000, (4, 32), device='cuda')\n"
                "out = m(input_ids=ids, labels=ids); out.loss.backward()\n"
                "print('ARCH', 'sm_120' in torch.cuda.get_arch_list(), torch.cuda.get_device_name(0))\n"
                "print('LOSS', out.loss.item() > 0, next(m.parameters()).grad is not None)\n")
        r = in_job(self, f"module load {module('ml')} && python -c {shlex.quote(code)}")
        self.assertIn("ARCH True NVIDIA GeForce RTX 5070 Ti", r.stdout, r.stderr)
        self.assertIn("LOSS True True", r.stdout, r.stderr)

    def test_bitsandbytes_runs_on_these_gpus(self):
        code = ("import torch, bitsandbytes as bnb\n"
                "l = bnb.nn.Linear8bitLt(64, 64, has_fp16_weights=False).cuda()\n"
                "print('BNB', l(torch.randn(2, 64, device='cuda', dtype=torch.float16)).shape)\n")
        r = in_job(self, f"module load {module('ml')} && python -c {shlex.quote(code)}")
        self.assertIn("BNB torch.Size([2, 64])", r.stdout, r.stderr)

    def test_jupyterlab_is_there(self):
        r = as_user(f"module load {module('ml')} && jupyter lab --version")
        self.assertRegex(r.stdout.strip(), r"^\d+\.\d+", r.stderr)


class Jax(unittest.TestCase):
    def test_jax_multiplies_on_the_gpu(self):
        code = ("import jax, jax.numpy as jnp\n"
                "x = jnp.ones((2048, 2048))\n"
                "print('DEV', jax.devices()[0].platform, float((x @ x)[0, 0]))\n")
        r = in_job(self, f"module load {module('jax')} && python -c {shlex.quote(code)}")
        self.assertIn("DEV gpu 2048.0", r.stdout, r.stderr)


class Chem(unittest.TestCase):
    def test_gpu4pyscf_gives_pyscfs_energy(self):
        code = ("import cupy\n"
                "from pyscf import gto, scf, dft\n"
                "from gpu4pyscf import scf as gscf, dft as gdft\n"
                "mol = gto.M(atom='O 0 0 0; H 0 0.757 0.587; H 0 -0.757 0.587', basis='cc-pvdz', verbose=0)\n"
                "e_cpu = scf.RHF(mol).kernel()\n"
                "mf = gscf.RHF(mol); e_gpu = mf.kernel()\n"
                "print('ENERGY', round(e_cpu, 6), abs(e_cpu - e_gpu) < 1e-6, isinstance(mf.mo_coeff, cupy.ndarray))\n"
                "k = gdft.RKS(mol, xc='b3lyp'); k.disp = 'd3bj'; e_d3 = k.kernel()\n"
                "c = dft.RKS(mol, xc='b3lyp'); c.disp = 'd3bj'; print('D3', abs(e_d3 - c.kernel()) < 1e-5)\n")
        r = in_job(self, f"module load {module('chem')} && python -c {shlex.quote(code)}")
        self.assertIn("ENERGY -76.02", r.stdout, r.stderr)
        self.assertIn("True True", r.stdout.split("ENERGY")[-1].splitlines()[0], "not the same energy, or not on the GPU")
        self.assertIn("D3 True", r.stdout, "B3LYP-D3 on the GPU (dispersion) didn't match the CPU")

    def test_openmm_runs_on_cuda(self):
        code = ("import openmm as mm, openmm.app as app, openmm.unit as u\n"
                "system = mm.System()\n"
                "for _ in range(100): system.addParticle(39.9)\n"
                "nb = mm.NonbondedForce()\n"
                "for _ in range(100): nb.addParticle(0, 0.34, 0.996)\n"
                "system.addForce(nb)\n"
                "import random; pos = [mm.Vec3(random.random()*3, random.random()*3, random.random()*3) for _ in range(100)]\n"
                "ctx = mm.Context(system, mm.LangevinIntegrator(300, 1, 0.002), mm.Platform.getPlatformByName('CUDA'))\n"
                "ctx.setPositions(pos); mm.LocalEnergyMinimizer.minimize(ctx); ctx.getIntegrator().step(100)\n"
                "print('OPENMM', ctx.getPlatform().getName())\n")
        r = in_job(self, f"module load {module('chem')} && python -c {shlex.quote(code)}")
        self.assertIn("OPENMM CUDA", r.stdout, r.stderr)

    def test_the_other_codes_are_there(self):
        r = as_user(f"module load {module('chem')} && xtb --version 2>&1 | grep -m1 version && crest --version 2>&1 | grep -m1 -i version"
                    " && python -c 'import rdkit, psi4, ase, MDAnalysis, pymatgen, phonopy, openff.toolkit, tblite; "
                    "print(\"IMPORTS OK\")'", timeout=900)
        self.assertIn("IMPORTS OK", r.stdout, r.stderr)


class Gromacs(unittest.TestCase):
    def setUp(self):
        if ENVS.get("gromacs", {}).get("publish") is False:
            self.skipTest("gromacs is held back from customers (publish: false in versions.yml): conda-forge's "
                          "build segfaults on these GPUs; see docs/todo.md")

    MDP = ("integrator=md\nnsteps=2000\ndt=0.002\ncutoff-scheme=Verlet\nnstlist=10\ncoulombtype=PME\n"
           "rcoulomb=1.0\nrvdw=1.0\ntcoupl=V-rescale\ntc-grps=System\ntau-t=0.1\nref-t=300\n"
           "constraints=h-bonds\nnstlog=1000\nnstenergy=1000\n")

    def test_a_water_box_runs_on_the_gpu(self):
        script = (f"module load {module('gromacs')} && gmx --version 2>&1 | grep -i 'GPU support' && "
                  "gmx solvate -cs spc216.gro -box 3 3 3 -o w.gro >/dev/null 2>&1 && "
                  "n=$(( $(grep -c SOL w.gro) / 3 )) && "
                  "printf '#include \"oplsaa.ff/forcefield.itp\"\\n#include \"oplsaa.ff/spce.itp\"\\n"
                  "[ system ]\\nwater\\n[ molecules ]\\nSOL %s\\n' $n > topol.top && "
                  f"printf {shlex.quote(self.MDP)} > md.mdp && "
                  "gmx grompp -f md.mdp -c w.gro -p topol.top -o md.tpr -maxwarn 1 >/dev/null 2>&1 && "
                  "gmx mdrun -deffnm md -nb gpu -ntmpi 1 -ntomp 4 >/dev/null 2>&1; "
                  "grep -m1 -E 'GPU|gpu' md.log; grep -m1 'Performance' md.log")
        r = in_job(self, script, minutes=20)
        self.assertRegex(r.stdout, r"GPU support:\s+CUDA", r.stderr)
        self.assertIn("Performance", r.stdout, r.stdout + r.stderr)


class LlamaCpp(unittest.TestCase):
    def test_it_sees_the_gpu(self):
        r = in_job(self, f"module load {module('llama.cpp')} && llama-server --list-devices 2>&1")
        self.assertRegex(r.stdout, r"CUDA0.*5070", r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
