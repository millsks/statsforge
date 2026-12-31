"""Prepares Git in a session. People use the usual addresses, and Git goes through the Statsforge gateway.

The gateway knows who is asking from the session's own token, and adds the token of the account that they connected.
That one never comes here.
"""

import json
import os
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

import requests

EVERY = 30  # seconds between looks for a connected account

# Answers only when Git asks for a password, and never saves one. The token is read from the session each time.
HELPER = '!f() { test \\"$1\\" = get && echo username=session && echo \\"password=$JUPYTERHUB_API_TOKEN\\"; }; f'


def start(server):
    if not (given := os.environ.get("STATSFORGE_GIT")):
        return
    options = json.loads(given)
    write(options, {})
    threading.Thread(target=_learn_name, args=(options, server.log), daemon=True).start()


def _learn_name(options: dict, log):
    """Once an account is connected, commits get its name and address, unless someone has chosen their own."""
    from .jobs import ask_hub

    while True:
        try:
            answer = ask_hub("GET", "git")
            answer.raise_for_status()
            accounts = answer.json()["accounts"]
            if person := next((accounts[name] for name in options["servers"] if name in accounts), None):
                write(options, person)
                return
        except requests.RequestException:
            pass  # the hub is restarting
        except Exception as error:
            log.warning("Git doesn't know your name yet: %s", error)
        time.sleep(EVERY)


def config(options: dict, person: dict, authority: str = "") -> str:
    """Git's settings for everyone on this computer. What people set for themselves goes before these."""
    gateway, lines = (
        options["gateway"],
        ["# Statsforge writes this file. Use `git config --global` for your own settings."],
    )
    for name, url in options["servers"].items():
        host = urlsplit(url).netloc
        lines.append(f'[url "{gateway}/git/{name}/"]')
        lines += [f'\tinsteadOf = "{one}"' for one in (f"{url}/", f"git@{host}:", f"ssh://git@{host}/")]
    lines += [f'[credential "{gateway}"]', "\thelper =", f'\thelper = "{HELPER}"']
    # The gateway is close by, so a company's proxy has nothing to do with it.
    lines += [f'[http "{gateway}"]', '\tproxy = ""', "\tproactiveAuth = basic"]
    if authority:
        lines.append(f'\tsslCAInfo = "{authority}"')
    if person.get("name") and person.get("email"):
        lines += ["[user]", *(f'\t{key} = "{_plain(person[key])}"' for key in ("name", "email"))]
    lines += ["[init]", "\tdefaultBranch = main"]
    return "\n".join(lines) + "\n"


def _plain(text: str) -> str:
    text = "".join(character for character in text if character.isprintable())
    return text.replace("\\", "\\\\").replace('"', '\\"')


def write(options: dict, person: dict):
    file = Path(os.environ["GIT_CONFIG_SYSTEM"])
    file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    new = file.with_name(f"{file.name}.new")
    new.write_text(config(options, person, os.environ.get("STATSFORGE_CA", "")), encoding="utf-8")
    new.replace(file)
