#!/usr/bin/env python3
"""Build and sign only the reviewed RK3576 fingerprint TA request."""
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import zipfile

REPO = 'pamir-ai-pkgs/manifest'
BUILD = '.github/workflows/rk3576-ta-build.yml'
TOOLCHAIN = 'gcc-arm-10.3-2021.07-x86_64-arm-none-linux-gnueabihf'
UUID = '9ac556a4-4bde-4ffc-a36a-c9a44dfb3da2'
KEY_ARN = r'arn:aws:kms:us-west-2:322551983552:key/mrk-[0-9a-f]{32}'
SHA = r'[0-9a-f]{64}'
COMMIT = r'[0-9a-f]{40}'
ID = r'[1-9][0-9]{0,19}'
BUILD_FIELDS = dict(source_commit=COMMIT, sdk_sha256=SHA, toolchain_sha256=SHA)
SIGN_FIELDS = dict(**BUILD_FIELDS, infra_commit=COMMIT, key_arn=KEY_ARN,
                   public_key_sha256=SHA, input_sha256=SHA, build_run_id=ID,
                   build_artifact_id=ID, build_archive_sha256=SHA)
PIN = Path('ci/fpc-ta-signing.json')
BUILD_PIN = Path('ci/fpc-ta-build.json')
ELF = 'ta.stripped.elf'
MAX_ARCHIVE = 32 * 1024 * 1024


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def unique(items):
    obj = dict(items)
    require(len(obj) == len(items), 'Duplicate JSON field')
    return obj


def validate_pin(pin, fields=SIGN_FIELDS):
    require(isinstance(pin, dict) and type(pin.get('schema')) is int and pin['schema'] == 1
            and pin.get('enabled') is True, 'TA request is disabled or unsupported')
    require(pin.keys() == fields.keys() | {'schema', 'enabled'}, 'Unexpected TA pin fields')
    for key, pattern in fields.items():
        value = pin[key]
        require(isinstance(value, str) and re.fullmatch(pattern, value), 'Invalid ' + key)
    return pin


def load_pin(path, fields=SIGN_FIELDS):
    require(not path.is_symlink(), 'Unexpected pin symlink')
    return validate_pin(json.loads(path.read_bytes(), object_pairs_hook=unique), fields)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def github(path, *options):
    return subprocess.check_output(['gh', 'api', f'repos/{REPO}/{path}', *options])


def current_main():
    require(json.loads(github('git/ref/heads/main'))['object']['sha'] == os.environ['GITHUB_SHA'],
            'Main moved since dispatch. Review the current pin.')


def check_duplicate(pin):
    digest, public = pin['input_sha256'], pin['public_key_sha256']
    reason = 'Signing already attempted for this ELF and key. Recover the original artifact.'
    # Promoted releases are the durable record after GitHub retires run history.
    for path in Path('ci/ta-artifacts').glob('*.zip'):
        archive = path.read_bytes()
        require(path.stem == sha(archive), 'Unexpected TA archive digest')
        receipt = unpack(archive, [UUID + '.ta', 'receipt.json', 'public.der'])['receipt.json']
        old = json.loads(receipt, object_pairs_hook=unique)
        require((digest, public) != (old['input_sha256'], old['public_key_sha256']), reason)
    # Cover the interval before promotion, including an interrupted upload.
    # Declined reviews have no started signing step and can be submitted again.
    pages = json.loads(github('actions/workflows/rk3576-ta-signing.yml/runs?branch=main&per_page=100',
                              '--paginate', '--slurp'))
    for page in pages:
        for run in page['workflow_runs']:
            if str(run['id']) == os.environ['GITHUB_RUN_ID'] or run['status'] != 'completed':
                continue
            jobs = json.loads(github(f"actions/runs/{run['id']}/jobs"))['jobs']
            for job in jobs:
                if job['name'] == f'Sign {digest} with {public}':
                    require(not any(step['name'] == 'Issue the reviewed TA' and step.get('started_at')
                                    and step.get('conclusion') != 'skipped'
                                    for step in job.get('steps', [])), reason)


def unpack(archive, names):
    require(len(archive) <= MAX_ARCHIVE, 'TA archive too large')
    with zipfile.ZipFile(io.BytesIO(archive)) as z:
        require(sorted(z.namelist()) == sorted(names), 'Unexpected archive members')
        for item in z.infolist():
            require(item.orig_filename == item.filename
                    and stat.S_IFMT(item.external_attr >> 16) in (0, stat.S_IFREG)
                    and 0 < item.file_size <= MAX_ARCHIVE, 'Invalid archive member')
        # Read by exact name and write only to caller-owned paths.
        return {name: z.read(name) for name in names}


