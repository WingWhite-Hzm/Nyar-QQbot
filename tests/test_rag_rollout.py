import json
import tempfile
import unittest
from pathlib import Path

from nyar_bot.ai.rag_rollout import (
    RAG_REQUEST_AUTOMATIC,
    RAG_REQUEST_EXPLICIT,
    RAG_REQUEST_PROACTIVE,
    RagShadowLog,
    decide_rag_activation,
)
from nyar_bot.ai.retrieval import RetrievalHit, RetrievalRecord
from nyar_bot.config import AiConfig


class RagRolloutTest(unittest.TestCase):
    def test_activation_modes_form_a_safe_progression(self):
        disabled = decide_rag_activation(
            AiConfig(rag_enabled=False, rag_activation_mode="auto"),
            request_kind=RAG_REQUEST_AUTOMATIC,
        )
        off = decide_rag_activation(
            AiConfig(rag_enabled=True, rag_activation_mode="off"),
            request_kind=RAG_REQUEST_AUTOMATIC,
        )
        shadow = decide_rag_activation(
            AiConfig(rag_enabled=True, rag_activation_mode="shadow"),
            request_kind=RAG_REQUEST_AUTOMATIC,
        )
        explicit_blocked = decide_rag_activation(
            AiConfig(
                rag_enabled=True,
                rag_activation_mode="explicit",
                rag_prompt_chars=1000,
            ),
            request_kind=RAG_REQUEST_AUTOMATIC,
        )
        explicit_allowed = decide_rag_activation(
            AiConfig(
                rag_enabled=True,
                rag_activation_mode="explicit",
                rag_prompt_chars=1000,
            ),
            request_kind=RAG_REQUEST_EXPLICIT,
        )
        automatic = decide_rag_activation(
            AiConfig(
                rag_enabled=True,
                rag_activation_mode="auto",
                rag_prompt_chars=1000,
            ),
            request_kind=RAG_REQUEST_AUTOMATIC,
        )

        self.assertFalse(disabled.retrieve)
        self.assertFalse(off.retrieve)
        self.assertTrue(shadow.retrieve)
        self.assertFalse(shadow.inject)
        self.assertFalse(explicit_blocked.retrieve)
        self.assertTrue(explicit_allowed.inject)
        self.assertTrue(automatic.inject)

    def test_proactive_and_external_api_need_separate_consent(self):
        proactive_blocked = decide_rag_activation(
            AiConfig(
                rag_enabled=True,
                rag_activation_mode="auto",
                rag_prompt_chars=1000,
            ),
            request_kind=RAG_REQUEST_PROACTIVE,
        )
        external_blocked = decide_rag_activation(
            AiConfig(
                backend="api",
                rag_enabled=True,
                rag_activation_mode="auto",
                rag_prompt_chars=1000,
            ),
            request_kind=RAG_REQUEST_AUTOMATIC,
        )
        fully_allowed = decide_rag_activation(
            AiConfig(
                backend="api",
                rag_enabled=True,
                rag_activation_mode="auto",
                rag_prompt_chars=1000,
                rag_proactive_enabled=True,
                rag_allow_external_api=True,
            ),
            request_kind=RAG_REQUEST_PROACTIVE,
        )

        self.assertEqual(proactive_blocked.reason, "proactive_disabled")
        self.assertEqual(external_blocked.reason, "external_api_blocked")
        self.assertTrue(fully_allowed.inject)

    def test_shadow_log_contains_only_hashes_and_scope_kinds(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "shadow.jsonl"
            logger = RagShadowLog(path)
            logger.append(
                query="私密问题原文",
                allowed_scope_keys=("group:secret-group", "group_user:secret:u1"),
                request_kind=RAG_REQUEST_AUTOMATIC,
                retrieval_mode="hybrid",
                hits=(
                    RetrievalHit(
                        RetrievalRecord(
                            "secret-record-id",
                            "knowledge",
                            "group:secret-group",
                            "绝密文件正文",
                            kb_id="private-kb",
                            source_ref="secret/path.md:L1",
                        ),
                        score=1.0,
                    ),
                ),
                latency_ms=12.3456,
            )

            raw = path.read_text(encoding="utf-8")
            payload = json.loads(raw)

        self.assertNotIn("私密问题原文", raw)
        self.assertNotIn("secret-group", raw)
        self.assertNotIn("绝密文件正文", raw)
        self.assertNotIn("secret/path.md", raw)
        self.assertEqual(payload["scope_kinds"], ["group", "group_user"])
        self.assertEqual(payload["hit_count"], 1)
        self.assertEqual(len(payload["query_hash"]), 16)


if __name__ == "__main__":
    unittest.main()
