from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .. import domain, migrations, security


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _later(minutes: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat(timespec="seconds")


def _id() -> str:
    return uuid.uuid4().hex[:12]


class FlowConflictError(ValueError):
    """The authorized flow or configuration changed before the pending run could finish."""


class Store:
    def __init__(self, path: str | Path | None = None):
        self.path = Path(path or os.environ.get("APP_DB", "data/app.db"))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.key_path = self.path.parent / ".byok.key"
        self._init()

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    @contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        conn = self._conn()
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    @staticmethod
    def _ensure_column(conn: sqlite3.Connection, table: str, column: str, definition: str) -> None:
        columns = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        if column not in columns:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")

    @staticmethod
    def canonical_digest(value: Any) -> str:
        canonical = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    @classmethod
    def flow_digest(cls, result: dict[str, Any]) -> str:
        return cls.canonical_digest(result)

    def _init(self) -> None:
        with self._db() as conn:
            migrations.migrate(conn)
            legacy = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='records'"
            ).fetchone()
            if legacy:
                for row in conn.execute("SELECT * FROM records WHERE kind='workflow_draft'").fetchall():
                    exists = conn.execute("SELECT 1 FROM flows WHERE id=?", (row["id"],)).fetchone()
                    if exists:
                        continue
                    payload = json.loads(row["payload"])
                    old = json.loads(row["result"])
                    try:
                        from .. import domain

                        result = domain.create(
                            payload,
                            version=int(old.get("version", 0)),
                            status=old.get("status", "draft"),
                        )
                    except (ValueError, TypeError):
                        continue
                    conn.execute(
                        "INSERT INTO flows (id,title,goal,owner,payload,result,created_at,updated_at)"
                        " VALUES (?,?,?,?,?,?,?,?)",
                        (
                            row["id"],
                            result["title"],
                            result["goal"],
                            result.get("owner", ""),
                            row["payload"],
                            json.dumps(result, ensure_ascii=False),
                            row["created_at"],
                            row["created_at"],
                        ),
                    )

    def save_flow(self, payload: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
        fid = _id()
        now = _now()
        with self._db() as conn:
            conn.execute(
                "INSERT INTO flows (id,title,goal,owner,payload,result,created_at,updated_at)"
                " VALUES (?,?,?,?,?,?,?,?)",
                (
                    fid,
                    result["title"],
                    result["goal"],
                    result.get("owner", ""),
                    json.dumps(payload, ensure_ascii=False),
                    json.dumps(result, ensure_ascii=False),
                    now,
                    now,
                ),
            )
        return self.get_flow(fid)  # type: ignore[return-value]

    def update_flow(self, fid: str, result: dict[str, Any]) -> dict[str, Any]:
        with self._db() as conn:
            conn.execute(
                "UPDATE flows SET title=?,goal=?,owner=?,result=?,updated_at=? WHERE id=?",
                (
                    result["title"],
                    result["goal"],
                    result.get("owner", ""),
                    json.dumps(result, ensure_ascii=False),
                    _now(),
                    fid,
                ),
            )
        return self.get_flow(fid)  # type: ignore[return-value]

    def get_flow(self, fid: str) -> dict[str, Any] | None:
        with self._db() as conn:
            row = conn.execute("SELECT * FROM flows WHERE id=?", (fid,)).fetchone()
        return self._flow(row) if row else None

    def list_flows(self) -> list[dict[str, Any]]:
        with self._db() as conn:
            rows = conn.execute("SELECT * FROM flows ORDER BY updated_at DESC, rowid DESC").fetchall()
        return [self._flow(row) for row in rows]

    def save_version(
        self, flow_id: str, version: int, result: dict[str, Any], note: str = ""
    ) -> dict[str, Any]:
        vid = _id()
        with self._db() as conn:
            conn.execute(
                "INSERT INTO flow_versions (id,flow_id,version,result,note,created_at)"
                " VALUES (?,?,?,?,?,?)",
                (vid, flow_id, version, json.dumps(result, ensure_ascii=False), note[:500], _now()),
            )
        return self.get_version(vid)  # type: ignore[return-value]

    def publish_flow(
        self,
        fid: str,
        expected_result: dict[str, Any],
        expected_judgment: dict[str, Any],
        result: dict[str, Any],
        note: str = "",
    ) -> dict[str, Any]:
        """Atomically recheck the confirmed snapshot, publish the flow and snapshot a version.

        The HTTP layer may read the flow and its latest model judgment before the
        user confirms.  Both can change in the meantime because the server is
        threaded.  This method takes an immediate write lock, re-reads the flow,
        re-derives the latest judgment from ``ai_runs`` and only then updates the
        flow and inserts the version row in the same transaction.  A revision,
        evidence change, new judgment, duplicate publish or interrupted write
        therefore either rolls back completely or is rejected as a conflict.
        """
        expected_core = domain.core_digest(expected_result)
        expected_version = int(expected_result.get("version", 0))
        expected_revision = int(expected_result.get("revision", 0))
        expected_status = str(expected_result.get("status", ""))
        expected_run_id = str(expected_judgment.get("run_id", ""))
        expected_verdict = str(expected_judgment.get("verdict", ""))
        new_version = int(result.get("version", 0))

        with self._db() as conn:
            # Acquire a database write lock before the reads so no other request
            # can commit a revision, evidence or judgment between the checks and
            # the two writes below.
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT result FROM flows WHERE id=?", (fid,)).fetchone()
            if not row:
                raise ValueError("流程不存在")
            current = json.loads(row["result"])
            current_core = domain.core_digest(current)
            current_version = int(current.get("version", 0))
            current_revision = int(current.get("revision", 0))
            if (
                current_core != expected_core
                or current_version != expected_version
                or current_revision != expected_revision
                or str(current.get("status", "")) != expected_status
            ):
                raise FlowConflictError("流程在确认后已被修订或发布，请刷新后重新演练并判断")

            latest = self._latest_model_judgment_tx(conn, fid, current_core, current_version, current_revision)
            if not latest:
                raise FlowConflictError("发布时找不到当前流程的正式模型判断，请重新判断")
            if not expected_run_id or latest["run_id"] != expected_run_id:
                raise FlowConflictError("模型判断在确认后已变化，请刷新后重新确认")
            if latest["verdict"] != expected_verdict:
                raise FlowConflictError("模型判断结论在确认后已变化，请刷新后重新确认")
            if latest["request_digest"] != str(expected_judgment.get("request_digest", "")):
                raise FlowConflictError("模型判断请求绑定在确认后已变化，请刷新后重新确认")

            if (
                str(result.get("status", "")) != "published"
                or int(result.get("revision", -1)) != 0
                or new_version != current_version + 1
            ):
                raise FlowConflictError("发布结果与当前流程版本不一致，请重新演练并发布")
            gate = result.get("publication_gate") or {}
            if (
                str(gate.get("run_id", "")) != latest["run_id"]
                or str(gate.get("core_digest", "")) != current_core
                or str(gate.get("request_digest", "")) != latest["request_digest"]
            ):
                raise FlowConflictError("发布门禁未绑定当前模型判断，请重新确认")

            try:
                cur = conn.execute(
                    "UPDATE flows SET title=?,goal=?,owner=?,result=?,updated_at=? WHERE id=?",
                    (
                        result["title"],
                        result["goal"],
                        result.get("owner", ""),
                        json.dumps(result, ensure_ascii=False),
                        _now(),
                        fid,
                    ),
                )
                if cur.rowcount != 1:
                    raise FlowConflictError("发布目标已不存在")
                conn.execute(
                    "INSERT INTO flow_versions (id,flow_id,version,result,note,created_at)"
                    " VALUES (?,?,?,?,?,?)",
                    (
                        _id(),
                        fid,
                        new_version,
                        json.dumps(result, ensure_ascii=False),
                        note[:500],
                        _now(),
                    ),
                )
            except sqlite3.IntegrityError as exc:
                if "UNIQUE constraint failed" in str(exc):
                    raise FlowConflictError("该版本已被并发发布，请刷新查看最新版本") from exc
                raise
        return result

    def _latest_model_judgment_tx(
        self,
        conn: sqlite3.Connection,
        flow_id: str,
        core_digest: str,
        version: int,
        revision: int,
    ) -> dict[str, Any] | None:
        rows = conn.execute(
            "SELECT id,output,model,created_at FROM ai_runs"
            " WHERE flow_id=? AND capability='judge' AND provider='byok'"
            " ORDER BY created_at DESC, rowid DESC LIMIT 100",
            (flow_id,),
        ).fetchall()
        for row in rows:
            output = json.loads(row["output"] or "{}")
            meta = output.get("_meta") or {}
            if (
                str(meta.get("core_digest", "")) == core_digest
                and int(meta.get("version", -1)) == version
                and int(meta.get("revision", -1)) == revision
            ):
                return {
                    "verdict": str(output.get("verdict", "")),
                    "reason": str(output.get("reason", "")),
                    "model": str(row["model"] or ""),
                    "run_id": str(row["id"]),
                    "request_digest": str(meta.get("request_digest", "")),
                }
        return None

    def get_version(self, vid: str) -> dict[str, Any] | None:
        with self._db() as conn:
            row = conn.execute("SELECT * FROM flow_versions WHERE id=?", (vid,)).fetchone()
        return self._version(row) if row else None

    def list_versions(self, flow_id: str) -> list[dict[str, Any]]:
        with self._db() as conn:
            rows = conn.execute(
                "SELECT * FROM flow_versions WHERE flow_id=? ORDER BY version DESC", (flow_id,)
            ).fetchall()
        return [self._version(row) for row in rows]

    def save_run(
        self,
        flow_id: str,
        capability: str,
        payload: dict[str, Any],
        output: dict[str, Any],
        *,
        provider: str = "local",
        model: str = "",
        latency_ms: int = 0,
        input_tokens: int = 0,
        output_tokens: int = 0,
    ) -> dict[str, Any]:
        rid = _id()
        with self._db() as conn:
            conn.execute(
                "INSERT INTO ai_runs (id,flow_id,capability,input,output,provider,model,latency_ms,input_tokens,output_tokens,created_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (
                    rid,
                    flow_id,
                    capability,
                    json.dumps(payload, ensure_ascii=False),
                    json.dumps(output, ensure_ascii=False),
                    provider,
                    model,
                    max(0, int(latency_ms)),
                    max(0, int(input_tokens)),
                    max(0, int(output_tokens)),
                    _now(),
                ),
            )
        return self.get_run(rid)  # type: ignore[return-value]

    def get_run(self, rid: str) -> dict[str, Any] | None:
        with self._db() as conn:
            row = conn.execute("SELECT * FROM ai_runs WHERE id=?", (rid,)).fetchone()
        return self._run(row) if row else None

    def list_runs(self, flow_id: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
        with self._db() as conn:
            if flow_id:
                rows = conn.execute(
                    "SELECT * FROM ai_runs WHERE flow_id=? ORDER BY created_at DESC, rowid DESC LIMIT ?",
                    (flow_id, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM ai_runs ORDER BY created_at DESC, rowid DESC LIMIT ?", (limit,)
                ).fetchall()
        return [self._run(row) for row in rows]

    def _settings_from_conn(self, conn: sqlite3.Connection) -> dict[str, Any]:
        defaults: dict[str, Any] = {
            "provider_mode": "byok",
            "model_name": "",
            "base_url": "",
            "key_hint": "",
            "note": "默认要求配置 BYOK 模型；未配置时模型任务与正式发布不可用，本地规则只作明确标注的草稿。",
            "timeout_seconds": 20,
            "max_output_tokens": 600,
            "daily_run_limit": 20,
            "has_api_key": False,
        }
        rows = conn.execute("SELECT key,value FROM settings").fetchall()
        has_key = False
        for row in rows:
            key = row["key"]
            try:
                value = json.loads(row["value"])
            except json.JSONDecodeError:
                value = row["value"]
            if key == "api_key_enc":
                has_key = True
                continue
            defaults[key] = value
        defaults["has_api_key"] = has_key
        return defaults

    def get_settings(self) -> dict[str, Any]:
        with self._db() as conn:
            return self._settings_from_conn(conn)

    def _key_fingerprint_from_conn(self, conn: sqlite3.Connection) -> str:
        row = conn.execute("SELECT value FROM settings WHERE key='api_key_fingerprint'").fetchone()
        if row:
            try:
                return str(json.loads(row["value"]))
            except json.JSONDecodeError:
                return str(row["value"])
        row = conn.execute("SELECT value FROM settings WHERE key='api_key_enc'").fetchone()
        if not row:
            return ""
        try:
            key = security.decrypt_secret(json.loads(row["value"]), self.key_path)
        except Exception:  # noqa: BLE001 - missing/corrupt key is treated as no fingerprint
            return ""
        return hashlib.sha256(key.encode("utf-8")).hexdigest()

    def key_fingerprint(self) -> str:
        with self._db() as conn:
            return self._key_fingerprint_from_conn(conn)

    def _config_digest_from_conn(self, conn: sqlite3.Connection) -> str:
        settings = self._settings_from_conn(conn)
        payload = {
            "provider_mode": settings.get("provider_mode"),
            "base_url": settings.get("base_url"),
            "model_name": settings.get("model_name"),
            "timeout_seconds": int(settings.get("timeout_seconds", 0)),
            "max_output_tokens": int(settings.get("max_output_tokens", 0)),
            "daily_run_limit": int(settings.get("daily_run_limit", 0)),
            "key_fingerprint": self._key_fingerprint_from_conn(conn),
        }
        return self.canonical_digest(payload)

    def config_digest(self) -> str:
        with self._db() as conn:
            return self._config_digest_from_conn(conn)

    def config_snapshot(self) -> dict[str, Any]:
        settings = self.get_settings()
        return {
            "provider_mode": settings.get("provider_mode"),
            "base_url": settings.get("base_url"),
            "model_name": settings.get("model_name"),
            "timeout_seconds": int(settings.get("timeout_seconds", 0)),
            "max_output_tokens": int(settings.get("max_output_tokens", 0)),
            "daily_run_limit": int(settings.get("daily_run_limit", 0)),
            "key_fingerprint": self.key_fingerprint(),
        }

    @staticmethod
    def _int_setting(values: dict[str, Any], key: str, current: Any, low: int, high: int) -> int:
        try:
            number = int(values.get(key, current))
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{key} 必须是整数") from exc
        if not low <= number <= high:
            raise ValueError(f"{key} 必须在 {low} 到 {high} 之间")
        return number

    def save_settings(self, values: dict[str, Any]) -> dict[str, Any]:
        current = self.get_settings()
        mode = str(values.get("provider_mode", current["provider_mode"])).strip()
        if mode not in {"local-simulation", "byok"}:
            raise ValueError("运行模式只能是本地模拟或 BYOK")
        base_url = str(values.get("base_url", current.get("base_url", ""))).strip()
        model_name = str(values.get("model_name", current.get("model_name", ""))).strip()
        timeout_seconds = self._int_setting(values, "timeout_seconds", current["timeout_seconds"], 1, 60)
        max_output_tokens = self._int_setting(values, "max_output_tokens", current["max_output_tokens"], 64, 4000)
        daily_run_limit = self._int_setting(values, "daily_run_limit", current["daily_run_limit"], 1, 200)
        api_key = str(values.get("api_key", "")).strip()
        clear_key = str(values.get("clear_key", "")).lower() in {"1", "true", "yes", "on"}
        if mode == "byok":
            parsed = urlparse(base_url)
            if parsed.scheme not in {"http", "https"} or not parsed.netloc:
                raise ValueError("BYOK 端点必须是 http:// 或 https:// 地址")
            if not model_name or model_name == "flow-draft-local":
                raise ValueError("BYOK 模式必须填写真实模型名称")
            if not api_key and (clear_key or not current.get("has_api_key")):
                raise ValueError("BYOK 模式必须先保存 API Key")
        normalized: dict[str, Any] = {
            "provider_mode": mode,
            "base_url": base_url,
            "model_name": model_name or ("flow-draft-local" if mode == "local-simulation" else ""),
            "note": str(values.get("note", current.get("note", "")))[:2000],
            "timeout_seconds": timeout_seconds,
            "max_output_tokens": max_output_tokens,
            "daily_run_limit": daily_run_limit,
        }
        now = _now()
        with self._db() as conn:
            for key, value in normalized.items():
                conn.execute(
                    "INSERT INTO settings (key,value,updated_at) VALUES (?,?,?)"
                    " ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at",
                    (key, json.dumps(value, ensure_ascii=False), now),
                )
            if api_key:
                encrypted = security.encrypt_secret(api_key, self.key_path)
                hint = "••••" + api_key[-4:] if len(api_key) >= 8 else "已保存"
                fingerprint = hashlib.sha256(api_key.encode("utf-8")).hexdigest()
                for key, value in (
                    ("api_key_enc", encrypted),
                    ("key_hint", hint),
                    ("api_key_fingerprint", fingerprint),
                ):
                    conn.execute(
                        "INSERT INTO settings (key,value,updated_at) VALUES (?,?,?)"
                        " ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at",
                        (key, json.dumps(value, ensure_ascii=False), now),
                    )
            elif clear_key:
                conn.execute(
                    "DELETE FROM settings WHERE key IN ('api_key_enc','key_hint','api_key_fingerprint')"
                )
        return self.get_settings()

    def get_api_key(self) -> str:
        with self._db() as conn:
            row = conn.execute("SELECT value FROM settings WHERE key='api_key_enc'").fetchone()
        if not row:
            raise ValueError("还没有保存 BYOK API Key")
        return security.decrypt_secret(json.loads(row["value"]), self.key_path)

    def _remote_attempts_today_from_conn(self, conn: sqlite3.Connection) -> int:
        today = datetime.now(timezone.utc).date().isoformat()
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM pending_runs WHERE provider='byok'"
            " AND attempted_at IS NOT NULL AND substr(attempted_at,1,10)=?",
            (today,),
        ).fetchone()
        return int(row["n"])

    def remote_attempts_today(self) -> int:
        with self._db() as conn:
            return self._remote_attempts_today_from_conn(conn)

    def _recover_pending(self) -> None:
        now = datetime.now(timezone.utc)
        expired = now.isoformat(timespec="seconds")
        stale = (now - timedelta(minutes=10)).isoformat(timespec="seconds")
        with self._db() as conn:
            conn.execute(
                "UPDATE pending_runs SET status='expired', finished_at=? WHERE status='pending' AND expires_at<=?",
                (expired, expired),
            )
            conn.execute(
                "UPDATE pending_runs SET status='failed', error='执行中断：超过 10 分钟未完成，可回退本地能力'"
                " , finished_at=? WHERE status='running' AND started_at<=?",
                (expired, stale),
            )

    def _insert_pending(
        self,
        conn: sqlite3.Connection,
        *,
        run_id: str,
        flow_id: str,
        capability: str,
        payload: dict[str, Any],
        messages: list[dict[str, str]],
        preview: str,
        request_json: dict[str, Any],
        provider: str,
        model: str,
        now: str,
        expires_at: str,
        flow_version: int,
        flow_revision: int,
        flow_digest: str,
        config_digest: str,
        send_digest: str,
        flow_snapshot: dict[str, Any],
        config_snapshot: dict[str, Any],
        attempt_no: int,
        origin_id: str,
    ) -> None:
        conn.execute(
            "INSERT INTO pending_runs (id,flow_id,capability,payload,messages,preview,request_json,provider,model,status,error,created_at,expires_at,"
            "flow_version,flow_revision,flow_digest,config_digest,send_digest,flow_snapshot,config_snapshot,attempt_no,origin_id)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                run_id,
                flow_id,
                capability,
                json.dumps(payload, ensure_ascii=False),
                json.dumps(messages, ensure_ascii=False),
                preview,
                json.dumps(request_json, ensure_ascii=False),
                provider,
                model,
                "pending",
                "",
                now,
                expires_at,
                int(flow_version),
                int(flow_revision),
                flow_digest,
                config_digest,
                send_digest,
                json.dumps(flow_snapshot, ensure_ascii=False),
                json.dumps(config_snapshot, ensure_ascii=False),
                max(1, int(attempt_no)),
                origin_id or run_id,
            ),
        )

    def create_pending(
        self,
        flow_id: str,
        capability: str,
        payload: dict[str, Any],
        messages: list[dict[str, str]],
        preview: str,
        request_json: dict[str, Any],
        *,
        provider: str,
        model: str,
        daily_limit: int,
        flow_snapshot: dict[str, Any] | None = None,
        flow_version: int = 0,
        flow_revision: int = 0,
        flow_digest_value: str = "",
        config_digest: str = "",
        config_snapshot: dict[str, Any] | None = None,
        send_digest_value: str = "",
        attempt_no: int = 1,
        origin_id: str = "",
    ) -> dict[str, Any]:
        run_id = _id()
        now = _now()
        send_digest_value = send_digest_value or self.canonical_digest(messages)
        flow_snapshot = flow_snapshot or {}
        config_snapshot = config_snapshot or {}
        with self._db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if self._remote_attempts_today_from_conn(conn) >= daily_limit:
                raise ValueError(f"今日 BYOK 调用预算已用完（上限 {daily_limit} 次）")
            row = conn.execute("SELECT result FROM flows WHERE id=?", (flow_id,)).fetchone()
            if not row:
                raise ValueError("流程不存在")
            current = json.loads(row["result"])
            current_digest = self.flow_digest(current)
            expected = flow_digest_value or (
                self.flow_digest(flow_snapshot) if flow_snapshot else current_digest
            )
            if expected and current_digest != expected:
                raise FlowConflictError("流程在生成预览后已变更，请重新预览")
            self._insert_pending(
                conn,
                run_id=run_id,
                flow_id=flow_id,
                capability=capability,
                payload=payload,
                messages=messages,
                preview=preview,
                request_json=request_json,
                provider=provider,
                model=model,
                now=now,
                expires_at=_later(10),
                flow_version=flow_version,
                flow_revision=flow_revision,
                flow_digest=expected,
                config_digest=config_digest,
                send_digest=send_digest_value,
                flow_snapshot=flow_snapshot,
                config_snapshot=config_snapshot,
                attempt_no=attempt_no,
                origin_id=origin_id,
            )
        return self.get_pending(run_id, flow_id)  # type: ignore[return-value]

    def create_continuation(
        self,
        parent_id: str,
        flow_id: str,
        capability: str,
        payload: dict[str, Any],
        messages: list[dict[str, str]],
        preview: str,
        request_json: dict[str, Any],
        *,
        provider: str,
        model: str,
        daily_limit: int,
        flow_snapshot: dict[str, Any] | None = None,
        flow_version: int = 0,
        flow_revision: int = 0,
        flow_digest_value: str = "",
        config_digest: str = "",
        config_snapshot: dict[str, Any] | None = None,
        send_digest_value: str = "",
    ) -> dict[str, Any]:
        """Atomically close one running request and create the next confirmation.

        The next row carries the exact full message list that will be sent. The
        previous row is only marked completed after the new confirmation exists,
        so a crash cannot silently drop the next human authorization gate.
        """
        run_id = _id()
        now = _now()
        send_digest_value = send_digest_value or self.canonical_digest(messages)
        with self._db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            parent = conn.execute(
                "SELECT * FROM pending_runs WHERE id=? AND flow_id=?", (parent_id, flow_id)
            ).fetchone()
            if not parent or parent["status"] != "running":
                raise ValueError("上一步不在执行状态，不能创建下一次发送确认")

            expected = flow_digest_value or parent["flow_digest"]
            flow_row = conn.execute("SELECT result FROM flows WHERE id=?", (flow_id,)).fetchone()
            current = json.loads(flow_row["result"]) if flow_row else None
            if not current or self.flow_digest(current) != expected:
                conn.execute(
                    "UPDATE pending_runs SET status='failed', error=?, finished_at=? WHERE id=?",
                    ("模型调用期间流程已变更，下一步请求未创建；未写入", now, parent_id),
                )
                conn.commit()
                raise FlowConflictError("模型调用期间流程已变更，下一步请求未创建；未写入")

            if self._remote_attempts_today_from_conn(conn) >= daily_limit:
                conn.execute(
                    "UPDATE pending_runs SET status='failed', error=?, finished_at=? WHERE id=?",
                    (f"今日 BYOK 调用预算已用完（上限 {daily_limit} 次），下一步请求未创建", now, parent_id),
                )
                conn.commit()
                raise ValueError(f"今日 BYOK 调用预算已用完（上限 {daily_limit} 次）")

            flow_snapshot = flow_snapshot or json.loads(parent["flow_snapshot"] or "{}")
            config_snapshot = config_snapshot or json.loads(parent["config_snapshot"] or "{}")
            self._insert_pending(
                conn,
                run_id=run_id,
                flow_id=flow_id,
                capability=capability,
                payload=payload,
                messages=messages,
                preview=preview,
                request_json=request_json,
                provider=provider,
                model=model,
                now=now,
                expires_at=_later(10),
                flow_version=flow_version or int(parent["flow_version"]),
                flow_revision=flow_revision or int(parent["flow_revision"]),
                flow_digest=expected,
                config_digest=config_digest or parent["config_digest"],
                send_digest=send_digest_value,
                flow_snapshot=flow_snapshot,
                config_snapshot=config_snapshot,
                attempt_no=int(parent["attempt_no"]) + 1,
                origin_id=parent["origin_id"] or parent["id"],
            )
            conn.execute(
                "UPDATE pending_runs SET status='completed', error='', finished_at=? WHERE id=? AND status='running'",
                (now, parent_id),
            )
        return self.get_pending(run_id, flow_id)  # type: ignore[return-value]


    def get_pending(self, run_id: str, flow_id: str | None = None) -> dict[str, Any] | None:
        self._recover_pending()
        with self._db() as conn:
            if flow_id:
                row = conn.execute(
                    "SELECT * FROM pending_runs WHERE id=? AND flow_id=?", (run_id, flow_id)
                ).fetchone()
            else:
                row = conn.execute("SELECT * FROM pending_runs WHERE id=?", (run_id,)).fetchone()
        return self._pending(row) if row else None

    def claim_pending(self, run_id: str, flow_id: str, daily_limit: int) -> dict[str, Any]:
        self._recover_pending()
        now = _now()
        with self._db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT * FROM pending_runs WHERE id=? AND flow_id=?", (run_id, flow_id)
            ).fetchone()
            if not row:
                raise ValueError("发送确认不存在")
            if row["status"] != "pending":
                raise ValueError(f"这次发送已是 {row['status']} 状态，不能重复确认")
            if row["expires_at"] <= now:
                raise ValueError("发送确认已过期，请重新发起")
            if self._remote_attempts_today_from_conn(conn) >= daily_limit:
                raise ValueError(f"今日 BYOK 调用预算已用完（上限 {daily_limit} 次）")

            def reject(message: str) -> None:
                conn.execute(
                    "UPDATE pending_runs SET status='failed', error=?, finished_at=? WHERE id=? AND status='pending'",
                    (message[:1200], now, run_id),
                )
                conn.commit()
                raise FlowConflictError(message)

            flow_row = conn.execute("SELECT result FROM flows WHERE id=?", (flow_id,)).fetchone()
            if not flow_row:
                reject("流程不存在，发送确认作废")
            current_flow = json.loads(flow_row["result"])
            current_digest = self.flow_digest(current_flow)
            if row["flow_digest"] and current_digest != row["flow_digest"]:
                reject("流程在预览后已变更，发送确认作废；请重新预览")
            current_config = self._config_digest_from_conn(conn)
            if row["config_digest"] and current_config != row["config_digest"]:
                reject("模型配置或 API Key 在预览后已变更，发送确认作废；请重新预览")
            try:
                sent = json.loads(row["messages"])
                sent_digest = self.canonical_digest(sent)
            except (TypeError, json.JSONDecodeError):
                sent_digest = ""
            if row["send_digest"] and sent_digest != row["send_digest"]:
                reject("发送内容与预览摘要不一致，发送确认作废")
            try:
                request_data = json.loads(row["request_json"])
            except (TypeError, json.JSONDecodeError):
                request_data = {}
            request_digest = str(request_data.get("messages_digest", ""))
            if request_digest and request_digest != sent_digest:
                reject("请求摘要与发送内容不一致，发送确认作废")
            conn.execute(
                "UPDATE pending_runs SET status='running', started_at=?, attempted_at=?"
                " WHERE id=? AND status='pending'",
                (now, now, run_id),
            )
        claimed = self.get_pending(run_id, flow_id)
        if not claimed or claimed["status"] != "running":
            raise ValueError("发送确认未能领取，请刷新后重试")
        return claimed

    def finalize_pending(
        self,
        run_id: str,
        flow_id: str,
        *,
        flow_digest_value: str,
        capability: str,
        payload: dict[str, Any],
        output: dict[str, Any],
        provider: str,
        model: str,
        latency_ms: int = 0,
        input_tokens: int = 0,
        output_tokens: int = 0,
        verification: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        """Write a run and (for observe) evidence only if the authorized flow is unchanged."""
        rid = _id()
        now = _now()
        with self._db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            pending = conn.execute(
                "SELECT * FROM pending_runs WHERE id=? AND flow_id=?", (run_id, flow_id)
            ).fetchone()
            if not pending or pending["status"] != "running":
                raise ValueError("发送确认不在执行状态，不能写入结果")
            expected = flow_digest_value or pending["flow_digest"]
            flow_row = conn.execute("SELECT result FROM flows WHERE id=?", (flow_id,)).fetchone()
            current = json.loads(flow_row["result"]) if flow_row else None
            if not current or self.flow_digest(current) != expected:
                conn.execute(
                    "UPDATE pending_runs SET status='failed', error=?, finished_at=? WHERE id=?",
                    ("模型调用期间流程已变更，结果未写入；请重新观察或修订后再预览", now, run_id),
                )
                conn.commit()
                return None
            conn.execute(
                "INSERT INTO ai_runs (id,flow_id,capability,input,output,provider,model,latency_ms,input_tokens,output_tokens,created_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (
                    rid,
                    flow_id,
                    capability,
                    json.dumps(payload, ensure_ascii=False),
                    json.dumps(output, ensure_ascii=False),
                    provider,
                    model,
                    max(0, int(latency_ms)),
                    max(0, int(input_tokens)),
                    max(0, int(output_tokens)),
                    now,
                ),
            )
            if verification is not None:
                current["verification"] = verification
                conn.execute(
                    "UPDATE flows SET result=?, updated_at=? WHERE id=?",
                    (json.dumps(current, ensure_ascii=False), now, flow_id),
                )
            conn.execute(
                "UPDATE pending_runs SET status='completed', error='', finished_at=? WHERE id=?",
                (now, run_id),
            )
        return self.get_run(rid)

    def fail_pending_with_fallback(
        self,
        run_id: str,
        flow_id: str,
        *,
        error: str,
        flow_digest_value: str,
        capability: str,
        payload: dict[str, Any],
        fallback: dict[str, Any],
        verification: dict[str, Any] | None = None,
    ) -> bool:
        """Mark failure and write a labelled local draft, never formal evidence.

        ``verification`` is accepted for backwards-compatible callers but is
        ignored: a failed model observation must not overwrite authoritative
        evidence with a local parse.
        """
        rid = _id()
        now = _now()
        with self._db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            pending = conn.execute(
                "SELECT * FROM pending_runs WHERE id=? AND flow_id=?", (run_id, flow_id)
            ).fetchone()
            if not pending or pending["status"] != "running":
                raise ValueError("发送确认不在执行状态，不能写入失败回退")
            conn.execute(
                "UPDATE pending_runs SET status='failed', error=?, finished_at=? WHERE id=?",
                (str(error)[:1200], now, run_id),
            )
            expected = flow_digest_value or pending["flow_digest"]
            flow_row = conn.execute("SELECT result FROM flows WHERE id=?", (flow_id,)).fetchone()
            current = json.loads(flow_row["result"]) if flow_row else None
            if not current or self.flow_digest(current) != expected:
                conn.commit()
                return False
            conn.execute(
                "INSERT INTO ai_runs (id,flow_id,capability,input,output,provider,model,latency_ms,input_tokens,output_tokens,created_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (
                    rid,
                    flow_id,
                    capability,
                    json.dumps(payload, ensure_ascii=False),
                    json.dumps(fallback, ensure_ascii=False),
                    "local-draft",
                    "",
                    0,
                    0,
                    0,
                    now,
                ),
            )
            conn.commit()
            return True

    def complete_pending(self, run_id: str) -> None:
        with self._db() as conn:
            conn.execute(
                "UPDATE pending_runs SET status='completed', error='', finished_at=? WHERE id=?",
                (_now(), run_id),
            )

    def fail_pending(self, run_id: str, error: str) -> None:
        with self._db() as conn:
            conn.execute(
                "UPDATE pending_runs SET status='failed', error=?, finished_at=? WHERE id=?",
                (str(error)[:1200], _now(), run_id),
            )

    def cancel_pending(self, run_id: str, flow_id: str) -> bool:
        with self._db() as conn:
            cursor = conn.execute(
                "UPDATE pending_runs SET status='cancelled', finished_at=? WHERE id=? AND flow_id=? AND status='pending'",
                (_now(), run_id, flow_id),
            )
            return cursor.rowcount == 1

    def stats(self) -> dict[str, int]:
        with self._db() as conn:
            flows = conn.execute("SELECT COUNT(*) AS n FROM flows").fetchone()["n"]
            versions = conn.execute("SELECT COUNT(*) AS n FROM flow_versions").fetchone()["n"]
            runs = conn.execute("SELECT COUNT(*) AS n FROM ai_runs").fetchone()["n"]
            published = 0
            high_risk = 0
            nodes = 0
            for row in conn.execute("SELECT result FROM flows").fetchall():
                result = json.loads(row["result"])
                if result.get("status") == "published":
                    published += 1
                if result.get("risk") == "high":
                    high_risk += 1
                nodes += len(result.get("nodes", []))
        return {
            "flows": flows,
            "published": published,
            "versions": versions,
            "runs": runs,
            "nodes": nodes,
            "high_risk": high_risk,
        }

    @staticmethod
    def _flow(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "title": row["title"],
            "goal": row["goal"],
            "owner": row["owner"],
            "payload": json.loads(row["payload"]),
            "result": json.loads(row["result"]),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    @staticmethod
    def _version(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "flow_id": row["flow_id"],
            "version": row["version"],
            "result": json.loads(row["result"]),
            "note": row["note"],
            "created_at": row["created_at"],
        }

    @staticmethod
    def _run(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "flow_id": row["flow_id"],
            "capability": row["capability"],
            "input": json.loads(row["input"]),
            "output": json.loads(row["output"]),
            "provider": row["provider"],
            "model": row["model"],
            "latency_ms": row["latency_ms"],
            "input_tokens": row["input_tokens"],
            "output_tokens": row["output_tokens"],
            "created_at": row["created_at"],
        }

    @staticmethod
    def _pending(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "flow_id": row["flow_id"],
            "capability": row["capability"],
            "payload": json.loads(row["payload"]),
            "messages": json.loads(row["messages"]),
            "preview": row["preview"],
            "request": json.loads(row["request_json"]),
            "provider": row["provider"],
            "model": row["model"],
            "status": row["status"],
            "error": row["error"],
            "created_at": row["created_at"],
            "expires_at": row["expires_at"],
            "started_at": row["started_at"],
            "finished_at": row["finished_at"],
            "attempted_at": row["attempted_at"],
            "flow_version": row["flow_version"],
            "flow_revision": row["flow_revision"],
            "flow_digest": row["flow_digest"],
            "config_digest": row["config_digest"],
            "send_digest": row["send_digest"],
            "flow_snapshot": json.loads(row["flow_snapshot"]),
            "config_snapshot": json.loads(row["config_snapshot"]),
            "attempt_no": int(row["attempt_no"]),
            "origin_id": row["origin_id"],
        }
