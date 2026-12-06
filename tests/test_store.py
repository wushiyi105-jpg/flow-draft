import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from app import domain
from app.store import Store


def payload(title="客户退款审批"):
    return {
        "title": title,
        "goal": "核对订单",
        "owner": "客服运营",
        "refund_ceiling": "3000",
        "nodes": domain.DEFAULT_NODES,
    }


class FlowDraftStoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "app.db"
        self.store = Store(self.db)

    def tearDown(self):
        self.tmp.cleanup()

    def test_save_get_list_and_versions(self):
        result = domain.create(payload())
        flow = self.store.save_flow(payload(), result)
        self.assertEqual(self.store.get_flow(flow["id"])["result"]["title"], "客户退款审批")
        self.assertEqual(len(self.store.list_flows()), 1)
        version = self.store.save_version(flow["id"], 1, result, "首发")
        self.assertEqual(version["version"], 1)
        self.assertEqual(len(self.store.list_versions(flow["id"])), 1)
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.save_version(flow["id"], 1, result, "重复")

    def test_settings_encrypt_key_and_budget(self):
        settings = self.store.save_settings(
            {
                "provider_mode": "byok",
                "base_url": "http://127.0.0.1:9/v1",
                "model_name": "synthetic",
                "api_key": "sk-test-secret-1234",
                "timeout_seconds": "9",
                "max_output_tokens": "600",
                "daily_run_limit": "1",
            }
        )
        self.assertTrue(settings["has_api_key"])
        self.assertEqual(settings["key_hint"], "••••1234")
        self.assertEqual(self.store.get_api_key(), "sk-test-secret-1234")
        raw = self.db.read_bytes()
        self.assertNotIn(b"sk-test-secret-1234", raw)
        self.assertIn(b"v1.", raw)

    def test_pending_claim_complete_and_budget(self):
        flow = self.store.save_flow(payload(), domain.create(payload()))
        pending = self.store.create_pending(
            flow["id"],
            "judge",
            {},
            [{"role": "user", "content": "x"}],
            "preview",
            {"model": "synthetic", "base_url": "http://127.0.0.1:9/v1"},
            provider="byok",
            model="synthetic",
            daily_limit=1,
        )
        claimed = self.store.claim_pending(pending["id"], flow["id"], 1)
        self.assertEqual(claimed["status"], "running")
        with self.assertRaisesRegex(ValueError, "不能重复确认"):
            self.store.claim_pending(pending["id"], flow["id"], 1)
        self.store.complete_pending(pending["id"])
        self.assertEqual(self.store.get_pending(pending["id"], flow["id"])["status"], "completed")
        with self.assertRaisesRegex(ValueError, "预算"):
            self.store.create_pending(
                flow["id"],
                "judge",
                {},
                [],
                "preview",
                {},
                provider="byok",
                model="synthetic",
                daily_limit=1,
            )

    def test_cancel_and_expiry(self):
        flow = self.store.save_flow(payload(), domain.create(payload()))
        pending = self.store.create_pending(
            flow["id"], "judge", {}, [], "preview", {}, provider="byok", model="synthetic", daily_limit=5
        )
        self.assertTrue(self.store.cancel_pending(pending["id"], flow["id"]))
        self.assertFalse(self.store.cancel_pending(pending["id"], flow["id"]))
        pending2 = self.store.create_pending(
            flow["id"], "judge", {}, [], "preview", {}, provider="byok", model="synthetic", daily_limit=5
        )
        with sqlite3.connect(self.db) as conn:
            conn.execute("UPDATE pending_runs SET expires_at='2000-01-01T00:00:00+00:00' WHERE id=?", (pending2["id"],))
        self.assertEqual(self.store.get_pending(pending2["id"], flow["id"])["status"], "expired")

    def test_legacy_records_migrate_to_flows(self):
        legacy = Store(Path(self.tmp.name) / "legacy.db")
        payload_data = {"title": "旧流程", "goal": "旧目标", "steps": "a\nb | a"}
        result = {"title": "旧流程", "goal": "旧目标", "version": 1, "status": "draft", "summary": "旧"}
        with sqlite3.connect(legacy.path) as conn:
            conn.execute(
                "CREATE TABLE records (id TEXT PRIMARY KEY, kind TEXT, payload TEXT, result TEXT, created_at TEXT)"
            )
            conn.execute(
                "INSERT INTO records VALUES (?,?,?,?,?)",
                ("abc123def456", "workflow_draft", json.dumps(payload_data), json.dumps(result), "2026-01-01"),
            )
        migrated = Store(legacy.path)
        flows = migrated.list_flows()
        self.assertEqual(flows[0]["result"]["title"], "旧流程")
        self.assertEqual(flows[0]["result"]["nodes"][1]["kind"], "end")


if __name__ == "__main__":
    unittest.main()
