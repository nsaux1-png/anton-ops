"""The shared software in /cluster/software (SOP-144): what config/versions.yml asks for, where each piece
lives, and its module file and README. No network or root in here, so it has code tests
(tests/code/test_software.py); clusterlib/software_cli.py does the building.

  /cluster/software/miniforge/<version>/            conda for everyone (environments go in their own folders)
  /cluster/software/pytorch/<version>/              a conda environment: Python plus PyTorch's own wheels
  /cluster/software/<name>/<version>/               more conda environments (versions.yml envs:): ml, jax, chem...
  /cluster/software/cuda/<version>/                 NVIDIA's CUDA toolkit (nvcc), from its runfile
  /cluster/software/containers/<name>.sif           Apptainer images
  /cluster/software/modulefiles/<name>/<version>    what `module load` uses
  /cluster/software/README.md                       what's here and how to use it

Each built piece has a .cluster-built file next to it or inside it (when, which commit, what's in it) and is
never changed again. A customer's own environment can sit on top of a shared one:
  module load pytorch/<version>; python -m venv --system-site-packages ~/envs/mine
Their packages come first, the shared ones fill in. That works because each stack is a conda environment,
a Python of its own, not a venv: a venv made from a venv wouldn't see the first venv's packages.
"""

from dataclasses import dataclass, field

ROOT = "/cluster/software"
RESERVED_NAMES = {"miniforge", "pytorch", "cuda", "containers", "modulefiles"}
MARKER = ".cluster-built"
MINIFORGE_URL = "https://github.com/conda-forge/miniforge/releases/download/{v}/Miniforge3-{v}-Linux-x86_64.sh"


class SoftwareError(Exception):
    pass


@dataclass
class Stack:
    kind: str                 # miniforge, pytorch, env, cuda, container
    name: str                 # module name, or the image's name
    version: str
    path: str
    spec: dict = field(default_factory=dict)
    default: bool = False

    @property
    def module(self):
        """name/version for `module load`, or None (containers are used by path)."""
        return None if self.kind == "container" else f"{self.name}/{self.version}"

    @property
    def marker(self):
        return self.path + "." + MARKER.lstrip(".") if self.kind == "container" else f"{self.path}/{MARKER}"


ROLLING_STATUSES = ("candidate", "default", "kept", "failed")


def version_key(version):
    """Compare versions like 2026.11, 0.12.1, 9923: numbers as numbers."""
    import re
    return [int(x) if x.isdigit() else x for x in re.split(r"[.\-+_]", str(version))]


def with_rolling(versions, rolling):
    """versions.yml with config/software-rolling.yml's builds added: each a copy of the env it came from, at
    its own version. A rolling build that's the default takes the default from the others of its name."""
    import copy
    v = copy.deepcopy(versions)
    envs = (v.get("software") or {}).get("envs") or []
    for r in (rolling or {}).get("rolling") or []:
        if r.get("status") not in ROLLING_STATUSES:
            raise SoftwareError(f"software-rolling.yml: {r.get('name')} {r.get('version')}: unknown status")
        if r["status"] == "failed":
            continue
        base = next((e for e in envs if e["name"] == r["name"] and str(e["version"]) == str(r["from"])), None)
        if base is None or not base.get("rolling"):
            raise SoftwareError(f"software-rolling.yml: {r['name']} {r['version']} comes from {r['from']}, "
                                f"which isn't a rolling env in versions.yml")
        entry = dict(copy.deepcopy(base), version=str(r["version"]), default=r["status"] == "default",
                     candidate=r["status"] == "candidate")
        if entry["default"]:
            for e in envs:
                if e["name"] == r["name"]:
                    e["default"] = False
        envs.append(entry)
    return v


def stacks(versions, root=ROOT):
    """Everything config/versions.yml asks for, in build order (miniforge first: the others need it)."""
    sw = versions.get("software") or {}
    out = []
    mf = sw.get("miniforge")
    if mf:
        out.append(Stack("miniforge", "miniforge", mf["version"], f"{root}/miniforge/{mf['version']}", mf, True))
    pytorch = sw.get("pytorch") or []
    if pytorch and not mf:
        raise SoftwareError("the pytorch stacks are built with miniforge: add software.miniforge")
    if sum(1 for p in pytorch if p.get("default")) > 1:
        raise SoftwareError("only one pytorch version can be the default")
    for p in pytorch:
        for key in ("version", "python", "index", "packages"):
            if key not in p:
                raise SoftwareError(f"pytorch {p.get('version', '?')}: missing {key}")
        out.append(Stack("pytorch", "pytorch", p["version"], f"{root}/pytorch/{p['version']}", p,
                         bool(p.get("default"))))
    envs = sw.get("envs") or []
    if envs and not mf:
        raise SoftwareError("the envs are built with miniforge: add software.miniforge")
    for e in envs:
        for key in ("name", "version", "python", "description"):
            if key not in e:
                raise SoftwareError(f"env {e.get('name', '?')} {e.get('version', '?')}: missing {key}")
        if e["name"] in RESERVED_NAMES:
            raise SoftwareError(f"env {e['name']}: that name is taken (a stack of its own kind)")
        for step in e.get("pip") or []:
            if not step.get("packages"):
                raise SoftwareError(f"env {e['name']} {e['version']}: a pip step without packages")
        out.append(Stack("env", e["name"], str(e["version"]), f"{root}/{e['name']}/{e['version']}", e,
                         bool(e.get("default"))))
    for c in sw.get("cuda") or []:
        for key in ("version", "runfile", "md5"):
            if key not in c:
                raise SoftwareError(f"cuda {c.get('version', '?')}: missing {key}")
        out.append(Stack("cuda", "cuda", str(c["version"]), f"{root}/cuda/{c['version']}", c, bool(c.get("default"))))
    for name in {s.name for s in out if s.kind in ("env", "cuda")}:
        if sum(1 for s in out if s.name == name and s.default) > 1:
            raise SoftwareError(f"only one {name} version can be the default")
    for c in sw.get("containers") or []:
        if "@sha256:" not in c.get("image", ""):
            raise SoftwareError(f"container {c.get('name', '?')}: pin the image by digest (…@sha256:…)")
        out.append(Stack("container", c["name"], c["image"].rsplit("@sha256:", 1)[1][:12],
                         f"{root}/containers/{c['name']}.sif", c))
    names = [s.path for s in out]
    if len(names) != len(set(names)):
        raise SoftwareError("two entries in software: would build to the same place")
    return out


