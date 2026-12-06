from __future__ import annotations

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

from . import security


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _later(minutes: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat(timespec="seconds")


def _id() -> str:
    return uuid.uuid4().hex[:12]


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

    def _init(self) -> None:
        with self._db() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS flows (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    goal TEXT NOT NULL,
                    owner TEXT NOT NULL DEFAULT '',
                    payload TEXT NOT NULL,
                    result TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS flow_versions (
                    id TEXT PRIMARY KEY,
                    flow_id TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    result TEXT NOT NULL,
                    note TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    UNIQUE(flow_id, version),
                    FOREIGN KEY(flow_id) REFERENCES flows(id) ON DELETE CASCADE
                );
                CREATE TABLE IF NOT EXISTS ai_runs (
                    id TEXT PRIMARY KEY,
                    flow_id TEXT NOT NULL,
                    capability TEXT NOT NULL,
                    input TEXT NOT NULL,
                    output TEXT NOT NULL,
                    provider TEXT NOT NULL DEFAULT 'local',
                    model TEXT NOT NULL DEFAULT '',
                    latency_ms INTEGER NOT NULL DEFAULT 0,
                    input_tokens INTEGER NOT NULL DEFAULT 0,
                    output_tokens INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY(flow_id) REFERENCES flows(id) ON DELETE CASCADE
                );
                CREATE TABLE IF NOT EXISTS pending_runs (
                    id TEXT PRIMARY KEY,
                    flow_id TEXT NOT NULL,
                    capability TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    messages TEXT NOT NULL,
                    preview TEXT NOT NULL,
                    request_json TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    model TEXT NOT NULL,
                    status TEXT NOT NULL,
                    error TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    started_at TEXT,
                    finished_at TEXT,
                    FOREIGN KEY(flow_id) REFERENCES flows(id) ON DELETE CASCADE
                );
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_flows_updated ON flows(updated_at DESC);
                CREATE INDEX IF NOT EXISTS idx_versions_flow ON flow_versions(flow_id, version DESC);
                CREATE INDEX IF NOT EXISTS idx_runs_flow ON ai_runs(flow_id, created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_pending_flow ON pending_runs(flow_id, created_at DESC);
                """
            )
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
                        from . import domain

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

    def get_settings(self) -> dict[str, Any]:
        defaults: dict[str, Any] = {
            "provider_mode": "local-simulation",
            "model_name": "flow-draft-local",
            "base_url": "",
            "key_hint": "",
            "note": "默认使用本地确定性能力，不调用外部模型。",
            "timeout_seconds": 20,
            "max_output_tokens": 600,
            "daily_run_limit": 20,
            "has_api_key": False,
        }
        with self._db() as conn:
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
            if not api_key and not current.get("has_api_key"):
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
                for key, value in (("api_key_enc", encrypted), ("key_hint", hint)):
                    conn.execute(
                        "INSERT INTO settings (key,value,updated_at) VALUES (?,?,?)"
                        " ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at",
                        (key, json.dumps(value, ensure_ascii=False), now),
                    )
            elif clear_key:
                conn.execute("DELETE FROM settings WHERE key IN ('api_key_enc','key_hint')")
        return self.get_settings()

    def get_api_key(self) -> str:
        with self._db() as conn:
            row = conn.execute("SELECT value FROM settings WHERE key='api_key_enc'").fetchone()
        if not row:
            raise ValueError("还没有保存 BYOK API Key")
        return security.decrypt_secret(json.loads(row["value"]), self.key_path)

    def remote_attempts_today(self) -> int:
        today = datetime.now(timezone.utc).date().isoformat()
        with self._db() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS n FROM pending_runs WHERE provider='byok'"
                " AND status IN ('running','failed','completed') AND substr(created_at,1,10)=?",
                (today,),
            ).fetchone()
        return int(row["n"])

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
    ) -> dict[str, Any]:
        if self.remote_attempts_today() >= daily_limit:
            raise ValueError(f"今日 BYOK 调用预算已用完（上限 {daily_limit} 次）")
        run_id = _id()
        now = _now()
        with self._db() as conn:
            conn.execute(
                "INSERT INTO pending_runs (id,flow_id,capability,payload,messages,preview,request_json,provider,model,status,error,created_at,expires_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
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
                    _later(10),
                ),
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
            if self.remote_attempts_today() >= daily_limit:
                raise ValueError(f"今日 BYOK 调用预算已用完（上限 {daily_limit} 次）")
            conn.execute(
                "UPDATE pending_runs SET status='running', started_at=? WHERE id=? AND status='pending'",
                (now, run_id),
            )
        claimed = self.get_pending(run_id, flow_id)
        if not claimed or claimed["status"] != "running":
            raise ValueError("发送确认未能领取，请刷新后重试")
        return claimed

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
        }
