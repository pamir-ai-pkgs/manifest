"""Public image inputs. Only the approved, distributable TA enters this build."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import xml.etree.ElementTree as ET

CI = Path(__file__).resolve().parent
PIN = "fpc-ta-artifact.json"
TA = "9ac556a4-4bde-4ffc-a36a-c9a44dfb3da2.ta"


def unique(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("Duplicate image pin field")
    return result


def selection(sdk):
    root = sdk / ".repo/manifests"
    trusted = CI / PIN
    chosen = root / "ci" / PIN
    if trusted.is_symlink() or chosen.is_symlink():
        raise ValueError("Symlinked image pin")
    raw = trusted.read_bytes()
    pin = json.loads(raw, object_pairs_hook=unique)
    if not isinstance(pin, dict) or type(pin.get("schema")) is not int or pin["schema"] != 1:
        raise ValueError("Unsupported image pin")
    disabled = pin.get("enabled") is False and set(pin) == {"schema", "enabled"}
    if not chosen.exists() and disabled:
        return None  # Historical release
    if chosen.read_bytes() != raw:
        raise ValueError("Selected release and workflow disagree on TA inputs")
    if disabled:
        return None
    lengths = {"infra_commit": 40, "mkosi_commit": 40, "signed_sha256": 64}
    if pin.get("enabled") is not True or set(pin) != set(lengths) | {"schema", "enabled"}:
        raise ValueError("Invalid image pin fields")
    for k, n in lengths.items():
        if not isinstance(pin[k], str) or not re.fullmatch("[0-9a-f]{%d}" % n, pin[k]):
            raise ValueError("Invalid pinned revision or digest")
    projects = ET.parse(root / "rk3576-debian-ab.xml").findall("./project[@path='mkosi']")
    if [(p.get("name"), p.get("revision")) for p in projects] != [("linux-rockchip-mkosi", pin["mkosi_commit"])]:
        raise ValueError("Unexpected mkosi revision")
    return pin


def validate(data, pin):
    if not data or hashlib.sha256(data).hexdigest() != pin["signed_sha256"]:
        raise ValueError("Unapproved fingerprint TA")


def fetch(pin):
    # No directory download, signing metadata, CI artifact lookup or signer.
    endpoint = ("repos/pamir-ai-pkgs/lapis-ota-infra/contents/ci/ta-artifacts/"
                + pin["signed_sha256"] + ".ta?ref=" + pin["infra_commit"])
    data = subprocess.check_output(["gh", "api", "--hostname", "github.com", endpoint,
                                    "-H", "Accept: application/vnd.github.raw+json"],
                                   env={"PATH": os.environ["PATH"], "GH_TOKEN": os.environ["GH_TOKEN"],
                                        "GH_CONFIG_DIR": os.environ["RUNNER_TEMP"], "GH_PROMPT_DISABLED": "1"},
                                   stderr=subprocess.DEVNULL)
    validate(data, pin)
    output = Path(tempfile.mkdtemp(prefix="fpc-image-", dir=os.environ["RUNNER_TEMP"])) / TA
    with output.open("xb") as stream:
        stream.write(data)
    return output