def unsigned(pin):
    run_id, artifact_id = pin['build_run_id'], pin['build_artifact_id']
    run = json.loads(github('actions/runs/' + run_id))
    require(run['repository']['full_name'] == run['head_repository']['full_name'] == REPO
            and run['event'] == 'workflow_dispatch' and run['head_branch'] == 'main'
            and run['path'] == BUILD and run['status'] == 'completed'
            and run['conclusion'] == 'success' and str(run['id']) == run_id,
            'Unsigned TA must come from a successful manual main build')
    api = 'actions/artifacts/' + artifact_id
    info = json.loads(github(api))
    require(str(info['id']) == artifact_id and str(info['workflow_run']['id']) == run_id
            and info['workflow_run']['head_sha'] == run['head_sha']
            and info['expired'] is False and info['name'] == 'lapis-fpc-ta-unsigned'
            and 0 < info['size_in_bytes'] <= MAX_ARCHIVE,
            'Wrong unsigned TA artifact')
    archive = github(api + '/zip')
    require(sha(archive) == pin['build_archive_sha256'], 'Wrong build archive digest')
    files = unpack(archive, [ELF, 'build.json'])
    receipt = json.loads(files['build.json'], object_pairs_hook=unique)
    expected = {k: pin[k] for k in (*BUILD_FIELDS, 'input_sha256')}
    require(receipt == expected and sha(files[ELF]) == pin['input_sha256'],
            'Unsigned TA differs from reviewed source, SDK, toolchain or ELF')
    return files[ELF]


def output(**values):
    with open(os.environ['GITHUB_OUTPUT'], 'a') as stream:
        for key, value in values.items():
            print(f'{key}={value}', file=stream)


def review(pin):
    current_main()
    check_duplicate(pin)
    unsigned(pin)
    output(infra_commit=pin['infra_commit'], run=pin['build_run_id'],
           artifact=pin['build_artifact_id'], digest=pin['input_sha256'], public=pin['public_key_sha256'])
    with open(os.environ['GITHUB_STEP_SUMMARY'], 'a') as summary:
        print('## Review the exact TA request before approving\n', file=summary)
        print('Manifest commit `' + os.environ['GITHUB_SHA'] + '`\n', file=summary)
        for field in SIGN_FIELDS:
            print(f'- {field} `{pin[field]}`', file=summary)


def build(pin, source, archives, out):
    revision = subprocess.check_output(['git', '-C', source, 'rev-parse', 'HEAD'], text=True).strip()
    require(pin['source_commit'] == revision, 'Wrong hwserviced revision')
    ta = 'tools/fp-hw-approval-poc/ta'
    require(not subprocess.check_output(['git', '-C', source, 'status', '--porcelain',
                                         '--untracked-files=all', '--ignored', '--', ta]),
            'Unexpected changes in TA source tree')
    with tempfile.TemporaryDirectory() as root:
        root = Path(root)
        for name in ('sdk', 'toolchain'):
            digest = pin[name + '_sha256']
            suffix = '.tar' if name == 'sdk' else '.tar.xz'
            with (archives / (digest + suffix)).open('rb') as archive:
                require(hashlib.file_digest(archive, 'sha256').hexdigest() == digest, 'Wrong ' + name)
                archive.seek(0)
                with tarfile.open(fileobj=archive, mode='r:*') as tar:
                    tar.extractall(root / name, filter='data')
        require(not (root / 'sdk/keys').exists(), 'Use the SDK export without signing keys')
        compiler = root / 'toolchain' / TOOLCHAIN / 'bin'
        require(os.access(compiler / 'arm-none-linux-gnueabihf-gcc', os.X_OK), 'Missing pinned compiler')
        # Request the stripped ELF directly. The SDK's default target also signs.
        target = root / 'out' / (UUID + '.stripped.elf')
        subprocess.run(['make', '-C', source / ta,
                        'CROSS_COMPILE=arm-none-linux-gnueabihf-', 'TA_DEV_KIT_DIR=' + str(root / 'sdk'),
                        'O=' + str(target.parent), target], check=True,
                       env={'PATH': f'{compiler}:/usr/bin:/bin', 'LC_ALL': 'C'})
        require(target.is_file() and not target.is_symlink(), 'Missing TA ELF')
        require(not (target.parent / (UUID + '.ta')).exists(), 'Unexpected signed build')
        out.mkdir()
        shutil.copyfile(target, out / ELF)
    receipt = {k: pin[k] for k in BUILD_FIELDS}
    receipt['input_sha256'] = sha((out / ELF).read_bytes())
    (out / 'build.json').write_text(json.dumps(receipt, sort_keys=True) + '\n')
    print(json.dumps(receipt, indent=2))


