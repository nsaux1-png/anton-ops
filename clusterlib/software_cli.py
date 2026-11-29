"""cluster-software: builds and checks the shared software in /cluster/software, on the storage server
(SOP-144). Runs as root; admins use ./cluster software. Builds whatever config/versions.yml asks for that
isn't built yet, and never changes a built version. A failed build leaves nothing behind.
"""

import argparse
import datetime
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.request

import yaml

from clusterlib import software as sw

VERSIONS = "/etc/cluster/config/versions.yml"
ROLLING = "/etc/cluster/config/software-rolling.yml"
BUILD_USER = "cluster-swbuild"    # round 2's builds run as this unprivileged user (role shared_software)
CONDARC = """# Managed by cluster-software (SOP-144). This conda is shared and read-only: your environments and the
# packages they're made from go in your own folder (they count against your storage limit).
channels: [conda-forge]
envs_dirs: [~/.conda/envs]
pkgs_dirs: [~/.conda/pkgs]
auto_activate_base: false
"""


def load(path=VERSIONS, rolling=ROLLING):
    with open(path) as f:
        versions = yaml.safe_load(f)
    try:
        with open(rolling) as f:
            versions = sw.with_rolling(versions, yaml.safe_load(f))
    except FileNotFoundError:
        pass
    return sw.stacks(versions)


def is_built(stack):
    return os.path.exists(stack.marker)


def say(text):
    print(text, flush=True)


def run(cmd, env=None, as_builder=False):
    """A build step. as_builder: as BUILD_USER, so downloaded install scripts never run as root."""
    if as_builder:
        cmd = ["runuser", "-u", BUILD_USER, "--", "env"] + [f"{k}={v}" for k, v in sorted((env or {}).items())
                                                           if k in BUILDER_ENV] + cmd
    say("$ " + " ".join(cmd))
    # From the build folder: the build user can't enter the admin's own folder (conda's worker processes chdir to
    # the starting folder, and failed with "Permission denied: /home/papaya/cluster", 2026-11-28).
    subprocess.run(cmd, check=True, env=env, cwd=(env or {}).get("HOME") if as_builder else None)


BUILDER_ENV = ("HOME", "TMPDIR", "CONDA_PKGS_DIRS", "CONDA_OVERRIDE_CUDA", "PIP_NO_CACHE_DIR", "PATH", "LANG",
               "CONDA_REMOTE_MAX_RETRIES", "CONDA_REMOTE_BACKOFF_FACTOR", "CONDA_REMOTE_READ_TIMEOUT_SECS",
               "PIP_RETRIES", "PIP_TIMEOUT")


def builder_owns(*paths):
    import pwd
    u = pwd.getpwnam(BUILD_USER)
    for p in paths:
        os.chown(p, u.pw_uid, u.pw_gid)


def hand_to_root(path):
    """What the build user made, now root's and read-only for everyone else."""
    for top, dirs, files in os.walk(path):
        for name in [top] + [os.path.join(top, n) for n in dirs + files]:
            os.lchown(name, 0, 0)
            if not os.path.islink(name):
                mode = os.lstat(name).st_mode
                os.chmod(name, mode & ~0o022)


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def build_env_vars(tmp):
    """Downloads and unpacking go to the build folder on the RAID, not anton's system disk. Gigabytes come over
    the shared office network, so downloads retry patiently (the first jax build failed on connections, 2026-11-28)."""
    return dict(os.environ, TMPDIR=tmp, APPTAINER_TMPDIR=tmp, PIP_NO_CACHE_DIR="1", CONDA_REMOTE_MAX_RETRIES="10",
                CONDA_REMOTE_BACKOFF_FACTOR="3", CONDA_REMOTE_READ_TIMEOUT_SECS="120", PIP_RETRIES="10",
                PIP_TIMEOUT="120")


def write_marker(stack, **extra):
    info = {"built_at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
            "by": os.environ.get("SUDO_USER", "root"), "kind": stack.kind, "version": stack.version,
            "spec": stack.spec, **extra}
    with open(stack.marker, "w") as f:
        json.dump(info, f, indent=2)
        f.write("\n")


def build_miniforge(stack, tmp):
    url = sw.MINIFORGE_URL.format(v=stack.version)
    installer = os.path.join(tmp, "miniforge.sh")
    say(f"downloading {url}")
    urllib.request.urlretrieve(url, installer)
    digest = sha256(installer)
    if digest != stack.spec["sha256"]:
        raise sw.SoftwareError(f"miniforge {stack.version}: checksum {digest} isn't the pinned one")
    run(["bash", installer, "-b", "-p", stack.path], env=build_env_vars(tmp))
    with open(os.path.join(stack.path, ".condarc"), "w") as f:
        f.write(CONDARC)
    write_marker(stack, sha256=digest)


