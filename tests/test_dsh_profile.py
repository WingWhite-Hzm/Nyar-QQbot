import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tools.check_dsh_profile import (
    FORBIDDEN_ACTIVE_ROWS,
    REQUIRED_ACTIVE_ROWS,
    RETIRED_FORBIDDEN_ROWS,
    EXPECTED_VERSION,
    main,
    validate_expanded_profile,
)


class DshProfileTest(unittest.TestCase):
    @staticmethod
    def safe_config():
        rows = [
            f"- id: {name}\n  disabled: true" for name in sorted(FORBIDDEN_ACTIVE_ROWS)
        ]
        rows += [
            f"- id: {name}" for name in sorted(REQUIRED_ACTIVE_ROWS - {"system-prompt"})
        ]
        rows += [
            "- id: system-prompt\n  config:\n    personaSuffix: ''\n"
            "    personaPrefix: DSH_SYSTEM_PROMPT",
            "- id: sandbox-policy\n  config:\n    mode: read-only",
        ]
        return "\n".join(rows)

    def test_updated_safe_profile_is_accepted_with_retired_rows_absent(self):
        validate_expanded_profile(self.safe_config())

    def test_every_forbidden_row_must_be_present_and_disabled(self):
        for row in FORBIDDEN_ACTIVE_ROWS:
            with self.subTest(row=row):
                text = self.safe_config().replace(f"- id: {row}\n  disabled: true", "")
                with self.assertRaises(RuntimeError):
                    validate_expanded_profile(text)
                with self.assertRaises(RuntimeError):
                    validate_expanded_profile(text + f"\n- id: {row}")

    def test_retired_rows_cannot_reappear_enabled(self):
        for row in RETIRED_FORBIDDEN_ROWS:
            with self.subTest(row=row):
                with self.assertRaises(RuntimeError):
                    validate_expanded_profile(self.safe_config() + f"\n- id: {row}")
                validate_expanded_profile(
                    self.safe_config() + f"\n- id: {row}\n  disabled: true"
                )

    def test_unknown_model_tool_is_rejected(self):
        with self.assertRaises(RuntimeError):
            validate_expanded_profile(self.safe_config() + "\n- id: tool-future")

    def test_external_cli_is_version_checked_before_profile_expansion(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            binary = root / "dsh.cmd"
            binary.touch()
            overlay = root / "safe.patch.yml"
            overlay.touch()
            args = ["--dsh-home", str(root), "--patch", str(overlay), "--dsh-bin", str(binary)]
            with (
                patch("tools.check_dsh_profile.installed_version", return_value=EXPECTED_VERSION),
                patch("tools.check_dsh_profile.resolve_dsh_command", return_value="bundled"),
                patch("tools.check_dsh_profile.subprocess.run") as execute,
            ):
                execute.side_effect = [
                    SimpleNamespace(returncode=0, stdout="0.2.1-rc.2\n"),
                    SimpleNamespace(returncode=0, stdout=self.safe_config()),
                ]
                self.assertEqual(main(args), 0)
                self.assertEqual(execute.call_args_list[0].args[0], [str(binary), "--version"])
                self.assertEqual(execute.call_args_list[1].args[0][0], str(binary))
                execute.reset_mock()
                execute.side_effect = [SimpleNamespace(returncode=0, stdout="0.3.0")]
                with self.assertRaisesRegex(RuntimeError, "version"):
                    main(args)
                self.assertEqual(execute.call_count, 1)
