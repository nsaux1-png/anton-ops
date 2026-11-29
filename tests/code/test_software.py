"""Tests for clusterlib.software and the parts of cluster-software that don't need the network or root."""

import copy
import os
import sys
import tempfile
import unittest

import yaml

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
sys.path.insert(0, REPO)

from clusterlib import software as sw            # noqa: E402
from clusterlib import software_cli as cli        # noqa: E402

with open(os.path.join(REPO, "config", "versions.yml")) as f:
    VERSIONS = yaml.safe_load(f)


def config(**changes):
    v = copy.deepcopy(VERSIONS)
    v["software"].update(changes)
    return v


class Stacks(unittest.TestCase):
    def test_the_repos_config(self):
        stacks = sw.stacks(VERSIONS)
        self.assertEqual(stacks[0].kind, "miniforge", "miniforge comes first: the others are built with it")
        kinds = [s.kind for s in stacks]
        self.assertIn("pytorch", kinds)
        self.assertIn("container", kinds)
        for s in stacks:
            self.assertTrue(s.path.startswith(sw.ROOT + "/"))
        self.assertEqual(sum(1 for s in stacks if s.kind == "pytorch" and s.default), 1)

    def test_round_2_envs_and_cuda(self):
        stacks = {s.module: s for s in sw.stacks(VERSIONS) if s.module}
        defaults = {s.name for s in stacks.values() if s.default}
        for name in ("ml", "jax", "chem", "gromacs", "llama.cpp", "cuda"):
            self.assertIn(name, defaults, f"{name} has a default version")
        self.assertEqual(sum(1 for s in stacks.values() if s.name == "chem" and s.default), 1)
        # one CUDA major per environment, and never newer than the driver runs (R580: 13.0)
        for s in stacks.values():
            if s.kind == "env" and s.spec.get("cuda"):
                major, minor = (int(x) for x in str(s.spec["cuda"]).split("."))
                self.assertLessEqual((major, minor), (13, 0), s.module)
                self.assertGreaterEqual((major, minor), (12, 8), f"{s.module}: Blackwell needs CUDA 12.8 or newer")
        self.assertTrue(stacks["cuda/13.0"].spec["runfile"].startswith("https://developer.download.nvidia.com/"))
        self.assertRegex(stacks["cuda/13.0"].spec["md5"], r"^[0-9a-f]{32}$")

    def test_env_modules(self):
        stacks = {s.module: s for s in sw.stacks(VERSIONS) if s.module}
        chem = next(s for s in stacks.values() if s.name == "chem" and s.default)
        text = sw.module_text(chem, None)
        self.assertIn(f"prepend-path PATH /cluster/software/chem/{chem.version}/bin", text)
        self.assertIn("conflict chem", text)
        self.assertIn(f"setenv CONDA_PREFIX /cluster/software/chem/{chem.version}", text)
        self.assertIn("--system-site-packages", text)
        cuda = sw.module_text(stacks["cuda/13.0"], None)
        for line in ("setenv CUDA_HOME /cluster/software/cuda/13.0", "prepend-path PATH /cluster/software/cuda/13.0/bin",
                     "prepend-path LD_LIBRARY_PATH /cluster/software/cuda/13.0/lib64"):
            self.assertIn(line, cuda)

    def test_env_checks(self):
        bad = config(envs=[{"name": "ml", "version": "1", "python": "3.12"}])
        with self.assertRaisesRegex(sw.SoftwareError, "missing description"):
            sw.stacks(bad)
        bad = config(envs=[{"name": "pytorch", "version": "1", "python": "3.12", "description": "x"}])
        with self.assertRaisesRegex(sw.SoftwareError, "name is taken"):
            sw.stacks(bad)
        bad = config(envs=[{"name": "ml", "version": "1", "python": "3.12", "description": "x", "pip": [{"index": "u"}]}])
        with self.assertRaisesRegex(sw.SoftwareError, "pip step without packages"):
            sw.stacks(bad)
        two = config(envs=[{"name": "ml", "version": v, "python": "3.12", "description": "x", "default": True}
                           for v in ("1", "2")])
        with self.assertRaisesRegex(sw.SoftwareError, "only one ml version"):
            sw.stacks(two)
        with self.assertRaisesRegex(sw.SoftwareError, "missing md5"):
            sw.stacks(config(cuda=[{"version": "13.0", "runfile": "https://x"}]))

    def test_the_readme_describes_each_env(self):
        stacks = sw.stacks(VERSIONS)
        text = sw.readme_text(stacks, {s.path for s in stacks})
        chem = next(s for s in stacks if s.name == "chem" and s.default)
        self.assertIn(f"`module load chem/{chem.version}` (the default): Chemistry and materials", text)
        self.assertNotIn("gromacs", text, "a held-back module isn't offered to customers")
        self.assertIn("`module load cuda/13.0` (the default): NVIDIA's CUDA toolkit", text)

    def test_a_rolling_build_copies_its_env_and_can_take_the_default(self):
        rolling = {"rolling": [{"name": "ml", "version": "2026.12", "from": "2026.11", "status": "candidate"}]}
        stacks = {s.module: s for s in sw.stacks(sw.with_rolling(VERSIONS, rolling)) if s.module}
        self.assertIn("ml/2026.12", stacks)
        self.assertEqual(stacks["ml/2026.12"].spec["pip"], stacks["ml/2026.11"].spec["pip"])
        self.assertTrue(stacks["ml/2026.11"].default, "a candidate isn't the default")
        self.assertFalse(stacks["ml/2026.12"].default)
        rolling["rolling"][0]["status"] = "default"
        stacks = {s.module: s for s in sw.stacks(sw.with_rolling(VERSIONS, rolling)) if s.module}
        self.assertTrue(stacks["ml/2026.12"].default)
        self.assertFalse(stacks["ml/2026.11"].default, "only one default")
        self.assertEqual(stacks["ml/2026.12"].path, "/cluster/software/ml/2026.12")

    def test_failed_rolling_builds_and_bad_entries(self):
        failed = {"rolling": [{"name": "ml", "version": "2026.12", "from": "2026.11", "status": "failed"}]}
        self.assertNotIn("ml/2026.12", [s.module for s in sw.stacks(sw.with_rolling(VERSIONS, failed))])
        for bad in ({"name": "jax", "version": "x", "from": "0.12.1", "status": "candidate"},   # jax isn't rolling
                    {"name": "ml", "version": "x", "from": "1999.01", "status": "candidate"},
                    {"name": "ml", "version": "x", "from": "2026.11", "status": "maybe"}):
            with self.subTest(entry=bad):
                with self.assertRaises(sw.SoftwareError):
                    sw.with_rolling(VERSIONS, {"rolling": [bad]})

    def test_the_repos_rolling_file_is_valid(self):
        with open(os.path.join(REPO, "config", "software-rolling.yml")) as f:
            sw.stacks(sw.with_rolling(VERSIONS, yaml.safe_load(f)))

    def test_versions_compare_as_numbers(self):
        self.assertGreater(sw.version_key("0.12.10"), sw.version_key("0.12.9"))
        self.assertGreater(sw.version_key("2026.12"), sw.version_key("2026.9"))
        self.assertGreater(sw.version_key("10000"), sw.version_key("9923"))

    def test_only_unpinned_envs_roll_and_pinned_ones_are_watched(self):
        envs = {e["name"]: e for e in VERSIONS["software"]["envs"]}
        self.assertEqual(sorted(n for n, e in envs.items() if e.get("rolling")), ["chem", "ml"])
        for name in ("jax", "gromacs", "llama.cpp"):
            self.assertIn("watch", envs[name], name)

    def test_pytorch_needs_miniforge(self):
        v = copy.deepcopy(VERSIONS)
        del v["software"]["miniforge"]
        with self.assertRaises(sw.SoftwareError):
            sw.stacks(v)

    def test_one_default_only(self):
        two = [dict(VERSIONS["software"]["pytorch"][0]), dict(VERSIONS["software"]["pytorch"][0], version="9.9-x")]
        with self.assertRaises(sw.SoftwareError):
            sw.stacks(config(pytorch=two))

    def test_containers_are_pinned_by_digest(self):
        with self.assertRaises(sw.SoftwareError):
            sw.stacks(config(containers=[{"name": "x", "image": "docker://pytorch/pytorch:latest"}]))

    def test_missing_fields_are_refused(self):
        with self.assertRaises(sw.SoftwareError):
            sw.stacks(config(pytorch=[{"version": "2.0-x"}]))

    def test_two_entries_cant_share_a_folder(self):
        p = VERSIONS["software"]["pytorch"][0]
        with self.assertRaises(sw.SoftwareError):
            sw.stacks(config(pytorch=[p, dict(p, default=False)]))

    def test_module_names_and_markers(self):
        stacks = {s.kind: s for s in sw.stacks(VERSIONS)}
        self.assertEqual(stacks["pytorch"].module, f"pytorch/{stacks['pytorch'].version}")
        self.assertIsNone(stacks["container"].module)
        self.assertEqual(stacks["pytorch"].marker, stacks["pytorch"].path + "/.cluster-built")
        self.assertEqual(stacks["container"].marker, stacks["container"].path + ".cluster-built")


