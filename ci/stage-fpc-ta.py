#!/usr/bin/env python3
"""Verify a reviewed signing artifact once and stage only its TA for each BSP leg."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import xml.etree.ElementTree as ET

from fpc_ta_signing import (COMMIT, ID, MAX_ARCHIVE, REPO, SHA, UUID, github, load_pin,
                            sha, unique, unpack, validate_pin)

CI = Path(__file__).resolve().parent
TA = UUID + '.ta'
PIN = 'fpc-ta-artifact.json'
SIGNING = 'fpc-ta-signing.json'
FIELDS = dict(archive_sha256=SHA, receipt_sha256=SHA, signed_sha256=SHA,
              signing_pin_sha256=SHA, run_id=ID, artifact_id=ID, mkosi_commit=COMMIT)


def signing_input(signing, pin):
    if signing.is_symlink() or sha(signing.read_bytes()) != pin['signing_pin_sha256']:
        raise ValueError('TA signing input pin changed')
    return load_pin(signing)


def selection(sdk):
    root = sdk / '.repo/manifests'
    chosen = root / 'ci' / PIN
    # Pre-feature tags have no artifact pin. A release with a pin must
    # agree with the reviewed workflow checkout before using its verifier.
    if not chosen.exists() and not chosen.is_symlink():
        if json.loads((CI / PIN).read_bytes(), object_pairs_hook=unique).get('enabled') is False:
            return None
        raise ValueError('Selected manifest is missing the enabled fingerprint TA pin')
    if chosen.is_symlink() or chosen.read_bytes() != (CI / PIN).read_bytes():
        raise ValueError('Selected manifest and workflow have different TA pins')
    pin = json.loads(chosen.read_bytes(), object_pairs_hook=unique)
    if type(pin.get('schema')) is not int or pin['schema'] != 1 or type(pin.get('enabled')) is not bool:
        raise ValueError('Invalid fingerprint TA pin')
    if not pin['enabled']:
        if set(pin) != {'schema', 'enabled'}:
            raise ValueError('Disabled TA pin contains artifact fields')
        return None
    validate_pin(pin, FIELDS)
    image = ET.parse(root / 'rk3576-debian-ab.xml')
    projects = image.findall("./project[@path='mkosi']")
    if [(p.get('name'), p.get('revision')) for p in projects] != [('linux-rockchip-mkosi', pin['mkosi_commit'])]:
        raise ValueError('Unexpected mkosi revision for fingerprint TA')
    return pin, signing_input(archive_path(root / 'ci', pin).with_suffix('.json'), pin)


def download(pin):
    run = json.loads(github('actions/runs/' + pin['run_id']))
    if (str(run['id']) != pin['run_id'] or run['repository']['full_name'] != REPO
            or run['head_repository']['full_name'] != REPO or run['head_branch'] != 'main'
            or run['path'] != '.github/workflows/rk3576-ta-signing.yml'
            or run['event'] != 'workflow_dispatch' or run['status'] != 'completed'
            or run['conclusion'] != 'success'):
        raise ValueError('Expected a successful manual fingerprint signing run on manifest main')
    if not re.fullmatch(COMMIT, run['head_sha']):
        raise ValueError('Invalid signing workflow revision')
    signed_pin = github(f"contents/ci/{SIGNING}?ref={run['head_sha']}", '-H',
                        'Accept: application/vnd.github.raw+json')
    if sha(signed_pin) != pin['signing_pin_sha256']:
        raise ValueError('Signing workflow used different inputs')
    endpoint = 'actions/artifacts/' + pin['artifact_id']
    artifact = json.loads(github(endpoint))
    producer = artifact['workflow_run']
    if (str(artifact['id']) != pin['artifact_id'] or producer['id'] != run['id']
            or producer['head_sha'] != run['head_sha'] or artifact['name'] != 'lapis-fpc-ta'
            or artifact['expired'] is not False or not 0 < artifact['size_in_bytes'] <= MAX_ARCHIVE
            or artifact['digest'] != 'sha256:' + pin['archive_sha256']):
        raise ValueError('Expired or mismatched fingerprint TA artifact')
    return github(endpoint + '/zip')


def verify(archive, pin, signing, verifier):
    if len(archive) > MAX_ARCHIVE or sha(archive) != pin['archive_sha256']:
        raise ValueError('Fingerprint TA archive digest mismatch')
    hashes = {TA: pin['signed_sha256'], 'receipt.json': pin['receipt_sha256'],
              'public.der': signing['public_key_sha256']}
    files = unpack(archive, hashes)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for name, data in files.items():
            if sha(data) != hashes[name]:
                raise ValueError('Fingerprint TA artifact member digest mismatch')
            (root / name).write_bytes(data)
        receipt = json.loads((root / 'receipt.json').read_bytes(), object_pairs_hook=unique)
        expected = {k: signing[k] for k in ('source_commit', 'input_sha256', 'sdk_sha256',
                                            'toolchain_sha256', 'key_arn', 'public_key_sha256')}
        expected.update(schema=1, uuid=UUID, algorithm='RSASSA_PSS_SHA_256',
                        run_id=pin['run_id'], signed_sha256=pin['signed_sha256'])
        if receipt != expected or type(receipt['schema']) is not int:
            raise ValueError('TA receipt does not match the reviewed build and signer')
        # Only the public, offline verifier runs on these inputs.
        subprocess.run([verifier, 'verify', '--dir', root,
                        '--public-key-sha256', signing['public_key_sha256'],
                        '--key-arn', signing['key_arn']], env={}, check=True)
        return files[TA]


def archive_path(ci, pin):
    directory = ci / 'ta-artifacts'
    if directory.is_symlink():
        raise ValueError('Refusing symlinked archive directory')
    return directory / (pin['archive_sha256'] + '.zip')


def promote(request, verifier):
    # A separate review commits these exact public outputs while the
    # signing run is still available. Do not change the active pin.
    pin = load_pin(request, FIELDS)
    signing = signing_input(CI / SIGNING, pin)
    archive = download(pin)
    verify(archive, pin, signing, verifier)
    path = archive_path(CI, pin)
    path.parent.mkdir(exist_ok=True)
    # Keep the approved signer inputs stable while future signing requests change.
    snapshot = path.with_suffix('.json')
    if snapshot.exists() or snapshot.is_symlink():
        raise FileExistsError(snapshot)
    with path.open('xb') as f:
        f.write(archive)
    with snapshot.open('xb') as f:
        f.write((CI / SIGNING).read_bytes())
    print(f"Review {path} against {REPO} signing run {pin['run_id']}, artifact {pin['artifact_id']}")


def offline(sdk, selected, verifier):
    pin, signing = selected
    path = archive_path(sdk / '.repo/manifests/ci', pin)
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_ARCHIVE:
        raise ValueError('Missing or invalid promoted fingerprint TA archive')
    return verify(path.read_bytes(), pin, signing, verifier)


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
    pin, _ = selected
    if not source or Path(source).is_symlink():
        raise ValueError('Missing or symlinked verified TA')
    data = Path(source).read_bytes()
    if sha(data) != pin['signed_sha256']:
        raise ValueError('Verified fingerprint TA changed before staging')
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
    parser.add_argument('action', choices=('promote', 'select', 'verify', 'stage', 'clean'))
    parser.add_argument('path', type=Path, help='proposed pin for promote, SDK directory otherwise')
    parser.add_argument('--verifier', type=Path)
    args = parser.parse_args()
    if args.action == 'promote':
        if not args.verifier:
            parser.error('promotion requires the pinned offline verifier')
        promote(args.path, args.verifier)
        return
    sdk = args.path
    if args.action == 'clean':
        clean(sdk)
        return
    selected = selection(sdk)
    if args.action == 'select':
        export(RK_LAPIS_FPC_TEE='y' if selected else 'n', FPC_TA_FILE='',
               RK_LAPIS_FPC_TA_SHA256=selected[0]['signed_sha256'] if selected else '',
               FPC_TA_INFRA_SHA=selected[1]['infra_commit'] if selected else '')
    elif args.action == 'verify':
        if not selected or not args.verifier:
            raise ValueError('Missing TA pin or verifier')
        pin, _ = selected
        data = offline(sdk, selected, args.verifier)
        path = args.verifier.parent / TA
        with path.open('xb') as f:
            f.write(data)
        export(FPC_TA_FILE=path)
        print(f"Verified signing run {pin['run_id']} artifact {pin['artifact_id']} SHA-256 {sha(data)}")
    else:
        if (os.environ.get('RK_LAPIS_FPC_TEE') != ('y' if selected else 'n')
                or os.environ.get('RK_LAPIS_FPC_TA_SHA256', '') != (selected[0]['signed_sha256'] if selected else '')):
            raise ValueError('Fingerprint TA selection changed before staging')
        stage(sdk, selected, os.environ.get('FPC_TA_FILE', ''))


if __name__ == '__main__':
    main()
