"""The two messages a new user gets (SOP-210), filled in from the real configuration so they can't drift:

  access_request_text(site)          before the account exists: how to make an SSH key, and what to send
  welcome_text(site, user, config)   once ./cluster user add has made it: username, how to log in, folders

`site` comes from config/nodes.yml (all.vars): the login address and port, the support contact. No network or
root in here, so it has code tests (tests/code/test_welcome.py).
"""

import os

import yaml

REPO = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
NODES_FILE = os.path.join(REPO, "config", "nodes.yml")
GUIDE = "/cluster/docs/guide.md"


class WelcomeError(Exception):
    pass


def site(path=NODES_FILE):
    """The login address (a DNS name once there is one, else the public address), port and support contact."""
    with open(path) as f:
        v = ((yaml.safe_load(f) or {}).get("all") or {}).get("vars") or {}
    host = v.get("login_name") or v.get("public_ssh_address")
    if not host or not v.get("public_ssh_port") or not v.get("support_email"):
        raise WelcomeError("config/nodes.yml needs public_ssh_address (or login_name), public_ssh_port and "
                           "support_email under all.vars")
    return {"host": host, "port": int(v["public_ssh_port"]), "support": v["support_email"]}


def ssh_command(s, username):
    port = "" if s["port"] == 22 else f"-p {s['port']} "
    return f"ssh {port}{username}@{s['host']}"


def access_request_text(s):
    return f"""To set up your account on the GPU cluster we need your SSH public key: a one-line file your
computer makes. It's safe to email. You log in with it instead of a password.

Mac or Linux: open Terminal and run
    ssh-keygen -t ed25519
Press Enter to keep the file it suggests, then choose a passphrase (it protects the key if your computer
is lost). Then run
    cat ~/.ssh/id_ed25519.pub
and send us the line it prints. It starts with "ssh-ed25519".

Windows 10 or 11: open PowerShell and run the same
    ssh-keygen -t ed25519
then
    type $env:USERPROFILE\\.ssh\\id_ed25519.pub
and send us the line it prints.

- If it asks "Overwrite (y/n)?", you already have a key: answer n, and send the line from the .pub file.
- Never send the file WITHOUT .pub (id_ed25519). That one is your private key; it stays on your computer.
- Logging in from more than one computer (or a phone)? Make a key on each one and send us each .pub line.
  Don't copy a private key between devices.

Questions: {s["support"]}
"""


def welcome_text(s, username, config):
    """The welcome message for a user in a parsed customers.yml."""
    code, user = _find(config, username)
    customer = config["customers"][code]
    storage = customer.get("storage_gb", config["defaults"]["storage_gb"])
    keys = len(user.get("ssh_keys") or []) or 1
    manager = user.get("role") == "manager"
    return f"""Your account on the GPU cluster is ready.

    Username:   {username}
    Company:    {customer["name"]} ({code})

Log in (with the SSH key you sent us{"; any of your " + str(keys) + " keys works" if keys > 1 else ""}):
    {ssh_command(s, username)}

To type just "ssh cluster" instead, add this to ~/.ssh/config on your computer
(on Windows: C:\\Users\\<you>\\.ssh\\config):
    Host cluster
        HostName {s["host"]}
        Port {s["port"]}
        User {username}
        IdentityFile ~/.ssh/id_ed25519
        IdentitiesOnly yes

Your files:
    /cluster/home/{username}        your own; only you can see it
    /cluster/projects/{code}       shared with everyone at {customer["name"]}
Your company's storage limit is {storage} GiB, shared by all its users. Nothing is backed up: keep your own
copies of anything you can't lose.

First steps, once you're in:
    cat {GUIDE}          the guide: jobs, GPUs, software, costs
    credits                         your company's prepaid credit{" (and, as a manager, the month's statement)" if manager else ""}
    module avail                    shared software (free, and it doesn't use your storage)
    sbatch --gpus=1 --wrap "nvidia-smi"   a first GPU job

Lost a device or got a new one? Tell us, and send the new .pub line.
Questions: {s["support"]}
"""


def _find(config, username):
    for code, c in (config.get("customers") or {}).items():
        if username in (c.get("users") or {}):
            return code, c["users"][username]
    raise WelcomeError(f"user {username} isn't in customers.yml")
