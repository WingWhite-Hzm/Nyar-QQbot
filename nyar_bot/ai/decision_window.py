"""Durable complete-cycle snapshots and separate read/delivery settlement."""
from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

from nyar_bot.ai.reply_decision import decision_snapshot_id
from nyar_bot.ai.reply_window import MAX_BATCH_CHARS, MAX_BATCH_MESSAGES, ReplyWindowStore, WindowBatch
from nyar_bot.core.context import MessageContext


def wire_time(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat()


def split_messages(messages: list[dict]) -> list[list[dict]]:
    groups, current, chars = [], [], 0
    for message in messages:
        length = len(message["text"])
        if length > MAX_BATCH_CHARS:
            raise ValueError("single message exceeds reading budget")
        if current and (len(current) >= MAX_BATCH_MESSAGES or chars + length > MAX_BATCH_CHARS):
            groups.append(current)
            current, chars = [], 0
        current.append(message)
        chars += length
    if current:
        groups.append(current)
    return groups


@dataclass(frozen=True)
class DecisionCycle:
    batch: WindowBatch
    payload: dict
    request_id: str | None
    result: dict | None
    read_state: str
    delivery_state: str


class DecisionWindowStore(ReplyWindowStore):
    def claim_cycle(self, scope: str, *, bot_id: str, revision: int, now: float,
                    interval: float, policy_version: str) -> DecisionCycle | None:
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            domain = db.execute("SELECT * FROM window_domains WHERE scope_key=?", (scope,)).fetchone()
            if domain is None or domain["next_check"] > now:
                return None
            if db.execute("SELECT 1 FROM window_batches WHERE scope_key=? AND status='running'", (scope,)).fetchone():
                return None
            db.execute("UPDATE window_domains SET next_check=? WHERE scope_key=?", (now + interval, scope))
            db.execute("UPDATE window_messages SET status='cancelled' WHERE scope_key=? AND status='pending' AND revision!=?",
                       (scope, revision))
            db.execute("UPDATE window_messages SET status='expired' WHERE scope_key=? AND status='pending' AND expires_at<=?",
                       (scope, now))
            rows = db.execute("SELECT * FROM window_messages WHERE scope_key=? AND status='pending' ORDER BY sequence",
                              (scope,)).fetchall()
            if not rows or any(r["urgent"] for r in rows):
                return None
            messages = [self._message(row) for row in rows]
            context = MessageContext(**json.loads(rows[-1]["context_json"]))
            wire_scope = {"kind": context.chat_type, "scope_id": context.group_id or context.chat_id
                          if context.is_group_chat() else context.private_id or context.user_id or context.chat_id}
            history = self._history(db, scope, bot_id, revision, rows[0]["sequence"], wire_scope)
            cycle_id = f"cycle_{uuid.uuid4().hex}"
            groups = split_messages(messages)
            anchor = messages[-1]
            payload = {
                "bot_id": bot_id, "event_id": cycle_id, "idempotency_key": f"decision:{cycle_id}",
                "scope": wire_scope, "sender": anchor["sender"], "source_message_id": anchor["message_id"],
                "occurred_at": anchor["occurred_at"], "deadline_at": wire_time(min(r["expires_at"] for r in rows)),
                "trigger": "window_batch", "batch_id": cycle_id, "text": anchor["text"],
                "window_messages": groups[-1], "read_segments": [{"messages": g} for g in groups[:-1]],
                "history": history,
                "decision_options": {"capability": "context_decision_v1",
                    "cycle": {"bot_id": bot_id, "scope": wire_scope, "cycle_id": cycle_id,
                        "snapshot_id": decision_snapshot_id(bot_id=bot_id, scope=wire_scope,
                            state_revision=revision, messages=messages, history=history or None),
                        "state_revision": revision, "message_count": len(messages)},
                    "policy": {"policy_version": policy_version, "prompt_version": "decision_prompt_v2"}},
            }
            db.execute("INSERT INTO window_batches VALUES (?, ?, 'running', NULL, ?, ?, '')", (cycle_id, scope, now, now))
            db.executemany("UPDATE window_messages SET status='claimed', batch_id=? WHERE sequence=?",
                           [(cycle_id, r["sequence"]) for r in rows])
            db.execute("""INSERT INTO window_decision_cycles
                (cycle_id, bot_id, scope_key, revision, payload_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (cycle_id, bot_id, scope, revision, json.dumps(payload, ensure_ascii=False), now, now))
        return self.get_cycle(cycle_id)

    @staticmethod
    def _message(row) -> dict:
        context = MessageContext(**json.loads(row["context_json"]))
        return {"message_id": context.message_id,
                "sender": {"sender_id": context.user_id or context.private_id or context.chat_id,
                           "display_name": row["display_name"] or None},
                "occurred_at": wire_time(row["occurred_at"]), "text": context.clean_content}

    def _history(self, db, scope, bot_id, revision, before_sequence, wire_scope) -> list[dict]:
        users = db.execute("""SELECT * FROM window_messages WHERE scope_key=? AND revision=?
            AND sequence<? ORDER BY sequence DESC LIMIT 40""", (scope, revision, before_sequence)).fetchall()
        entries = []
        for row in users:
            message = self._message(row)
            entries.append({"scope": wire_scope, "role": "user", "sender_id": message["sender"]["sender_id"],
                            "text": message["text"], "occurred_at": message["occurred_at"]})
        for row in db.execute("""SELECT * FROM window_sent_replies WHERE bot_id=? AND scope_key=? AND revision=?
            ORDER BY sent_at DESC LIMIT 40""", (bot_id, scope, revision)):
            entries.append({"scope": wire_scope, "role": "assistant", "sender_id": bot_id,
                            "text": row["text"], "occurred_at": wire_time(row["sent_at"])})
        selected, chars = [], 0
        for entry in sorted(entries, key=lambda e: e["occurred_at"], reverse=True):
            if len(selected) == 40 or chars + len(entry["text"]) > 12000:
                break
            selected.append(entry)
            chars += len(entry["text"])
        return list(reversed(selected))

    def get_cycle(self, cycle_id: str) -> DecisionCycle:
        with self._connection() as db:
            row = db.execute("SELECT * FROM window_decision_cycles WHERE cycle_id=?", (cycle_id,)).fetchone()
            anchor = db.execute("SELECT context_json FROM window_messages WHERE batch_id=? ORDER BY sequence DESC LIMIT 1",
                                (cycle_id,)).fetchone()
        if row is None or anchor is None:
            raise ValueError("decision cycle is missing")
        data = json.loads(row["payload_json"])
        messages = [m for s in data["read_segments"] for m in s["messages"]] + data["window_messages"]
        cycle = data["decision_options"]["cycle"]
        if (cycle["cycle_id"] != cycle_id or cycle["bot_id"] != row["bot_id"]
                or cycle["state_revision"] != row["revision"] or cycle["message_count"] != len(messages)
                or cycle["snapshot_id"] != decision_snapshot_id(bot_id=row["bot_id"], scope=data["scope"],
                    state_revision=row["revision"], messages=messages, history=data["history"] or None)):
            raise ValueError("decision cycle snapshot is inconsistent")
        batch = WindowBatch(cycle_id, row["scope_key"], row["revision"], MessageContext(**json.loads(anchor[0])),
                            tuple(messages), datetime.fromisoformat(data["deadline_at"]).timestamp(), False)
        return DecisionCycle(batch, data, row["request_id"], json.loads(row["decision_json"]) if row["decision_json"] else None,
                             row["read_state"], row["delivery_state"])

    def active_cycle(self, scope: str) -> DecisionCycle | None:
        with self._connection() as db:
            row = db.execute("""SELECT cycle_id FROM window_decision_cycles WHERE scope_key=?
                AND (read_state='unread' OR delivery_state IN ('pending', 'sending')) ORDER BY created_at LIMIT 1""",
                (scope,)).fetchone()
        return self.get_cycle(row[0]) if row else None

    def bind_request(self, cycle_id: str, request_id: str) -> None:
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT request_id FROM window_decision_cycles WHERE cycle_id=?", (cycle_id,)).fetchone()
            if row is None or (row[0] is not None and row[0] != request_id):
                raise ValueError("cycle request identity changed")
            db.execute("UPDATE window_decision_cycles SET request_id=? WHERE cycle_id=?", (request_id, cycle_id))

    def settle_read(self, cycle_id: str, result: dict, *, now: float) -> bool:
        from nyar_bot.ai.dsh_gateway_client import DshGatewayClient, DshGatewayClientConfig
        frozen = self.get_cycle(cycle_id)
        payload = frozen.payload
        options = payload["decision_options"]
        DshGatewayClient(DshGatewayClientConfig(bot_id=payload["bot_id"])).parse_decision_result(
            result, request_id=frozen.request_id, cycle=options["cycle"], policy=options["policy"],
            source_message_id=payload["source_message_id"], deadline_at=datetime.fromisoformat(payload["deadline_at"]))
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM window_decision_cycles WHERE cycle_id=?", (cycle_id,)).fetchone()
            if row is None or row["request_id"] != result["request_id"]:
                raise ValueError("decision result is not bound to cycle")
            encoded = json.dumps(result, ensure_ascii=False, sort_keys=True)
            if row["read_state"] == "read":
                if row["decision_json"] != encoded:
                    raise ValueError("cycle decision changed")
                return True
            if row["read_state"] != "unread":
                return False
            action = result["action"]
            db.execute("""UPDATE window_decision_cycles SET read_state='read', decision_json=?,
                delivery_state=?, updated_at=? WHERE cycle_id=?""", (encoded, "pending" if action else "not_required", now, cycle_id))
            db.execute("UPDATE window_messages SET status='read' WHERE batch_id=?", (cycle_id,))
            db.execute("UPDATE window_batches SET status='read', action_id=?, updated_at=? WHERE batch_id=?",
                       (action["action_id"] if action else None, now, cycle_id))
        return True

    def record_sent(self, *, bot_id: str, scope: str, revision: int, action_id: str, text: str, now: float) -> None:
        if not action_id or not text.strip():
            return
        with self._connection() as db:
            db.execute("INSERT OR IGNORE INTO window_sent_replies VALUES (?, ?, ?, ?, ?, ?)",
                       (action_id, bot_id, scope, revision, text, now))

    def begin_delivery(self, cycle_id: str, *, now: float) -> bool:
        with self._connection() as db:
            return db.execute("""UPDATE window_decision_cycles SET delivery_state='sending', updated_at=?
                WHERE cycle_id=? AND read_state='read' AND delivery_state='pending'""", (now, cycle_id)).rowcount == 1

    def finish_delivery(self, cycle_id: str, status: str, *, now: float) -> None:
        if status not in {"sent", "failed", "expired", "uncertain"}:
            raise ValueError("invalid decision delivery status")
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM window_decision_cycles WHERE cycle_id=?", (cycle_id,)).fetchone()
            if row is None or row["read_state"] != "read" or row["delivery_state"] == "not_required":
                raise ValueError("no decision delivery exists")
            if row["delivery_state"] not in {"pending", "sending", status}:
                raise ValueError("decision delivery already settled")
            db.execute("UPDATE window_decision_cycles SET delivery_state=?, updated_at=? WHERE cycle_id=?", (status, now, cycle_id))
            if status == "sent":
                action = json.loads(row["decision_json"])["action"]
                db.execute("INSERT OR IGNORE INTO window_sent_replies VALUES (?, ?, ?, ?, ?, ?)",
                           (action["action_id"], row["bot_id"], row["scope_key"], row["revision"], action["text"], now))

    def fail_cycle(self, cycle_id: str, *, now: float, reason: str) -> None:
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            updated = db.execute("""UPDATE window_decision_cycles SET read_state='failed', updated_at=?
                WHERE cycle_id=? AND read_state='unread'""", (now, cycle_id))
            if updated.rowcount:
                db.execute("UPDATE window_messages SET status='failed' WHERE batch_id=?", (cycle_id,))
                db.execute("UPDATE window_batches SET status='failed', reason=?, updated_at=? WHERE batch_id=?", (reason, now, cycle_id))

    def cancel_cycles(self, scope: str, *, now: float) -> list[str]:
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute("""SELECT * FROM window_decision_cycles WHERE scope_key=?
                AND (read_state='unread' OR delivery_state IN ('pending', 'sending'))""", (scope,)).fetchall()
            for row in rows:
                if row["read_state"] == "unread":
                    db.execute("UPDATE window_decision_cycles SET read_state='failed', updated_at=? WHERE cycle_id=?", (now, row["cycle_id"]))
                    db.execute("UPDATE window_messages SET status='cancelled' WHERE batch_id=?", (row["cycle_id"],))
                    db.execute("UPDATE window_batches SET status='cancelled', updated_at=? WHERE batch_id=?", (now, row["cycle_id"]))
                else:
                    db.execute("UPDATE window_decision_cycles SET delivery_state=?, updated_at=? WHERE cycle_id=?",
                               ("uncertain" if row["delivery_state"] == "sending" else "failed", now, row["cycle_id"]))
        return [r["request_id"] for r in rows if r["request_id"] and r["read_state"] == "unread"]
