"""Offline workflow tests. Use only disposable local archives and a mock signer."""
from contextlib import chdir
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import fpc_ta_signing as ta


def zipped(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as z:
        for name, data in files.items():
            z.writestr(name, data)
    return buf.getvalue()


def archive(path, name, data):
    with tarfile.open(path, 'w:xz' if path.suffix == '.xz' else 'w') as tar:
        info = tarfile.TarInfo(name)
        info.size = len(data)
        info.mode = 0o755
        tar.addfile(info, io.BytesIO(data))
    digest = ta.sha(path.read_bytes())
    path.rename(digest + ''.join(path.suffixes))
    return digest


TOOL = (f'#!{sys.executable}\n' + '''
from pathlib import Path
import hashlib, os, sys
args = dict(zip(sys.argv[2::2], sys.argv[3::2], strict=True))
assert os.environ.get('GH_TOKEN') is None
assert args['--key-arn'].endswith('a' * 32)
assert args['--public-key-sha256'] == hashlib.sha256(b'public').hexdigest()
if sys.argv[1] == 'sign':
    token = Path(os.environ['AWS_WEB_IDENTITY_TOKEN_FILE'])
    assert token.read_text() == 'mock' and token.stat().st_mode & 0o777 == 0o600
    assert os.environ['AWS_ROLE_ARN'].endswith(':role/lapis-ota-v2-production-ta-sign')
    assert os.environ['AWS_REGION'] == 'us-west-2'
    data = Path(args['--in']).read_bytes()
    assert data == b'elf' and args['--input-sha256'] == hashlib.sha256(data).hexdigest()
    assert args['--run-id'] == '100' and len(args['--source-commit']) == 40
    assert len(args['--sdk-sha256']) == len(args['--toolchain-sha256']) == 64
    out = Path(args['--out'])
    out.mkdir()
    (out / 'UUID.ta').write_bytes(b'ta')
    (out / 'public.der').write_bytes(b'public')
    (out / 'receipt.json').write_bytes(b'{}')
    Path('token-path').write_text(str(token))
else:
    assert sys.argv[1] == 'verify' and not os.environ.get('AWS_WEB_IDENTITY_TOKEN_FILE')
    assert not Path(Path('token-path').read_text()).exists()
    assert (Path(args['--dir']) / 'UUID.ta').is_file()
    Path('verified').touch()
''').replace('UUID', ta.UUID).encode()


class TestSigning(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.enterContext(chdir(temp.name))
        self.enterContext(patch.dict(os.environ, dict(
            GITHUB_SHA='1'*40, GITHUB_RUN_ID='100', GH_TOKEN='fake', GITHUB_STEP_SUMMARY='summary',
            GITHUB_OUTPUT='out', SIGNER_ARTIFACT_ID='30', SIGNER_SHA256=ta.sha(TOOL))))
        self.token = self.enterContext(patch.object(ta, 'oidc_token', return_value='mock'))
        self.git = self.enterContext(patch.object(ta, 'github', side_effect=self.api))
        self.run = dict(repository=dict(full_name=ta.REPO), head_repository=dict(full_name=ta.REPO),
                        event='workflow_dispatch', head_branch='main', path=ta.BUILD,
                        status='completed', conclusion='success', id=10, head_sha='b'*40)
        self.pin = dict(schema=1, enabled=True, source_commit='c'*40, infra_commit='d'*40,
                        sdk_sha256='e'*64, toolchain_sha256='f'*64, input_sha256=ta.sha(b'elf'),
                        build_run_id='10', build_artifact_id='20', public_key_sha256=ta.sha(b'public'),
                        key_arn='arn:aws:kms:us-west-2:322551983552:key/mrk-'+'a'*32)
        self.jobs = []
        self.signer_run = 100
        self.set_archive({'build.json': json.dumps({k: self.pin[k] for k in (*ta.BUILD_FIELDS, 'input_sha256')}),
                          ta.ELF: b'elf'})
        ta.PIN.parent.mkdir()
        ta.PIN.write_text(json.dumps(self.pin))

    def set_archive(self, files):
        self.archive = zipped(files)
        self.pin['build_archive_sha256'] = ta.sha(self.archive)

    def api(self, path, *_):
        if path == 'actions/artifacts/20/zip':
            return self.archive
        if path == 'actions/artifacts/30/zip':
            return zipped({'ta-sign': TOOL})
        return json.dumps({
            'git/ref/heads/main': {'object': {'sha': '1'*40}},
            'actions/workflows/rk3576-ta-signing.yml/runs?branch=main&per_page=100':
                [{'workflow_runs': [dict(id=90, status='completed')]}],
            'actions/runs/90/jobs': dict(jobs=self.jobs),
            'actions/artifacts/30': dict(name='reviewed-ta-signer', id=30, expired=False,
                                         workflow_run=dict(id=self.signer_run, head_sha='1'*40),
                                         size_in_bytes=len(TOOL)),
            'actions/runs/10': self.run,
            'actions/artifacts/20': dict(name='lapis-fpc-ta-unsigned', id=20, expired=False,
                                         workflow_run=dict(id=10, head_sha='b'*40),
                                         size_in_bytes=len(self.archive)),
        }[path]).encode()

    def test_build_review_issue_verify(self):
        src = Path('hwserviced')
        code = src / 'tools/fp-hw-approval-poc/ta'
        code.mkdir(parents=True)
        (code / 'Makefile').write_text('$(O)/%.stripped.elf:\n\tmkdir -p $(O)\n\t$(CROSS_COMPILE)gcc >$@\n')
        subprocess.run(['git', 'init', '-q', src], check=True)
        subprocess.run(['git', '-C', src, 'add', '.'], check=True)
        subprocess.run(['git', '-C', src, '-c', 'user.name=test', '-c', 'user.email=test@example.org',
                        '-c', 'commit.gpgSign=false', 'commit', '-qm', 'fixture'], check=True)
        self.pin.update(source_commit=subprocess.check_output(
            ['git', '-C', src, 'rev-parse', 'HEAD'], text=True).strip(),
            sdk_sha256=archive(Path('sdk.tar'), 'mk/sdk.mk', b'sdk'),
            toolchain_sha256=archive(Path('gcc.tar.xz'), ta.TOOLCHAIN + '/bin/arm-none-linux-gnueabihf-gcc',
                                     b'#!/bin/sh\nprintf elf\n'))
        build = {k: self.pin[k] for k in ('schema', 'enabled', *ta.BUILD_FIELDS)}
        ta.build(ta.validate_pin(build, ta.BUILD_FIELDS), src, Path('.'), Path('unsigned'))
        (code / 'local.h').touch()
        with self.assertRaisesRegex(ValueError, 'Unexpected changes'):
            ta.build(build, src, Path('.'), Path('another'))
        self.set_archive({p.name: p.read_bytes() for p in Path('unsigned').iterdir()})
        ta.PIN.write_text(json.dumps(self.pin))
        ta.review(ta.load_pin(ta.PIN))
        self.token.assert_not_called()
        ta.issue(ta.load_pin(ta.PIN))
        self.token.assert_called_once()
        self.assertTrue(Path('verified').exists())
        self.assertIn(self.pin['input_sha256'], Path('summary').read_text())

    def test_disabled_and_malformed_pins(self):
        for changes in [dict(enabled=False), dict(schema=True), dict(key_arn='alias/x'),
                        dict(source_commit='main'), dict(build_run_id=1), dict(unknown='x')]:
            with self.assertRaises(ValueError):
                ta.validate_pin(self.pin | changes)
        ta.PIN.write_text('{"schema": 1, ' + json.dumps(self.pin)[1:])
        with self.assertRaisesRegex(ValueError, 'Duplicate'):
            ta.load_pin(ta.PIN)

    def test_declined_request_may_retry_but_started_issuance_blocks_duplicates(self):
        self.jobs.append(dict(name=f"Sign {self.pin['input_sha256']} with {self.pin['public_key_sha256']}",
                              steps=[]))
        ta.review(self.pin)
        self.jobs[0]['steps'].append(dict(name='Issue the reviewed TA', started_at='t', conclusion='cancelled'))
        with self.assertRaisesRegex(ValueError, 'already'):
            ta.review(self.pin)
        self.token.assert_not_called()

    def test_promoted_archive_blocks_duplicate_after_run_expiry(self):
        archive = zipped({ta.UUID + '.ta': b'ta', 'public.der': b'der', 'receipt.json': json.dumps(self.pin)})
        directory = Path('ci/ta-artifacts')
        directory.mkdir()
        (directory / (ta.sha(archive) + '.zip')).write_bytes(archive)
        with self.assertRaisesRegex(ValueError, 'already'):
            ta.review(self.pin)
        ta.check_duplicate(self.pin | {'public_key_sha256': 'd'*64})

    def test_recheck_before_identity(self):
        for changes in [dict(input_sha256='0'*64), dict(build_archive_sha256='0'*64),
                        dict(toolchain_sha256='0'*64), dict(source_commit='1'*40)]:
            with self.assertRaises(ValueError):
                ta.issue(self.pin | changes)
        with patch.dict(os.environ, {'SIGNER_SHA256': '0'*64}):
            with self.assertRaises(ValueError):
                ta.issue(self.pin)
        with patch.dict(os.environ, {'GITHUB_SHA': '2'*40}):
            with self.assertRaises(ValueError):
                ta.issue(self.pin)
        self.signer_run = 91
        with self.assertRaisesRegex(ValueError, 'review job'):
            ta.issue(self.pin)
        self.run['head_branch'] = 'other'
        with self.assertRaises(ValueError):
            ta.issue(self.pin)
        self.token.assert_not_called()

    def test_strict_archive_members(self):
        with self.assertRaises(ValueError):
            ta.unpack(zipped({'name': b'data', '../other': b'x'}), ['name'])
        with self.assertRaises(ValueError):
            ta.unpack(zipped({'nameX': b'data'}).replace(b'nameX', b'name\0'), ['name'])


if __name__ == '__main__':
    unittest.main()
