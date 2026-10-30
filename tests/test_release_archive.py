import hashlib
import json
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path

from tools.build_release import ReleaseError, _check_path, build_release


class ReleaseArchiveTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "repo"
        self.root.mkdir()
        self.git("init", "-q")
        for name in ("main.py", "requirements.txt", "config.example.json", "account.example.json"):
            (self.root / name).write_text("fixture\n", encoding="utf-8")
        self.commit()

    def git(self, *args):
        return subprocess.check_output(["git", "-c", f"safe.directory={self.root.as_posix()}",
            "-c", "user.name=Release Test", "-c", "user.email=release-test@example.invalid",
            "-c", "commit.gpgsign=false", "-C", str(self.root), *args], stderr=subprocess.PIPE)

    def commit(self):
        self.git("add", ".")
        self.git("commit", "-qm", "fixture")

    def build(self, suffix="one", **kwargs):
        return build_release(self.root, kwargs.get("revision", "HEAD"), kwargs.get("version", "v2.1.0-rc.1"),
                             Path(self.temp.name) / suffix)

    def test_archive_uses_committed_bytes_and_valid_manifest(self):
        (self.root / "main.py").write_text("uncommitted code", encoding="utf-8")
        (self.root / "account.json").write_text("local credential", encoding="utf-8")
        result = self.build()
        prefix = "Nyar-QQbot-v2.1.0-rc.1/"
        with zipfile.ZipFile(result["archive"]) as archive:
            manifest = json.loads(archive.read(prefix + "RELEASE-MANIFEST.json"))
            self.assertEqual(archive.read(prefix + "main.py").strip(), b"fixture")
            self.assertNotIn(prefix + "account.json", archive.namelist())
            self.assertEqual(manifest["commit"], self.git("rev-parse", "HEAD").decode().strip())
            for name, digest in manifest["files"].items():
                self.assertEqual(hashlib.sha256(archive.read(prefix + name)).hexdigest(), digest)
        self.assertEqual(hashlib.sha256(Path(result["archive"]).read_bytes()).hexdigest(), result["sha256"])

    def test_repeated_build_is_deterministic_and_cannot_overwrite(self):
        self.assertEqual(self.build()["sha256"], self.build("two")["sha256"])
        with self.assertRaises(ReleaseError):
            self.build()

    def test_accidentally_tracked_runtime_data_blocks_build(self):
        (self.root / "data").mkdir()
        (self.root / "data" / "messages.json").write_text("private", encoding="utf-8")
        self.commit()
        with self.assertRaises(ReleaseError):
            self.build()
        self.assertFalse((Path(self.temp.name) / "one").exists())

    def test_paths_reject_secrets_traversal_and_allow_examples(self):
        for name in ("config.json", "data/x.json", "a/.env", "x/key.pem", "../main.py", "C:/main.py", "asset/picture/x.png", ".venv313/Scripts/python.exe"):
            with self.subTest(name=name), self.assertRaises(ReleaseError):
                _check_path(name)
        for name in ("config.example.json", "data/.gitkeep", "asset/picture/.gitkeep", "tests/fixtures/request.json"):
            _check_path(name)

    def test_invalid_version_or_ref_cannot_create_package(self):
        for arguments in ({"version": "../../bad"}, {"revision": "--help"}, {"revision": "missing-ref"}):
            with self.subTest(arguments=arguments), self.assertRaises(ReleaseError):
                self.build(**arguments)

    def test_missing_entrypoint_blocks_build(self):
        self.git("rm", "main.py")
        self.commit()
        with self.assertRaises(ReleaseError):
            self.build()

    def test_retired_components_in_commit_block_lightweight_release(self):
        for name in (
            'services/dsh_gateway/__init__.py', 'nyar_bot/ai/runtime.py',
            'requirements-dsh.txt', 'requirements-rag.txt',
            'tools/run_dsh_stack.py', 'tools/run_with_local_llama.py',
            'nyar_bot/commands/ai.py', 'nyar_bot/commands/rag.py',
        ):
            with self.subTest(name=name):
                path = self.root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text('retired fixture', encoding='utf-8')
                self.commit()
                with self.assertRaisesRegex(ReleaseError, '已退役 AI/DSH'):
                    self.build()
                self.assertFalse((Path(self.temp.name) / 'one').exists())
                path.unlink()

    def test_history_and_independent_launcher_remain_packagable(self):
        for name in ('docs/dsh/phase1-contract.md', 'tools/run_local_model.py'):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('preserved fixture', encoding='utf-8')
        self.commit()
        result = self.build()
        with zipfile.ZipFile(result['archive']) as archive:
            self.assertTrue(any(n.endswith('/docs/dsh/phase1-contract.md') for n in archive.namelist()))
            self.assertTrue(any(n.endswith('/tools/run_local_model.py') for n in archive.namelist()))
