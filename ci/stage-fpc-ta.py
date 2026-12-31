"""Stage only the approved fingerprint TA for each BSP leg."""
import argparse
import os
from pathlib import Path

from fpc_image import TA, selection, validate, fetch


def clean(sdk):
    tree = sdk / 'lapis-fpc-tee'
    if tree.is_symlink():
        raise ValueError('Refusing a symlinked TA input directory')
    if tree.exists():
        (tree / TA).unlink(missing_ok=True)
        tree.rmdir()  # Fail on any extra input. Never recursively delete runner files.


def stage(sdk, selected, source):
    clean(sdk)
    if selected is None:
        if source:
            raise ValueError('Unexpected TA for a disabled image')
        return
    if not source or Path(source).is_symlink():
        raise ValueError('Missing or symlinked verified TA')
    data = Path(source).read_bytes()
    validate(data, selected)
    tree = sdk / 'lapis-fpc-tee'
    tree.mkdir()
    with (tree / TA).open('xb') as f:
        f.write(data)


def export(**values):
    with open(os.environ['GITHUB_ENV'], 'a') as f:
        for name, value in values.items():
            print(f'{name}={value}', file=f)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("select", "fetch", "stage", "clean"))
    parser.add_argument("path", type=Path)
    args = parser.parse_args()
    sdk = args.path
    if args.action == "clean":
        clean(sdk)
        return
    pin = selection(sdk)
    enabled = "y" if pin else "n"
    digest = pin["signed_sha256"] if pin else ""
    if args.action == "select":
        export(RK_LAPIS_FPC_TEE=enabled, RK_LAPIS_FPC_TA_SHA256=digest, FPC_TA_FILE="")
        return
    if (os.environ.get("RK_LAPIS_FPC_TEE") != enabled or
            os.environ.get("RK_LAPIS_FPC_TA_SHA256", "") != digest):
        raise ValueError("TA selection changed before staging")
    if args.action == "fetch":
        if not pin:
            raise ValueError("TA disabled")
        export(FPC_TA_FILE=fetch(pin))
    else:
        stage(sdk, pin, os.environ.get("FPC_TA_FILE", ""))


if __name__ == "__main__":
    main()
