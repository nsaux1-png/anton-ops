"""Admin logins (SOP-108): config/admins.yml lists each admin account's SSH public keys.

Every machine gets exactly these keys, in root-owned files, and nothing else logs in as an admin.
This module loads and checks the file. It refuses an admin with no keys (that would lock the
account out) and any key that's also a customer's: an agent logging in as a customer must not be
able to log in as an admin.
"""

import base64
import binascii
import os
import re
import struct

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


def is_public_key(key):
    """Whether text is an SSH public key: the right shape, and data that decodes and names the same type."""
    if not (isinstance(key, str) and cfg.KEY_RE.match(key.strip())):
        return False
    kind, data = key.split()[:2]
    try:
        raw = base64.b64decode(data, validate=True)
        (length,) = struct.unpack(">I", raw[:4])
    except (binascii.Error, struct.error):
        return False
    return raw[4:4 + length] == kind.encode()


def key_blob(key):
    """The part of a public key that identifies it: its type and data, without the comment."""
    return " ".join(key.split()[:2])


def customer_keys(customers):
    """{key blob: username} for every customer user's key in a parsed customers.yml."""
    found = {}
    for c in (customers.get("customers") or {}).values():
        for username, u in ((c or {}).get("users") or {}).items():
            if isinstance(u, dict) and isinstance(u.get("ssh_key"), str):
                found[key_blob(u["ssh_key"])] = username
    return found


def problems(admins, customers):
    """Everything wrong with a parsed admins.yml, given the parsed customers.yml. Empty means fine."""
    found = []
    extra = set(admins) - {"admins"}
    if extra:
        found.append(f"unknown top-level keys: {', '.join(sorted(extra))}")
    accounts = admins.get("admins")
    if not isinstance(accounts, dict) or not accounts:
        found.append("admins: must list at least one admin account")
        return found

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


def check(admins, customers):
    found = problems(admins, customers)
    if found:
        raise AdminsError("admins.yml has problems:\n  - " + "\n  - ".join(found))
    return admins