def build_pytorch(stack, miniforge, tmp):
    env = build_env_vars(tmp)
    env["CONDA_PKGS_DIRS"] = os.path.join(miniforge.path, "pkgs")   # the shared conda's own cache, while root builds
    run([os.path.join(miniforge.path, "bin", "conda"), "create", "-y", "-p", stack.path,
         f"python={stack.spec['python']}", "pip", "--override-channels", "-c", "conda-forge"], env=env)
    pip = os.path.join(stack.path, "bin", "pip")
    run([pip, "install", "--index-url", stack.spec["index"]] + list(stack.spec["packages"]), env=env)
    frozen = subprocess.run([pip, "freeze"], check=True, capture_output=True, text=True, env=env).stdout
    with open(os.path.join(stack.path, "cluster-packages.txt"), "w") as f:
        f.write(frozen)
    write_marker(stack, packages=frozen.split())


def build_env(stack, miniforge, tmp):
    """A conda environment from conda-forge (versions.yml envs:), then pip steps on top. Its CUDA version is
    fixed while solving (cuda-version, and CONDA_OVERRIDE_CUDA: anton, where it's built, has no GPU), so
    nothing in it needs a newer CUDA than the driver runs. What went in is recorded next to it."""
    spec = stack.spec
    env = build_env_vars(tmp)
    env.update(HOME=tmp, CONDA_PKGS_DIRS=os.path.join(tmp, "pkgs"))
    conda = os.path.join(miniforge.path, "bin", "conda")
    wanted = [f"python={spec['python']}", "pip"] + list(spec.get("conda") or [])
    if spec.get("cuda"):
        env["CONDA_OVERRIDE_CUDA"] = str(spec["cuda"])
        wanted.append(f"cuda-version={spec['cuda']}")
    os.makedirs(os.path.dirname(stack.path), mode=0o755, exist_ok=True)
    os.mkdir(stack.path, 0o755)
    builder_owns(stack.path)
    create = [conda, "create", "-y", "-p", stack.path, "--override-channels", "-c", "conda-forge"] + wanted
    for attempt in (1, 2, 3):          # the office link drops connections under load (jax, gromacs: 2026-11-28)
        try:
            run(create, env=env, as_builder=True)
            break
        except subprocess.CalledProcessError:
            if attempt == 3:
                raise
            say(f"{stack.module}: conda create failed (try {attempt} of 3); again in a minute")
            shutil.rmtree(stack.path, ignore_errors=True)
            os.mkdir(stack.path, 0o755)
            builder_owns(stack.path)
            import time
            time.sleep(60)
    pip = os.path.join(stack.path, "bin", "pip")
    pins = {}          # name -> version pinned by an earlier step: later steps may not change them
    constraints = os.path.join(tmp, "constraints.txt")
    for step in spec.get("pip") or []:
        with open(constraints, "w") as f:
            f.write("".join(f"{n}=={v}\n" for n, v in pins.items()))
        builder_owns(constraints)
        cmd = [pip, "install", "--only-binary=:all:", "-c", constraints]
        cmd += ["--index-url", step["index"]] if step.get("index") else []
        cmd += ["--no-deps"] if step.get("no_deps") else []
        run(cmd + list(step["packages"]), env=env, as_builder=True)
        for p in step["packages"]:
            if "==" in p:
                name, version = p.split("==", 1)
                pins[name.lower()] = version
    for link, target in (spec.get("links") or {}).items():       # inside the environment only, relative
        where = os.path.join(stack.path, link)
        if not os.path.realpath(where).startswith(stack.path + "/") or \
                not os.path.exists(os.path.join(stack.path, target)):
            raise sw.SoftwareError(f"{stack.module}: link {link} -> {target} must point inside the environment, at "
                                   f"something that's there")
        run(["mkdir", "-p", os.path.dirname(where)], env=env, as_builder=True)
        run(["ln", "-sfn", os.path.relpath(os.path.join(stack.path, target), os.path.dirname(where)), where], env=env,
            as_builder=True)
    frozen = subprocess.run([pip, "freeze"], check=True, capture_output=True, text=True, env=env).stdout
    have = {line.split("==")[0].lower(): line.split("==")[1] for line in frozen.splitlines() if "==" in line}
    for name, version in pins.items():
        if have.get(name) != version:
            raise sw.SoftwareError(f"{stack.module}: {name} is {have.get(name)}, not the pinned {version}")
    checked = subprocess.run([pip, "check"], capture_output=True, text=True, env=env).stdout
    explicit = subprocess.run([conda, "list", "-p", stack.path, "--explicit"], check=True, capture_output=True,
                              text=True, env=env).stdout
    hand_to_root(stack.path)
    with open(os.path.join(stack.path, "cluster-conda.txt"), "w") as f:
        f.write(explicit)
    with open(os.path.join(stack.path, "cluster-packages.txt"), "w") as f:
        f.write(frozen)
    write_marker(stack, packages=frozen.split(), pip_check=checked.strip().splitlines())


