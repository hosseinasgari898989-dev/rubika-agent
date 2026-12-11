from __future__ import annotations

import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent.source import dl_mega_link as mega


class FakeStorage:
    def __init__(self, fail_export=False, names=None):
        self.fail_export = fail_export
        self.names = set(names or [])
        self.uploaded = []
        self.deleted = []

    def upload(self, path, directory):
        self.uploaded.append((Path(path).name, directory))
        self.names.add(Path(path).name)
        return "/Rubika-Agent/" + directory + "/" + Path(path).name

    def export_link(self, remote):
        if self.fail_export:
            raise RuntimeError("export failed")
        return "https://mega.nz/file/AbCd1234#" + "a" * 32

    def delete(self, remote):
        self.deleted.append(remote)
        self.names.discard(remote.rsplit("/", 1)[-1])

    def list_directory(self, directory):
        return sorted(self.names)


class MegaLinkTests(unittest.TestCase):
    def test_ensure_megacmd_returns_when_already_installed(self):
        runner = mock.Mock()
        self.assertTrue(mega.ensure_megacmd(runner=runner, which=lambda name: True))
        runner.assert_not_called()

    def test_ensure_megacmd_installs_package_when_needed(self):
        installed = set()
        calls = []

        def which(name):
            return name in installed

        def runner(args, **kwargs):
            calls.append(args)
            if args[:3] == ["sudo", "apt-get", "install"]:
                installed.update({"mega-login", "mega-put"})
            return subprocess.CompletedProcess(args, 0, "", "")

        self.assertTrue(mega.ensure_megacmd(runner=runner, which=which))
        self.assertEqual([call[0] for call in calls], ["curl", "sudo", "sudo"])
        self.assertIn("megacmd-xUbuntu_24.04_amd64.deb", calls[0][-1])

    def test_ensure_megacmd_returns_false_when_install_fails(self):
        def runner(args, **kwargs):
            code = 1 if args[:2] == ["sudo", "apt-get"] and args[2] == "update" else 0
            return subprocess.CompletedProcess(args, code, "", "failed")

        self.assertFalse(mega.ensure_megacmd(runner=runner, which=lambda name: False))

    def test_login_requires_both_credentials(self):
        runner = mock.Mock(return_value=subprocess.CompletedProcess([], 0, "", ""))
        self.assertFalse(mega.login({}, runner=runner))
        self.assertFalse(mega.login({"MEGA_DL_EMAIL": "x"}, runner=runner))
        runner.assert_not_called()
        env = {"MEGA_DL_EMAIL": "user@example.test", "MEGA_DL_PASSWORD": "secret"}
        self.assertTrue(mega.login(env, runner=runner))
        self.assertEqual([c.args[0] for c in runner.call_args_list], [
            ["mega-login", "user@example.test", "secret"],
            ["mega-whoami"],
        ])

    def test_make_link_uploads_unique_file_and_returns_public_url(self):
        storage = FakeStorage()
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "video.mp4"
            source.write_bytes(b"video")
            url, remote = mega.make_link(source, 7, storage=storage)
            self.assertTrue(mega.REMOTE_RE.fullmatch(remote), remote)
            self.assertRegex(url, r"^https://mega\.(?:nz|io)/file/[A-Za-z0-9_-]+#[A-Za-z0-9_-]+$")
            self.assertEqual(storage.uploaded[0][1], "tmp-links")
            self.assertEqual(Path(folder, remote.rsplit("/", 1)[-1]).read_bytes(), b"video")
            self.assertFalse(source.exists())

    def test_make_link_deletes_uploaded_file_when_export_fails(self):
        storage = FakeStorage(fail_export=True)
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "video.mp4"
            source.write_bytes(b"video")
            with self.assertRaisesRegex(RuntimeError, "export failed"):
                mega.make_link(source, 7, storage=storage)
        self.assertEqual(len(storage.deleted), 1)
        self.assertTrue(mega.REMOTE_RE.fullmatch(storage.deleted[0]))

    def test_delete_if_present_deleted_missing_and_rejects_other_paths(self):
        filename = "dl7-12345678.mp4"
        storage = FakeStorage(names={filename})
        remote = "/Rubika-Agent/tmp-links/" + filename
        self.assertEqual(mega.delete_if_present(remote, storage=storage), "deleted")
        self.assertEqual(storage.deleted, [remote])
        self.assertEqual(mega.delete_if_present(remote, storage=storage), "missing")
        for bad in (
            "/Rubika-Agent/staging/" + filename,
            "/Rubika-Agent/tmp-links/../" + filename,
            "/other/tmp-links/" + filename,
        ):
            with self.subTest(path=bad), self.assertRaises(ValueError):
                mega.delete_if_present(bad, storage=storage)


    def test_login_uses_only_the_download_account_never_the_vault_account(self):
        runner = mock.Mock(return_value=subprocess.CompletedProcess([], 0, "", ""))
        vault_only = {"MEGA_EMAIL": "vault@example.test", "MEGA_PASSWORD": "vault-secret"}
        self.assertFalse(mega.login(vault_only, runner=runner))
        runner.assert_not_called()
        both = {**vault_only, "MEGA_DL_EMAIL": "dl@example.test", "MEGA_DL_PASSWORD": "dl-secret"}
        self.assertTrue(mega.login(both, runner=runner))
        self.assertEqual(runner.call_args_list[0].args[0], ["mega-login", "dl@example.test", "dl-secret"])

    def test_download_workflows_pass_only_the_download_account_secrets(self):
        root = Path(__file__).resolve().parents[1]
        for name in ("media-download.yml", "dl-link-cleanup.yml"):
            with self.subTest(workflow=name):
                text = (root / ".github" / "workflows" / name).read_text(encoding="utf-8")
                self.assertIn("MEGA_DL_EMAIL: ${{ secrets.MEGA_DL_EMAIL }}", text)
                self.assertIn("MEGA_DL_PASSWORD: ${{ secrets.MEGA_DL_PASSWORD }}", text)
                self.assertNotIn("secrets.MEGA_EMAIL", text)
                self.assertNotIn("secrets.MEGA_PASSWORD", text)


    def test_ensure_folders_creates_the_temp_directory_with_mkdir_p(self):
        results = iter([1, 0, 0])
        calls = []

        def runner(args, **kwargs):
            calls.append(args)
            return subprocess.CompletedProcess(args, next(results), "", "")

        self.assertTrue(mega.ensure_folders(runner=runner))
        self.assertEqual(calls, [
            ["mega-ls", "/Rubika-Agent/tmp-links"],
            ["mega-mkdir", "-p", "/Rubika-Agent/tmp-links"],
            ["mega-ls", "/Rubika-Agent/tmp-links"],
        ])

    def test_ensure_folders_skips_mkdir_when_the_directory_exists(self):
        runner = mock.Mock(return_value=subprocess.CompletedProcess([], 0, "", ""))
        self.assertTrue(mega.ensure_folders(runner=runner))
        self.assertEqual([c.args[0] for c in runner.call_args_list], [["mega-ls", "/Rubika-Agent/tmp-links"]])

    def test_ensure_folders_returns_false_when_the_directory_cannot_be_created(self):
        failing = mock.Mock(return_value=subprocess.CompletedProcess([], 1, "", "failed"))
        self.assertFalse(mega.ensure_folders(runner=failing))
        broken = mock.Mock(side_effect=OSError("boom"))
        self.assertFalse(mega.ensure_folders(runner=broken))


if __name__ == "__main__":
    unittest.main()