def module_text(stack, miniforge):
    """The module file for a stack. `miniforge` is the miniforge Stack (for conda's shell setup)."""
    head = f"#%Module1.0\n## Managed by cluster-software (SOP-144). Don't edit: it's rebuilt from config/versions.yml.\n"
    if stack.kind == "miniforge":
        return (head +
                f'module-whatis "conda and mamba (Miniforge {stack.version}). Your environments go in ~/.conda."\n'
                "conflict miniforge\n"
                f"source-sh bash {stack.path}/etc/profile.d/conda.sh\n")
    if stack.kind == "pytorch":
        pkgs = ", ".join(stack.spec["packages"])
        return (head +
                f'module-whatis "PyTorch: {pkgs}; Python {stack.spec["python"]}"\n'
                "proc ModulesHelp { } {\n"
                '    puts stderr "Add your own packages on top: python -m venv --system-site-packages ~/envs/mine"\n'
                "}\n"
                "conflict pytorch\n"
                f"prepend-path PATH {stack.path}/bin\n")
    if stack.kind == "env":
        return (head +
                f'module-whatis "{stack.spec["description"]}; Python {stack.spec["python"]}"\n'
                "proc ModulesHelp { } {\n"
                '    puts stderr "Add your own packages on top: python -m venv --system-site-packages ~/envs/mine"\n'
                "}\n"
                f"conflict {stack.name}\n"
                # As conda activate would: CuPy (gpu4pyscf) finds the CUDA headers it compiles kernels with
                # through it, in conda's targets/x86_64-linux/include (found by the GPU tests, 2026-11-28).
                f"setenv CONDA_PREFIX {stack.path}\n"
                f"prepend-path PATH {stack.path}/bin\n")
    if stack.kind == "cuda":
        return (head +
                f'module-whatis "NVIDIA CUDA toolkit {stack.version}: nvcc and the CUDA libraries, for building GPU '
                f'code (frameworks bring their own runtime)"\n'
                "conflict cuda\n"
                f"setenv CUDA_HOME {stack.path}\n"
                f"setenv CUDA_PATH {stack.path}\n"
                f"prepend-path PATH {stack.path}/bin\n"
                f"prepend-path LD_LIBRARY_PATH {stack.path}/lib64\n")
    raise SoftwareError(f"no module file for {stack.kind}")


def version_file_text(version):
    """modulefiles/<name>/.version: which version `module load <name>` picks."""
    return f'#%Module1.0\nset ModulesVersion "{version}"\n'


def readme_text(all_stacks, built):
    """/cluster/software/README.md: what's here (built ones only) and how to use it."""
    lines = ["# Shared software", "",
             "Built and kept by the cluster's admins. Free: none of it counts against your storage limit.",
             "Read-only: install your own packages in your home or project folder. See /cluster/docs/guide.md.", ""]
    mods = [s for s in all_stacks if s.module and s.path in built and not s.spec.get("candidate")
            and s.spec.get("publish") is not False]
    if mods:
        lines += ["## Modules (`module avail`, `module load <name>`)", ""]
        lines += [f"- `module load {s.module}`" + (" (the default)" if s.default and s.kind != "miniforge" else "")
                  + (f": {s.spec['description']}" if s.kind == "env" else "")
                  + (": NVIDIA's CUDA toolkit (nvcc), for building GPU code" if s.kind == "cuda" else "")
                  for s in mods]
        lines += ["", "Your own packages on top of a shared PyTorch:", "```bash",
                  "module load pytorch", "python -m venv --system-site-packages ~/envs/mine",
                  "source ~/envs/mine/bin/activate", "pip install transformers   # only your extras use your storage",
                  "```", ""]
    containers = [s for s in all_stacks if s.kind == "container" and s.path in built]
    if containers:
        lines += ["## Container images (Apptainer)", ""]
        lines += [f"- `{s.path}`: {s.spec.get('tag', s.spec['image'])}" for s in containers]
        lines += ["", "```bash", f"apptainer exec --nv {containers[0].path} python train.py", "```", ""]
    return "\n".join(lines) + "\n"