def md5(path):
    h = hashlib.md5()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def build_cuda(stack, tmp):
    """NVIDIA's CUDA toolkit from its runfile, toolkit only (never a driver), into its own folder. NVIDIA
    publishes MD5 sums only: that's checked, and the SHA-256 is recorded."""
    runfile = os.path.join(tmp, "cuda.run")
    say(f"downloading {stack.spec['runfile']}")
    urllib.request.urlretrieve(stack.spec["runfile"], runfile)
    digest = md5(runfile)
    if digest != stack.spec["md5"]:
        raise sw.SoftwareError(f"cuda {stack.version}: MD5 {digest} isn't NVIDIA's published one")
    if stack.spec.get("sha256") and sha256(runfile) != stack.spec["sha256"]:
        raise sw.SoftwareError(f"cuda {stack.version}: SHA-256 isn't the pinned one")
    parent = os.path.dirname(stack.path)
    os.makedirs(parent, mode=0o755, exist_ok=True)
    os.mkdir(stack.path, 0o755)
    builder_owns(stack.path, runfile)
    env = build_env_vars(tmp)
    env["HOME"] = tmp
    # NVIDIA's installer insists on writing to the parent folder too (it refused /cluster/software/cuda,
    # 2026-11-28): the build user has it only while the installer runs.
    builder_owns(parent)
    try:
        run(["sh", runfile, "--silent", "--toolkit", f"--installpath={stack.path}", f"--tmpdir={tmp}",
             "--no-man-page", "--no-drm", "--no-opengl-libs"], env=env, as_builder=True)
    finally:
        os.chown(parent, 0, 0)
        os.chmod(parent, 0o755)
    if not os.path.exists(os.path.join(stack.path, "bin", "nvcc")):
        raise sw.SoftwareError(f"cuda {stack.version}: no bin/nvcc after the install")
    hand_to_root(stack.path)
    write_marker(stack, md5=digest, sha256=sha256(runfile))


def build_container(stack, tmp):
    partial = stack.path + ".partial"
    os.makedirs(os.path.dirname(stack.path), exist_ok=True)
    run(["apptainer", "pull", "--disable-cache", partial, stack.spec["image"]], env=build_env_vars(tmp))
    os.rename(partial, stack.path)
    write_marker(stack, sha256=sha256(stack.path))


def remove_partial(stack):
    for path in (stack.path, stack.path + ".partial", stack.marker):
        if os.path.isdir(path):
            shutil.rmtree(path)
        elif os.path.exists(path):
            os.remove(path)


