"""Tests for cluster-quota's plan (SOP-141): each customer's storage limit, as a group quota and a project quota
on its folders. Run by ./cluster apply and the quick sync; after changing anything it reads the limits back."""

import importlib.machinery
import importlib.util
import os
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
PATH = os.path.join(REPO, "ansible/roles/customer_storage/files/cluster-quota")
loader = importlib.machinery.SourceFileLoader("cluster_quota", PATH)
spec = importlib.util.spec_from_loader(loader.name, loader)
q = importlib.util.module_from_spec(spec)
loader.exec_module(q)

GIB = q.KIB_PER_GIB
SPEC = {"mount": "/raiddrive", "customers": [
    {"gid": 20001, "limit_gb": 1, "dirs": ["/raiddrive/cluster/projects/c0002", "/raiddrive/cluster/home/zz03"]}]}
PROJECTS = {"/raiddrive/cluster/projects/c0002": 20001, "/raiddrive/cluster/home/zz03": 20001}


def plan(spec=SPEC, groups=None, projects=None, folders=PROJECTS):
    return q.plan(spec, {20001: GIB} if groups is None else groups, {20001: GIB} if projects is None else projects,
                  isdir=lambda d: d in folders, project=lambda d: folders[d])


class Plan(unittest.TestCase):
    def test_settled(self):
        self.assertEqual(plan(), [])

    def test_a_new_limit_changes_both_quotas(self):
        spec = {"mount": "/raiddrive", "customers": [dict(SPEC["customers"][0], limit_gb=3)]}
        self.assertEqual(plan(spec), [("group 20001: limit 1 GiB -> 3 GiB", "limit -g bhard=3g 20001"),
                                      ("project 20001: limit 1 GiB -> 3 GiB", "limit -p bhard=3g 20001")])

    def test_a_folder_with_the_wrong_project_is_fixed(self):
        folders = dict(PROJECTS, **{"/raiddrive/cluster/home/zz03": 0})
        self.assertEqual(plan(folders=folders), [("/raiddrive/cluster/home/zz03: project 0 -> 20001",
                                                  "project -s -p /raiddrive/cluster/home/zz03 20001")])

    def test_a_missing_folder_is_reported_with_nothing_to_run(self):
        folders = {"/raiddrive/cluster/projects/c0002": 20001}
        self.assertEqual(plan(folders=folders), [("/raiddrive/cluster/home/zz03: missing", None)])


if __name__ == "__main__":
    unittest.main()
