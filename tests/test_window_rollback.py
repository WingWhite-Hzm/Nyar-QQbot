import sqlite3
import tempfile
import unittest
from contextlib import closing
from dataclasses import replace
from pathlib import Path

from nyar_bot.ai.reply_window import ReplyWindowStore, validate_window_schema
from nyar_bot.core.context import MessageContext
import test_dsh_deployment as deployment_tests
from tools.check_dsh_deployment import DeploymentCheckError


EXPERIMENTAL_SCHEMA = """
CREATE TABLE window_decision_cycles (
    cycle_id TEXT PRIMARY KEY, bot_id TEXT NOT NULL, scope_key TEXT NOT NULL,
    revision INTEGER NOT NULL, payload_json TEXT NOT NULL, request_id TEXT,
    decision_json TEXT, read_state TEXT NOT NULL DEFAULT 'unread',
    delivery_state TEXT NOT NULL DEFAULT 'not_required', created_at REAL NOT NULL, updated_at REAL NOT NULL
);
CREATE TABLE window_sent_replies (
    action_id TEXT PRIMARY KEY, bot_id TEXT NOT NULL, scope_key TEXT NOT NULL,
    revision INTEGER NOT NULL, text TEXT NOT NULL, sent_at REAL NOT NULL
);
"""


class WindowRollbackTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "windows.sqlite3"
        self.store = ReplyWindowStore(self.path)
        self.message = MessageContext(chat_type="group", event_type="group_message_create",
            chat_id="group-a", group_id="group-a", user_id="user-a", message_id="m1",
            content="pending", clean_content="pending")
        self.store.enqueue(self.message, display_name="fixture", revision=1, urgent=False,
                           now=100, interval=30, lifetime=300)
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript(EXPERIMENTAL_SCHEMA)

    def test_empty_experimental_tables_preserve_pending_messages_and_legacy_delivery(self):
        self.store = ReplyWindowStore(self.path)
        batch = self.store.claim("group:group-a", revision=1, now=130, interval=30)
        self.assertEqual([m["message_id"] for m in batch.messages], ["m1"])
        self.store.finish(batch.batch_id, "sent", now=140)
        self.assertEqual(self.store.counts(), {"sent": 1})
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM window_decision_cycles").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM window_sent_replies").fetchone()[0], 0)

    def test_any_experimental_decision_refuses_rollback_without_changing_data(self):
        for read_state, delivery in (("unread", "not_required"), ("read", "pending"), ("read", "sent")):
            with self.subTest(read_state=read_state, delivery=delivery):
                with closing(sqlite3.connect(self.path)) as db:
                    db.execute("DELETE FROM window_decision_cycles")
                    db.execute("INSERT INTO window_decision_cycles VALUES ('c', 'bot', 'group:group-a', 1, '{}', NULL, NULL, ?, ?, 1, 1)", (read_state, delivery))
                    db.commit()
                    before = list(db.iterdump())
                with self.assertRaisesRegex(ValueError, "matching_backup"):
                    ReplyWindowStore(self.path)
                with closing(sqlite3.connect(self.path)) as db:
                    self.assertEqual(list(db.iterdump()), before)

    def test_sent_history_also_requires_explicit_rollback_and_is_not_erased(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("INSERT INTO window_sent_replies VALUES ('a', 'bot', 'group:group-a', 1, 'sent', 1)")
            db.commit()
        with self.assertRaisesRegex(ValueError, "matching_backup"):
            ReplyWindowStore(self.path)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT text FROM window_sent_replies").fetchone()[0], "sent")

    def test_malformed_or_unrelated_auxiliary_schema_is_rejected(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("ALTER TABLE window_sent_replies ADD COLUMN unexpected TEXT")
            db.commit()
        with self.assertRaisesRegex(ValueError, "schema is incompatible"):
            ReplyWindowStore(self.path)

    def test_schema_check_works_with_query_only_connection(self):
        with closing(sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True)) as db:
            db.execute("PRAGMA query_only=ON")
            validate_window_schema(db)

    def test_preflight_rejects_populated_experimental_tables_before_startup(self):
        fixture = deployment_tests.DshDeploymentCheckTest()
        fixture.setUp()
        self.addCleanup(fixture.tearDown)
        config = replace(fixture.ai_config, window_reply_enabled=True,
                         window_reply_scope_keys=("group:group-a",), window_reply_store_path=str(self.path))
        self.assertIn("window_database_schema=compatible", fixture.validate(ai_config=config).checks)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("INSERT INTO window_sent_replies VALUES ('a', 'bot', 'group:group-a', 1, 'sent', 1)")
            db.commit()
        with self.assertRaisesRegex(DeploymentCheckError, "window_database_incompatible"):
            fixture.validate(ai_config=config)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM window_sent_replies").fetchone()[0], 1)