class ModuleFiles(unittest.TestCase):
    def test_pytorch_puts_its_python_first_and_conflicts_with_other_versions(self):
        stacks = {s.kind: s for s in sw.stacks(VERSIONS)}
        text = sw.module_text(stacks["pytorch"], stacks["miniforge"])
        self.assertTrue(text.startswith("#%Module1.0"))
        self.assertIn(f"prepend-path PATH {stacks['pytorch'].path}/bin", text)
        self.assertIn("conflict pytorch", text)
        self.assertIn("--system-site-packages", text)

    def test_miniforge_sets_up_conda_activate(self):
        mf = sw.stacks(VERSIONS)[0]
        self.assertIn(f"source-sh bash {mf.path}/etc/profile.d/conda.sh", sw.module_text(mf, mf))

    def test_default_version_file(self):
        self.assertEqual(sw.version_file_text("2.14.1-cu130"), '#%Module1.0\nset ModulesVersion "2.14.1-cu130"\n')

    def test_readme_lists_only_what_is_built(self):
        stacks = sw.stacks(VERSIONS)
        torch = next(s for s in stacks if s.kind == "pytorch")
        self.assertNotIn(torch.module, sw.readme_text(stacks, set()))
        text = sw.readme_text(stacks, {torch.path})
        self.assertIn(f"`module load {torch.module}` (the default)", text)
        self.assertIn("--system-site-packages", text)


