import tempfile
import unittest
from pathlib import Path

from nyar_bot.ai.embedding import (
    FastEmbedEmbeddingProvider,
    FastEmbedSettings,
    clear_fastembed_provider_cache,
    get_fastembed_provider,
)
from nyar_bot.ai.retrieval import RetrievalError
from nyar_bot.config import AiConfig


class _FakeFastEmbedModel:
    def __init__(self):
        self.passage_calls = []
        self.query_calls = []

    def passage_embed(self, texts, *, batch_size):
        self.passage_calls.append((list(texts), batch_size))
        return [(1, 0, 0), (0, 1, 0)]

    def query_embed(self, texts):
        self.query_calls.append(list(texts))
        return [(0, 0, 1)]


class FastEmbedEmbeddingProviderTest(unittest.TestCase):
    def tearDown(self):
        clear_fastembed_provider_cache()

    def test_uses_passage_and_query_channels_with_configured_batch(self):
        model = _FakeFastEmbedModel()
        provider = FastEmbedEmbeddingProvider(
            FastEmbedSettings(dimension=3, batch_size=7)
        )
        provider._model = model

        documents = provider.embed_documents(["正文一", "正文二"])
        query = provider.embed_query("问题")

        self.assertEqual(documents, [(1.0, 0.0, 0.0), (0.0, 1.0, 0.0)])
        self.assertEqual(query, (0.0, 0.0, 1.0))
        self.assertEqual(model.passage_calls, [(["正文一", "正文二"], 7)])
        self.assertEqual(model.query_calls, [["问题"]])

    def test_provider_is_reused_for_the_same_settings(self):
        with tempfile.TemporaryDirectory() as directory:
            config = AiConfig(
                rag_embedding_cache_path=str(Path(directory) / "models")
            )
            first = get_fastembed_provider(config)
            second = get_fastembed_provider(config)

        self.assertIs(first, second)
        self.assertEqual(first.dimension, 512)
        self.assertIn("BAAI/bge-small-zh-v1.5", first.model_fingerprint)

    def test_rejects_empty_input_before_model_loading(self):
        provider = FastEmbedEmbeddingProvider(FastEmbedSettings())

        with self.assertRaisesRegex(RetrievalError, "文本不能为空"):
            provider.embed_documents([""])
        with self.assertRaisesRegex(RetrievalError, "文本不能为空"):
            provider.embed_query("  ")

    def test_validates_declared_dimension_and_batch_settings(self):
        with self.assertRaisesRegex(RetrievalError, "dimension"):
            FastEmbedEmbeddingProvider(FastEmbedSettings(dimension=0))
        with self.assertRaisesRegex(RetrievalError, "batch_size"):
            FastEmbedEmbeddingProvider(FastEmbedSettings(batch_size=0))


if __name__ == "__main__":
    unittest.main()
