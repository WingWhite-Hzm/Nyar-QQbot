import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from nyar_bot.prompt_resources import read_prompt, render_prompt
from services.dsh_gateway.decision_contracts import DecisionSubmitRequest
from services.dsh_gateway.decision_prompt import render_decision_execution
from services.dsh_gateway.service import prompt_for
import test_dsh_decisions as decision_tests
import test_dsh_gateway_settings as settings_tests


class PromptResourcesTest(unittest.TestCase):
    def test_bundled_resources_do_not_depend_on_process_working_directory(self):
        with tempfile.TemporaryDirectory() as temporary:
            original = Path.cwd()
            try:
                os.chdir(temporary)
                self.assertIn("Nyar QQBot", read_prompt("dsh_system.md"))
            finally:
                os.chdir(original)
        with self.assertRaises(ValueError):
            read_prompt("../../config.json")

    def test_user_placeholders_are_never_expanded_recursively(self):
        text = render_prompt("dsh_single_message.md", chat_label="群聊", display_name="${text}", text="${persona}")
        self.assertIn("${text}", text)
        self.assertIn("${persona}", text)

    def test_v1_relocation_preserves_exact_effective_prompt(self):
        import json
        request = DecisionSubmitRequest.model_validate(decision_tests.payload())
        execution = render_decision_execution(request, "persona")
        policy = "当前为群聊。克制插话：直接向助手提问、承接助手对话、明确求助或能提供必要帮助时回复。群成员相互聊天、已被充分回答、话题已结束、无须回应或重复内容通常沉默。不要仅因未被点名就忽略明确的求助；也不要把成员间的问题误当成向助手提问。"
        self.assertEqual(execution.system_prompt, "persona\n\n" + read_prompt("dsh_reply_decision_v1.md") + "\n\n当前域策略：\n" + policy)
        self.assertEqual(execution.prompt, "当前周期的全部消息数据（按接收顺序）：\n" + json.dumps(
            [m.model_dump(mode="json") for m in request.window_messages], ensure_ascii=False))

    def test_gateway_file_override_beats_inline_and_fails_if_missing(self):
        f = settings_tests.DshGatewaySettingsTest()
        f.setUp()
        self.addCleanup(f.tearDown)
        (f.root / "persona.md").write_text("文件人格", encoding="utf-8")
        values = {**f.valid_env(), "NYAR_DSH_SYSTEM_PROMPT": "旧行内人格", "NYAR_DSH_SYSTEM_PROMPT_PATH": "persona.md"}
        from services.dsh_gateway.settings import GatewaySettings, GatewaySettingsError
        self.assertEqual(GatewaySettings.from_env(values, project_root=f.root).system_prompt, "文件人格")
        values["NYAR_DSH_SYSTEM_PROMPT_PATH"] = "missing.md"
        with self.assertRaises(GatewaySettingsError):
            GatewaySettings.from_env(values, project_root=f.root)