class Publish(unittest.TestCase):
    def test_writes_module_files_for_built_stacks_once(self):
        with tempfile.TemporaryDirectory() as root:
            stacks = sw.stacks(VERSIONS, root=root)
            for s in stacks:
                if s.kind in ("miniforge", "pytorch"):
                    os.makedirs(s.path)
                    open(s.marker, "w").close()
            changed = cli.publish(stacks, root=root)
            torch = next(s for s in stacks if s.kind == "pytorch")
            self.assertIn(torch.module, changed)
            self.assertTrue(os.path.exists(f"{root}/modulefiles/{torch.module}"))
            with open(f"{root}/modulefiles/pytorch/.version") as f:
                self.assertIn(torch.version, f.read())
            self.assertEqual(cli.publish(stacks, root=root), [], "a second publish changes nothing")

    def test_remove_partial_leaves_nothing(self):
        with tempfile.TemporaryDirectory() as root:
            s = next(x for x in sw.stacks(VERSIONS, root=root) if x.kind == "container")
            os.makedirs(os.path.dirname(s.path))
            for p in (s.path + ".partial", s.marker):
                open(p, "w").close()
            cli.remove_partial(s)
            self.assertEqual(os.listdir(os.path.dirname(s.path)), [])


if __name__ == "__main__":
    unittest.main()
