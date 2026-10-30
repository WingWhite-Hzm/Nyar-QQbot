import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from tools.run_local_model import main


class LocalModelLauncherTest(unittest.TestCase):
    def test_paths_with_spaces_forwarded_without_shell_or_qq_config(self):
        with tempfile.TemporaryDirectory(prefix="model runtime ") as directory:
            root = Path(directory)
            server, model = root / "llama-server.exe", root / "some model.gguf"
            server.touch(); model.touch()
            with patch("tools.run_local_model.subprocess.run", return_value=Mock(returncode=7)) as run:
                result = main(["--server", str(server), "--model", str(model), "--", "--port", "8080"])
            self.assertEqual(result, 7)
            run.assert_called_once_with([str(server), "-m", str(model), "--port", "8080"], cwd=root)

    def test_missing_runtime_fails_without_starting_process(self):
        with patch("tools.run_local_model.subprocess.run") as run:
            with self.assertRaises(SystemExit) as error:
                main(["--server", "missing.exe", "--model", "missing.gguf"])
            self.assertEqual(error.exception.code, 2)
            run.assert_not_called()