def oidc_token():
    # Fetch only after rechecking the input. Keep the runner token out of argv.
    from urllib.request import Request, urlopen
    req = Request(os.environ['ACTIONS_ID_TOKEN_REQUEST_URL'] + '&audience=sts.amazonaws.com',
                  headers={'Authorization': 'Bearer ' + os.environ['ACTIONS_ID_TOKEN_REQUEST_TOKEN']})
    with urlopen(req, timeout=15) as response:
        return json.load(response)['value']


def issue(pin):
    current_main()
    data = unsigned(pin)
    # The executable comes exclusively from the trusted review job in this run.
    signer_id = os.environ['SIGNER_ARTIFACT_ID']
    require(re.fullmatch(ID, signer_id), 'Invalid signer artifact ID')
    api = 'actions/artifacts/' + signer_id
    info = json.loads(github(api))
    require(str(info['id']) == signer_id and info['name'] == 'reviewed-ta-signer'
            and str(info['workflow_run']['id']) == os.environ['GITHUB_RUN_ID']
            and info['workflow_run']['head_sha'] == os.environ['GITHUB_SHA']
            and info['expired'] is False and 0 < info['size_in_bytes'] <= MAX_ARCHIVE,
            'Signer must come from this review job')
    tool = unpack(github(api + '/zip'), ['ta-sign'])['ta-sign']
    require(sha(tool) == os.environ['SIGNER_SHA256'], 'Unexpected signing executable')
    run = os.environ['GITHUB_RUN_ID']
    require(re.fullmatch(ID, run), 'Invalid workflow run')
    out = Path('signed')
    require(not out.exists(), 'Existing output')
    key = ['--key-arn', pin['key_arn'], '--public-key-sha256', pin['public_key_sha256']]
    with tempfile.TemporaryDirectory() as root:
        binary, unsigned_file, token = (Path(root) / name for name in ('ta-sign', ELF, 'token'))
        unsigned_file.write_bytes(data)
        binary.write_bytes(tool)
        binary.chmod(0o700)
        token.touch(mode=0o600)
        token.write_text(oidc_token())
        try:
            subprocess.run([binary, 'sign', '--in', unsigned_file, '--out', out, '--run-id', run,
                            '--input-sha256', pin['input_sha256'], '--source-commit', pin['source_commit'],
                            '--sdk-sha256', pin['sdk_sha256'], '--toolchain-sha256', pin['toolchain_sha256'],
                            *key], check=True, env={
                                'AWS_ROLE_ARN': 'arn:aws:iam::322551983552:role/lapis-ota-v2-production-ta-sign',
                                'AWS_REGION': 'us-west-2', 'AWS_WEB_IDENTITY_TOKEN_FILE': str(token)})
        finally:
            token.unlink()
        subprocess.run([binary, 'verify', '--dir', out, *key], check=True, env={})
    names = {UUID + '.ta', 'receipt.json', 'public.der'}
    require({f.name for f in out.iterdir()} == names
            and all(f.is_file() and not f.is_symlink() for f in out.iterdir()), 'Unexpected signing output')
    require(sha((out / 'public.der').read_bytes()) == pin['public_key_sha256'], 'Wrong public key')
    with open(os.environ['GITHUB_STEP_SUMMARY'], 'a') as summary:
        print('## Pin these SHA-256 digests before image assembly\n', file=summary)
        for path in (PIN, out / (UUID + '.ta'), out / 'receipt.json'):
            print(f'- {path} `{sha(path.read_bytes())}`', file=summary)


def main():
    command, = sys.argv[1:]
    if command in ('source', 'build'):
        pin = load_pin(BUILD_PIN, BUILD_FIELDS)
        if command == 'source':
            output(source_commit=pin['source_commit'])
        else:
            build(pin, Path('hwserviced'), Path('/srv/lapis-ta-inputs/sha256'), Path('unsigned'))
    elif command == 'review':
        review(load_pin(PIN))
    elif command == 'issue':
        issue(load_pin(PIN))
    else:
        raise ValueError('Unknown TA command')


if __name__ == '__main__':
    main()
