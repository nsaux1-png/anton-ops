"""Admin logins (SOP-108): config/admins.yml lists each admin account's SSH public keys.

Every machine gets exactly these keys, in root-owned files, and nothing else logs in as an admin.
This module loads and checks the file. It refuses an admin with no keys (that would lock the
account out) and any key that's also a customer's: an agent logging in as a customer must not be
able to log in as an admin.
"""

import os
import re

import yaml

from clusterlib import config as cfg

REPO = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
ADMINS_FILE = os.path.join(REPO, "config", "admins.yml")

ACCOUNT_RE = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")
ADMIN_FIELDS = {"name", "keys"}
NOT_ADMINS = {"root"}      # root never logs in over SSH (PermitRootLogin no)


class AdminsError(Exception):
    """admins.yml is wrong."""


def load(path=ADMINS_FILE):
    with open(path) as f:
        return parse(f.read())


def parse(text):
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as e:
        raise AdminsError(f"admins.yml isn't valid YAML: {e}") from None
    if not isinstance(data, dict):
        raise AdminsError("admins.yml must have 'admins:' at the top")
    return data


is_public_key = cfg.is_public_key
key_blob = cfg.key_blob


def customer_keys(customers):
    """{key blob: username} for every customer user's key in a parsed customers.yml."""
    found = {}
    for c in (customers.get("customers") or {}).values():
        for username, u in ((c or {}).get("users") or {}).items():
            keys = u.get("ssh_keys") if isinstance(u, dict) else None
            for key in keys if isinstance(keys, list) else []:
                if isinstance(key, str):
                    found[key_blob(key)] = username
    return found


def problems(admins, customers, head_admin=None):
    """Everything wrong with a parsed admins.yml, given the parsed customers.yml and the account ./cluster and
    Ansible run as (config/nodes.yml head_admin), which must be listed. Empty means fine."""
    found = []
    extra = set(admins) - {"admins"}
    if extra:
        found.append(f"unknown top-level keys: {', '.join(sorted(extra))}")
    accounts = admins.get("admins")
    if not isinstance(accounts, dict) or not accounts:
        found.append("admins: must list at least one admin account")
        return found

    if head_admin and head_admin not in accounts:
        found.append(f"admins: {head_admin} must stay listed (config/nodes.yml head_admin): ./cluster, Ansible and "
                     f"the tests log in to the other machines as it")
    customer_users = {u for c in (customers.get("customers") or {}).values() for u in ((c or {}).get("users") or {})}
    customer_codes = set(customers.get("customers") or {})
    taken = customer_keys(customers)
    seen = {}
    for account, a in accounts.items():
        where = f"admin {account}"
        if not isinstance(account, str) or not ACCOUNT_RE.match(account):
            found.append(f"{where}: account must be a Linux username (lowercase letters, digits, _ and -)")
            continue
        if account in NOT_ADMINS:
            found.append(f"{where}: root never logs in over SSH; use an admin account and sudo")
        if account in customer_users or account in customer_codes:
            found.append(f"{where}: that name is a customer's")
        if (cfg.REAL_USERNAME_RE.match(account) or cfg.TEST_USERNAME_RE.match(account)
                or cfg.CUSTOMER_RE.match(account)):
            found.append(f"{where}: that name looks like a customer username or code")
        if not isinstance(a, dict):
            found.append(f"{where}: must be a set of fields")
            continue
        for field in sorted(set(a) - ADMIN_FIELDS):
            found.append(f"{where}: unknown field '{field}'")
        if not isinstance(a.get("name"), str) or not a["name"].strip():
            found.append(f"{where}: needs a name (who uses it)")
        keys = a.get("keys")
        if not isinstance(keys, list) or not keys:
            found.append(f"{where}: needs at least one key, or nobody could log in to it")
            continue
        for key in keys:
            if not is_public_key(key):
                found.append(f"{where}: {str(key)[:40]!r} doesn't look like an SSH public key")
                continue
            blob = key_blob(key)
            if len(key.split()) < 3:
                found.append(f"{where}: key {blob[:30]}... needs a comment saying which device it's on")
            if blob in seen:
                found.append(f"{where}: key {blob[:30]}... is listed twice (also under {seen[blob]})")
            seen[blob] = account
            if blob in taken:
                found.append(f"{where}: key {blob[:30]}... is also customer {taken[blob]}'s key; "
                             f"admins need keys of their own")
    return found


def head_admin(nodes_file=os.path.join(REPO, "config", "nodes.yml")):
    with open(nodes_file) as f:
        return (((yaml.safe_load(f) or {}).get("all") or {}).get("vars") or {}).get("head_admin")


def check(admins, customers, head_admin=None):
    found = problems(admins, customers, head_admin)
    if found:
        raise AdminsError("admins.yml has problems:\n  - " + "\n  - ".join(found))
    return admins
