import json
import sqlite3
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app import domain
from app.store import FlowConflictError, Store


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

    def test_pending_binds_flow_and_config_digest(self):
        result = domain.create(payload())
        flow = self.store.save_flow(payload(), result)
        messages = [{"role": "user", "content": "authorized"}]
        pending = self.store.create_pending(
            flow["id"],
            "judge",
            {},
            messages,
            "preview",
            {"model": "synthetic"},
            provider="byok",
            model="synthetic",
            daily_limit=5,
            flow_snapshot=result,
            flow_version=0,
            flow_revision=0,
            flow_digest_value=self.store.flow_digest(result),
            config_digest=self.store.config_digest(),
            config_snapshot=self.store.config_snapshot(),
            send_digest_value=self.store.canonical_digest(messages),
        )
        changed = dict(result)
        changed["goal"] = "预览后修改"
        self.store.update_flow(flow["id"], changed)
        with self.assertRaises(FlowConflictError):
            self.store.claim_pending(pending["id"], flow["id"], 5)
        self.assertEqual(self.store.get_pending(pending["id"], flow["id"])["status"], "failed")

    def test_claim_rejects_config_change(self):
        result = domain.create(payload())
        flow = self.store.save_flow(payload(), result)
        pending = self.store.create_pending(
            flow["id"],
            "judge",
            {},
            [],
            "preview",
            {},
            provider="byok",
            model="synthetic",
            daily_limit=5,
            flow_snapshot=result,
            flow_digest_value=self.store.flow_digest(result),
            config_digest=self.store.config_digest(),
            config_snapshot=self.store.config_snapshot(),
        )
        self.store.save_settings({"provider_mode": "local-simulation", "timeout_seconds": "9"})
        with self.assertRaises(FlowConflictError):
            self.store.claim_pending(pending["id"], flow["id"], 5)
        self.assertEqual(self.store.get_pending(pending["id"], flow["id"])["status"], "failed")

    def test_finalize_conflict_does_not_write_run_or_flow(self):
        result = domain.create(payload())
        flow = self.store.save_flow(payload(), result)
        pending = self.store.create_pending(
            flow["id"],
            "judge",
            {},
            [],
            "preview",
            {},
            provider="byok",
            model="synthetic",
            daily_limit=5,
            flow_snapshot=result,
            flow_digest_value=self.store.flow_digest(result),
            config_digest=self.store.config_digest(),
        )
        claimed = self.store.claim_pending(pending["id"], flow["id"], 5)
        changed = dict(result)
        changed["goal"] = "调用期间修改"
        self.store.update_flow(flow["id"], changed)
        record = self.store.finalize_pending(
            pending["id"],
            flow["id"],
            flow_digest_value=claimed["flow_digest"],
            capability="judge",
            payload={},
            output={"verdict": "review"},
            provider="byok",
            model="synthetic",
        )
        self.assertIsNone(record)
        self.assertEqual(self.store.list_runs(flow["id"]), [])
        self.assertEqual(self.store.get_flow(flow["id"])["result"]["goal"], "调用期间修改")
        self.assertEqual(self.store.get_pending(pending["id"], flow["id"])["status"], "failed")

    def test_fallback_conflict_does_not_overwrite_flow(self):
        result = domain.create(payload())
        flow = self.store.save_flow(payload(), result)
        pending = self.store.create_pending(
            flow["id"],
            "judge",
            {},
            [],
            "preview",
            {},
            provider="byok",
            model="synthetic",
            daily_limit=5,
            flow_snapshot=result,
            flow_digest_value=self.store.flow_digest(result),
            config_digest=self.store.config_digest(),
        )
        claimed = self.store.claim_pending(pending["id"], flow["id"], 5)
        changed = dict(result)
        changed["goal"] = "失败回退期间修改"
        self.store.update_flow(flow["id"], changed)
        wrote = self.store.fail_pending_with_fallback(
            pending["id"],
            flow["id"],
            error="synthetic",
            flow_digest_value=claimed["flow_digest"],
            capability="judge",
            payload={},
            fallback={"verdict": "review"},
        )
        self.assertFalse(wrote)
        self.assertEqual(self.store.list_runs(flow["id"]), [])
        self.assertEqual(self.store.get_flow(flow["id"])["result"]["goal"], "失败回退期间修改")

    def test_config_digest_changes_with_key(self):
        base = {
            "provider_mode": "byok",
            "base_url": "http://127.0.0.1:9/v1",
            "model_name": "synthetic",
            "timeout_seconds": "5",
            "max_output_tokens": "600",
            "daily_run_limit": "5",
        }
        self.store.save_settings({**base, "api_key": "sk-one-1234"})
        first = self.store.config_digest()
        self.store.save_settings({**base, "api_key": "sk-two-5678"})
        self.assertNotEqual(first, self.store.config_digest())

    def test_migration_adds_pending_snapshot_columns(self):
        old = Path(self.tmp.name) / "old.db"
        with sqlite3.connect(old) as conn:
            conn.execute(
                "CREATE TABLE pending_runs (id TEXT PRIMARY KEY, flow_id TEXT, capability TEXT, payload TEXT,"
                " messages TEXT, preview TEXT, request_json TEXT, provider TEXT, model TEXT, status TEXT,"
                " error TEXT, created_at TEXT, expires_at TEXT, started_at TEXT, finished_at TEXT)"
            )
            conn.execute(
                "INSERT INTO pending_runs VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    "legacy-attempt",
                    "flow-1",
                    "judge",
                    "{}",
                    "[]",
                    "preview",
                    "{}",
                    "byok",
                    "synthetic",
                    "completed",
                    "",
                    "2026-12-06T23:59:59+00:00",
                    "2026-12-07T00:09:59+00:00",
                    "2026-12-07T00:01:00+00:00",
                    "2026-12-07T00:01:02+00:00",
                ),
            )
        migrated = Store(old)
        with sqlite3.connect(old) as conn:
            columns = {row[1] for row in conn.execute("PRAGMA table_info(pending_runs)")}
            version = conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0]
            attempted_at = conn.execute(
                "SELECT attempted_at FROM pending_runs WHERE id='legacy-attempt'"
            ).fetchone()[0]
        for column in (
            "flow_version",
            "flow_revision",
            "flow_digest",
            "config_digest",
            "send_digest",
            "flow_snapshot",
            "attempt_no",
            "origin_id",
            "attempted_at",
        ):
            self.assertIn(column, columns)
        self.assertEqual(attempted_at, "2026-12-07T00:01:00+00:00")
        self.assertEqual(version, 4)
        self.assertIsNotNone(migrated)

    def test_budget_uses_actual_claim_day_not_preview_created_at(self):
        flow = self.store.save_flow(payload(), domain.create(payload()))
        pending = self.store.create_pending(
            flow["id"], "judge", {}, [], "preview", {}, provider="byok", model="synthetic", daily_limit=5
        )
        yesterday = (datetime.now(timezone.utc) - timedelta(days=1)).date().isoformat()
        with sqlite3.connect(self.db) as conn:
            conn.execute(
                "UPDATE pending_runs SET created_at=? WHERE id=?",
                (f"{yesterday}T23:59:59+00:00", pending["id"]),
            )
        self.assertEqual(self.store.remote_attempts_today(), 0)
        claimed = self.store.claim_pending(pending["id"], flow["id"], 5)
        self.assertTrue(claimed["attempted_at"])
        self.assertEqual(self.store.remote_attempts_today(), 1)

    def test_cancelled_preview_does_not_consume_budget(self):
        flow = self.store.save_flow(payload(), domain.create(payload()))
        pending = self.store.create_pending(
            flow["id"], "judge", {}, [], "preview", {}, provider="byok", model="synthetic", daily_limit=1
        )
        self.assertTrue(self.store.cancel_pending(pending["id"], flow["id"]))
        self.assertEqual(self.store.remote_attempts_today(), 0)
        self.assertIsNone(self.store.get_pending(pending["id"], flow["id"])["attempted_at"])

    def test_budget_survives_failure_completion_and_recovery(self):
        flow = self.store.save_flow(payload(), domain.create(payload()))
        pending = self.store.create_pending(
            flow["id"], "judge", {}, [], "preview", {}, provider="byok", model="synthetic", daily_limit=5
        )
        self.store.claim_pending(pending["id"], flow["id"], 5)
        self.store.fail_pending(pending["id"], "synthetic failure")
        self.assertEqual(self.store.remote_attempts_today(), 1)

        second = self.store.create_pending(
            flow["id"], "judge", {}, [], "preview", {}, provider="byok", model="synthetic", daily_limit=5
        )
        self.store.claim_pending(second["id"], flow["id"], 5)
        self.store.complete_pending(second["id"])
        self.assertEqual(self.store.remote_attempts_today(), 2)

        with sqlite3.connect(self.db) as conn:
            conn.execute(
                "UPDATE pending_runs SET status='running', started_at='2000-01-01T00:00:00+00:00' WHERE id=?",
                (second["id"],),
            )
        self.assertEqual(self.store.get_pending(second["id"], flow["id"])["status"], "failed")
        self.assertEqual(self.store.remote_attempts_today(), 2)

    def test_same_pending_concurrent_claim_counts_one_attempt(self):
        flow = self.store.save_flow(payload(), domain.create(payload()))
        pending = self.store.create_pending(
            flow["id"], "judge", {}, [], "preview", {}, provider="byok", model="synthetic", daily_limit=5
        )
        barrier = threading.Barrier(2)
        results: list[str] = []

        def worker() -> None:
            barrier.wait()
            try:
                self.store.claim_pending(pending["id"], flow["id"], 5)
                results.append("ok")
            except ValueError as exc:
                results.append(str(exc))

        threads = [threading.Thread(target=worker, daemon=True) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(results.count("ok"), 1)
        self.assertEqual(self.store.remote_attempts_today(), 1)

    def test_different_pending_concurrent_claim_respects_one_budget(self):
        flow = self.store.save_flow(payload(), domain.create(payload()))
        first = self.store.create_pending(
            flow["id"], "judge", {}, [], "preview", {}, provider="byok", model="synthetic", daily_limit=1
        )
        second = self.store.create_pending(
            flow["id"], "judge", {}, [], "preview", {}, provider="byok", model="synthetic", daily_limit=1
        )
        barrier = threading.Barrier(2)
        results: list[str] = []

        def worker(pending_id: str) -> None:
            barrier.wait()
            try:
                self.store.claim_pending(pending_id, flow["id"], 1)
                results.append("ok")
            except ValueError as exc:
                results.append(str(exc))

        threads = [
            threading.Thread(target=worker, args=(first["id"],), daemon=True),
            threading.Thread(target=worker, args=(second["id"],), daemon=True),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(results.count("ok"), 1)
        self.assertTrue(any("预算" in result for result in results if result != "ok"))
        self.assertEqual(self.store.remote_attempts_today(), 1)

    def test_create_continuation_links_attempts_atomically(self):
        result = domain.create(payload())
        flow = self.store.save_flow(payload(), result)
        parent = self.store.create_pending(
            flow["id"],
            "judge",
            {"output": "x"},
            [{"role": "user", "content": "first"}],
            "first preview",
            {"messages_digest": self.store.canonical_digest([{"role": "user", "content": "first"}])},
            provider="byok",
            model="synthetic",
            daily_limit=5,
            flow_snapshot=result,
            flow_digest_value=self.store.flow_digest(result),
            config_digest=self.store.config_digest(),
            config_snapshot=self.store.config_snapshot(),
            send_digest_value=self.store.canonical_digest([{"role": "user", "content": "first"}]),
        )
        self.store.claim_pending(parent["id"], flow["id"], 5)
        second_messages = [
            {"role": "user", "content": "first"},
            {"role": "assistant", "content": "tool"},
            {"role": "user", "content": "full observation"},
        ]
        child = self.store.create_continuation(
            parent["id"],
            flow["id"],
            "judge",
            {"output": "x"},
            second_messages,
            "second preview",
            {"messages_digest": self.store.canonical_digest(second_messages)},
            provider="byok",
            model="synthetic",
            daily_limit=5,
            flow_snapshot=result,
            flow_digest_value=self.store.flow_digest(result),
            config_digest=self.store.config_digest(),
            config_snapshot=self.store.config_snapshot(),
            send_digest_value=self.store.canonical_digest(second_messages),
        )
        self.assertEqual(child["attempt_no"], 2)
        self.assertEqual(child["origin_id"], parent["origin_id"] or parent["id"])
        self.assertEqual(self.store.get_pending(parent["id"], flow["id"])["status"], "completed")
        self.assertEqual(child["messages"], second_messages)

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
