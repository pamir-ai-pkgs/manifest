"""Offline tests for the fingerprint TA consumer. No KMS or production material."""
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

spec = importlib.util.spec_from_file_location('consumer', Path(__file__).with_name('stage-fpc-ta.py'))
ta = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ta)


def encode(data):
    return json.dumps(data).encode()


def archive(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as z:
        for name, data in files.items():
            z.writestr(name, data)
    return buf.getvalue()


class Consumer(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.manifest = self.root / '.repo/manifests'
        self.ci = self.manifest / 'ci'
        self.ci.mkdir(parents=True)
        self.trusted = self.root / 'trusted'
        self.trusted.mkdir()
        self.enter_patch = patch.object(ta, 'CI', self.trusted)
        self.enter_patch.start()
        self.addCleanup(self.enter_patch.stop)

        self.signing = dict(schema=1, enabled=True, source_commit='a'*40,
                            sdk_sha256='b'*64, toolchain_sha256='c'*64, infra_commit='d'*40,
                            input_sha256='e'*64, public_key_sha256=ta.sha(b'der'),
                            key_arn='arn:aws:kms:us-west-2:322551983552:key/mrk-'+'a'*32,
                            build_run_id='12', build_artifact_id='34', build_archive_sha256='f'*64)
        receipt = {k: self.signing[k] for k in ('source_commit', 'input_sha256', 'sdk_sha256',
                                                'toolchain_sha256', 'key_arn', 'public_key_sha256')}
        receipt.update(schema=1, uuid=ta.UUID, algorithm='RSASSA_PSS_SHA_256',
                       run_id='56', signed_sha256=ta.sha(b'signed'))
        self.files = {ta.TA: b'signed', 'public.der': b'der', 'receipt.json': encode(receipt)}
        self.payload = archive(self.files)
        self.pin = dict(schema=1, enabled=True, mkosi_commit='1'*40, run_id='56', artifact_id='78',
                        archive_sha256=ta.sha(self.payload), signing_pin_sha256=ta.sha(encode(self.signing)),
                        receipt_sha256=ta.sha(encode(receipt)), signed_sha256=ta.sha(b'signed'))
        self.write_pin(self.pin)
        snapshot = ta.archive_path(self.ci, self.pin).with_suffix('.json')
        snapshot.parent.mkdir()
        snapshot.write_bytes(encode(self.signing))
        (self.manifest / 'rk3576-debian-ab.xml').write_text(
            '<manifest><project name="linux-rockchip-mkosi" path="mkosi" revision="'+'1'*40+'"/></manifest>')
        self.tree = self.root / 'lapis-fpc-tee'
        self.verifier = self.root / 'ta-sign'
        self.verifier.write_text('#!/bin/sh\n[ "$1" = verify ] && [ "$2" = --dir ] && [ -s "$3/receipt.json" ]'
                                 ' && [ "$4" = --public-key-sha256 ] && [ "$6" = --key-arn ]\n')
        self.verifier.chmod(0o755)

    def write_pin(self, pin):
        for ci in (self.ci, self.trusted):
            (ci / ta.PIN).write_bytes(encode(pin))

    def test_historical_and_disabled_manifests_clear_old_inputs(self):
        self.write_pin(dict(schema=1, enabled=False))
        self.tree.mkdir()
        (self.tree / ta.TA).write_bytes(b'stale')
        ta.stage(self.root, ta.selection(self.root), '')
        self.assertFalse(self.tree.exists())
        (self.ci / ta.PIN).unlink()
        self.assertIsNone(ta.selection(self.root))
        self.write_pin(self.pin)
        (self.ci / ta.PIN).unlink()
        with self.assertRaises(ValueError):
            ta.selection(self.root)

    def test_pins_cannot_drift_or_accept_overrides(self):
        for changes in (dict(artifact_id='latest'), dict(archive_sha256='a'), dict(repository='other'),
                        dict(mkosi_commit='0'*40), dict(signing_pin_sha256='0'*64)):
            self.write_pin(self.pin | changes)
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                ta.selection(self.root)
        self.write_pin(self.pin)
        (self.trusted / ta.PIN).write_text('{}')
        with self.assertRaises(ValueError):
            ta.selection(self.root)

    def test_only_the_exact_run_and_archive_are_downloaded(self):
        repo = dict(full_name=ta.REPO)
        run = dict(id=56, head_sha='a'*40, repository=repo, head_repository=repo, head_branch='main',
                   event='workflow_dispatch', status='completed', conclusion='success',
                   path='.github/workflows/rk3576-ta-signing.yml')
        art = dict(id=78, workflow_run=dict(id=56, head_sha=run['head_sha']), name='lapis-fpc-ta',
                   expired=False, size_in_bytes=len(self.payload), digest='sha256:'+self.pin['archive_sha256'])
        def fetch(r, a, signing):
            endpoints = {'actions/runs/56': encode(r), 'actions/artifacts/78': encode(a),
                         'contents/ci/'+ta.SIGNING+'?ref='+run['head_sha']: signing,
                         'actions/artifacts/78/zip': self.payload}
            with patch.object(ta, 'github', lambda endpoint, *args: endpoints[endpoint]):
                return ta.download(self.pin)
        signed = encode(self.signing)
        self.assertEqual(fetch(run, art, signed), self.payload)
        for changes in (dict(head_branch='other'), dict(head_repository=dict(full_name='fork')),
                        dict(event='push'), dict(path='another.yml'), dict(conclusion='failure')):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                fetch(run | changes, art, signed)
        for changes in (dict(expired=True), dict(id=89), dict(name='other'), dict(digest='wrong'),
                        dict(workflow_run=dict(id=57))):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                fetch(run, art | changes, signed)
        with self.assertRaises(ValueError):
            fetch(run, art, b'changed')

    def test_only_signed_ta_reaches_mkosi_and_changed_source_fails(self):
        selected = ta.selection(self.root)
        src = self.root / 'verified'
        src.write_bytes(ta.verify(self.payload, *selected, self.verifier))
        for _ in range(2):
            ta.stage(self.root, selected, src)
            self.assertEqual(list(self.tree.iterdir()), [self.tree / ta.TA])
            self.assertEqual((self.tree / ta.TA).read_bytes(), b'signed')
        src.write_bytes(b'changed')
        with self.assertRaises(ValueError):
            ta.stage(self.root, selected, src)
        self.assertFalse(self.tree.exists())

    def test_mismatched_archive_files_or_receipt_are_rejected(self):
        with self.assertRaises(ValueError):
            ta.verify(self.payload+b'changed', self.pin, self.signing, self.verifier)
        for name in [*self.files, '../escape', 'extra']:
            raw = archive(self.files | {name: b'changed'})
            with self.subTest(name=name), self.assertRaises(ValueError):
                ta.verify(raw, self.pin | dict(archive_sha256=ta.sha(raw)), self.signing, self.verifier)
        receipt = encode(json.loads(self.files['receipt.json']) | dict(run_id='57'))
        raw = archive(self.files | {'receipt.json': receipt})
        pin = self.pin | dict(archive_sha256=ta.sha(raw), receipt_sha256=ta.sha(receipt))
        with self.assertRaises(ValueError):
            ta.verify(raw, pin, self.signing, self.verifier)

    def test_offline_verification_failure_blocks_staging(self):
        self.verifier.write_text('#!/bin/sh\nexit 7\n')
        with self.assertRaises(subprocess.CalledProcessError):
            ta.verify(self.payload, self.pin, self.signing, self.verifier)
        self.assertFalse(self.tree.exists())

    def test_promotion_then_offline_rebuild_after_actions_expiry(self):
        request = self.root / 'request.json'
        request.write_bytes(encode(self.pin))
        (self.trusted / ta.SIGNING).write_bytes(encode(self.signing))
        (self.trusted / ta.PIN).write_bytes(encode(dict(schema=1, enabled=False)))
        with patch.object(ta, 'download', return_value=self.payload):
            ta.promote(request, self.verifier)
            with self.assertRaises(FileExistsError):
                ta.promote(request, self.verifier)
        self.assertFalse(json.loads((self.trusted / ta.PIN).read_bytes())['enabled'])
        # Simulate the separate reviewed archive and activation commits.
        self.write_pin(self.pin)
        artifact = ta.archive_path(self.ci, self.pin)
        # A subsequent signing request must not change this image's approved key.
        (self.ci / ta.SIGNING).write_text('{}')
        self.assertEqual(artifact.with_suffix('.json').read_bytes(),
                         ta.archive_path(self.trusted, self.pin).with_suffix('.json').read_bytes())
        artifact.write_bytes(ta.archive_path(self.trusted, self.pin).read_bytes())
        env = self.root / 'job.env'
        with patch.object(ta, 'github', side_effect=AssertionError('Actions artifact expired')), \
                patch.dict(os.environ, GITHUB_ENV=str(env)):
            for action in ('select', 'verify', 'stage', 'clean'):
                with patch.object(sys, 'argv', ['consumer', action, str(self.root),
                                                '--verifier', str(self.verifier)]):
                    ta.main()
                os.environ.update(line.split('=', 1) for line in env.read_text().splitlines())
                if action == 'stage':
                    self.assertEqual(os.environ['RK_LAPIS_FPC_TEE'], 'y')
                    self.assertEqual(os.environ['RK_LAPIS_FPC_TA_SHA256'], self.pin['signed_sha256'])
                    self.assertEqual((self.tree / ta.TA).read_bytes(), b'signed')
            self.assertFalse(self.tree.exists())
            artifact.write_bytes(b'wrong')
            with self.assertRaises(ValueError):
                ta.offline(self.root, ta.selection(self.root), self.verifier)
            artifact.unlink()
            with self.assertRaises(ValueError):
                ta.offline(self.root, ta.selection(self.root), self.verifier)

    def test_failed_promotion_does_not_leave_an_archive(self):
        (self.trusted / ta.SIGNING).write_bytes(encode(self.signing))
        with patch.object(ta, 'download', return_value=b'wrong'), self.assertRaises(ValueError):
            ta.promote(self.trusted / ta.PIN, self.verifier)
        self.assertFalse(ta.archive_path(self.trusted, self.pin).exists())

    def test_staging_rejects_symlinked_or_dirty_directory(self):
        self.tree.symlink_to(self.ci)
        with self.assertRaises(ValueError):
            ta.clean(self.root)
        self.tree.unlink()
        self.tree.mkdir()
        (self.tree / 'unexpected').touch()
        with self.assertRaises(OSError):
            ta.clean(self.root)


if __name__ == '__main__':
    unittest.main()