def write_text(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    current = open(path).read() if os.path.exists(path) else None
    if current != text:
        with open(path, "w") as f:
            f.write(text)
        return True
    return False


def publish(stacks, root=sw.ROOT):
    """Module files and the README for what's built, from versions.yml. Returns the files changed."""
    built = {s.path for s in stacks if is_built(s)}
    miniforge = next((s for s in stacks if s.kind == "miniforge"), None)
    changed = []
    for s in stacks:
        # publish: false (held back, e.g. it doesn't work on these GPUs yet): kept out of sight like a candidate.
        candidate = bool(s.spec.get("candidate")) or s.spec.get("publish") is False
        # A candidate's module goes in a folder customers don't see (only the refresh's tests `module use` it),
        # so nobody starts work on a version that may be removed tomorrow (the advisor's review 8).
        where, other = ("modulefiles-candidates", "modulefiles") if candidate else ("modulefiles", "modulefiles-candidates")
        if s.module and os.path.exists(f"{root}/{other}/{s.module}"):
            os.remove(f"{root}/{other}/{s.module}")
            changed.append(f"{s.module} moved")
        if s.module and s.path in built:
            if write_text(f"{root}/{where}/{s.module}", sw.module_text(s, miniforge)):
                changed.append(s.module + (" (candidate)" if candidate else ""))
            if s.default and write_text(f"{root}/modulefiles/{s.name}/.version", sw.version_file_text(s.version)):
                changed.append(f"{s.name} default")
    if write_text(f"{root}/README.md", sw.readme_text(stacks, built)):
        changed.append("README.md")
    return changed


def cmd_list(args, stacks):
    for s in stacks:
        state = "built" if is_built(s) else "not built"
        say(f"{s.kind:<10} {s.module or s.name:<40} {state:<10} {s.path}")
    return 0


def cmd_build(args, stacks):
    wanted = [s for s in stacks if not args.name or args.name in (s.name, s.module)]
    if args.name and not wanted:
        say(f"nothing called {args.name} in versions.yml")
        return 2
    miniforge = next((s for s in stacks if s.kind == "miniforge"), None)
    os.umask(0o022)
    tmp_root = os.path.join(sw.ROOT, ".build")
    os.makedirs(tmp_root, mode=0o700, exist_ok=True)
    built_now, failed = [], []
    for s in wanted:
        if is_built(s):
            say(f"{s.module or s.name}: already built")
            continue
        if s.kind in ("pytorch", "env") and not is_built(miniforge):
            say(f"{s.module}: build miniforge first (./cluster software build miniforge)")
            return 1
        say(f"{s.module or s.name}: building in {s.path}")
        remove_partial(s)               # anything an interrupted build left (it has no marker, so it isn't built)
        tmp = tempfile.mkdtemp(dir=tmp_root)
        if s.kind in ("env", "cuda"):
            os.chmod(tmp, 0o700)
            builder_owns(tmp)
        try:
            {"miniforge": lambda: build_miniforge(s, tmp), "pytorch": lambda: build_pytorch(s, miniforge, tmp),
             "env": lambda: build_env(s, miniforge, tmp), "cuda": lambda: build_cuda(s, tmp),
             "container": lambda: build_container(s, tmp)}[s.kind]()
        except (subprocess.CalledProcessError, sw.SoftwareError, OSError) as e:
            say(f"{s.module or s.name}: FAILED ({e}); removing what was half built")
            remove_partial(s)
            failed.append(s.module or s.name)
            continue                    # the others still get built, and what's built gets published
        except BaseException:           # Ctrl-C, a killed run: still leave nothing half built
            say(f"{s.module or s.name}: interrupted; removing what was half built")
            remove_partial(s)
            raise
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        built_now.append(s.module or s.name)
    for f in publish(stacks):
        say(f"published {f}")
    say(f"built: {', '.join(built_now)}" if built_now else "nothing new to build")
    if failed:
        say(f"FAILED: {', '.join(failed)}")
        return 1
    return 0


def cmd_remove(args, stacks):
    """Remove one built version that isn't the default (a candidate that failed its tests, or an old one no job
    needs any more). Never the default: customers' modules would break."""
    s = next((s for s in stacks if s.module == args.module), None)
    if s is None:
        say(f"{args.module} isn't in versions.yml or software-rolling.yml")
        return 2
    if s.default:
        say(f"{args.module} is the default: make another version the default first")
        return 2
    remove_partial(s)
    for path in (f"{sw.ROOT}/modulefiles/{s.module}", f"{sw.ROOT}/modulefiles-candidates/{s.module}"):
        if os.path.exists(path):
            os.remove(path)
    say(f"removed {s.module}")
    publish([x for x in stacks if x.module != s.module])
    return 0


def cmd_check(args, stacks):
    """Exit 1 unless every stack is built, with its module file, and nothing is writable by customers."""
    problems = []
    for s in stacks:
        if not is_built(s):
            problems.append(f"{s.module or s.name}: not built")
            continue
        hidden = bool(s.spec.get("candidate")) or s.spec.get("publish") is False
        folder = "modulefiles-candidates" if hidden else "modulefiles"
        if s.module and not os.path.exists(f"{sw.ROOT}/{folder}/{s.module}"):
            problems.append(f"{s.module}: no module file")
        if s.module and hidden and os.path.exists(f"{sw.ROOT}/modulefiles/{s.module}"):
            problems.append(f"{s.module}: offered to customers, but it's a candidate or held back")
        mode = os.stat(s.path).st_mode
        if mode & 0o022:
            problems.append(f"{s.path}: writable by group or others")
        version_file = f"{sw.ROOT}/modulefiles/{s.name}/.version"
        if s.default and s.module and os.path.exists(version_file) and \
                open(version_file).read() != sw.version_file_text(s.version):
            problems.append(f"{s.name}: the default module isn't {s.version}, as the config says")
    for p in problems:
        say(p)
    say("all shared software built and published" if not problems else f"{len(problems)} problem(s)")
    return 1 if problems else 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="cluster-software", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list").set_defaults(func=cmd_list)
    p = sub.add_parser("build")
    p.add_argument("name", nargs="?", help="one stack (e.g. pytorch or pytorch/2.14.1-cu130); default: all")
    p.set_defaults(func=cmd_build)
    sub.add_parser("check").set_defaults(func=cmd_check)
    p = sub.add_parser("remove")
    p.add_argument("module", help="name/version, never the default")
    p.set_defaults(func=cmd_remove)
    args = parser.parse_args(argv)
    try:
        stacks = load()
    except sw.SoftwareError as e:
        say(f"cluster-software: {e}")
        return 2
    return args.func(args, stacks)
