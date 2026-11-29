"""研究记录的 SQLite 查询索引。

会话 JSONL 仍是唯一事实来源（追加写、按 parentId 取分支，见 sessions.py）；这里把每次运行的摘要、引用来源和
工具调用投影成三张表，用 SQL 做筛选和统计（例如“某家公司研究过几次、花了多少 token、缓存命中率多少”），
这些在逐行 JSONL 上只能整份扫描。索引可随时从 JSONL 重建，写索引失败不影响 JSONL 落盘。
只用标准库 sqlite3，所有查询参数都走占位符绑定。
"""
import logging
from pathlib import Path
import sqlite3
from threading import Lock

logger = logging.getLogger("path_of_market.index")

SCHEMA_VERSION = 1
SCHEMA = """
CREATE TABLE IF NOT EXISTS research_runs (
    task_id           TEXT PRIMARY KEY,           -- 一次运行（研究 / 接续 / 追问）
    session_id        TEXT NOT NULL,              -- 所在会话 JSONL 文件
    parent_task_id    TEXT,                       -- 接续的原任务或追问所属报告
    kind              TEXT NOT NULL DEFAULT 'research',
    target            TEXT,
    question          TEXT,
    as_of_date        TEXT,
    status            TEXT NOT NULL DEFAULT 'running',
    stop_reason       TEXT,
    model             TEXT,
    provider          TEXT,
    started_at        TEXT,
    finished_at       TEXT,
    model_calls       INTEGER NOT NULL DEFAULT 0,
    prompt_tokens     INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    total_tokens      INTEGER NOT NULL DEFAULT 0,
    cache_hit_tokens  INTEGER NOT NULL DEFAULT 0,
    cache_miss_tokens INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_runs_target ON research_runs(target);
CREATE INDEX IF NOT EXISTS idx_runs_started ON research_runs(started_at);
CREATE INDEX IF NOT EXISTS idx_runs_parent ON research_runs(parent_task_id);

CREATE TABLE IF NOT EXISTS run_sources (
    task_id      TEXT NOT NULL REFERENCES research_runs(task_id) ON DELETE CASCADE,
    source_id    TEXT NOT NULL,
    kind         TEXT NOT NULL,                   -- document / database / market / web
    title        TEXT,
    published_at TEXT,
    PRIMARY KEY (task_id, source_id)
);

CREATE TABLE IF NOT EXISTS tool_calls (
    task_id     TEXT NOT NULL REFERENCES research_runs(task_id) ON DELETE CASCADE,
    call_id     TEXT NOT NULL,
    name        TEXT NOT NULL,
    status      TEXT NOT NULL,
    started_at  TEXT,
    finished_at TEXT,
    PRIMARY KEY (task_id, call_id)
);
CREATE INDEX IF NOT EXISTS idx_tool_calls_name ON tool_calls(name);
"""
USAGE_COLUMNS = {
    "prompt_tokens": "prompt_tokens",
    "completion_tokens": "completion_tokens",
    "total_tokens": "total_tokens",
    "prompt_cache_hit_tokens": "cache_hit_tokens",
    "prompt_cache_miss_tokens": "cache_miss_tokens",
}
RUN_COLUMNS = ("task_id", "session_id", "parent_task_id", "kind", "target", "question", "as_of_date", "status", "stop_reason",
               "model", "provider", "started_at", "finished_at", "model_calls", "prompt_tokens", "completion_tokens",
               "total_tokens", "cache_hit_tokens", "cache_miss_tokens")


def _usage(usage):
    return {column: value for key, column in USAGE_COLUMNS.items()
            if isinstance(usage, dict) and type(value := usage.get(key)) is int and value >= 0}


def _text(value, limit=2000):
    return value[:limit] if isinstance(value, str) else None


class ResearchIndex:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # FastAPI 在工作线程里写会话，连接跨线程共享，由锁串行化；WAL 让读不阻塞写。
        self._db = sqlite3.connect(self.path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._lock = Lock()
        with self._lock:
            self._db.execute("PRAGMA foreign_keys = ON")
            self._db.execute("PRAGMA journal_mode = WAL")

    def close(self):
        with self._lock:
            self._db.close()

    # ---- 结构与重建 ------------------------------------------------------

    def needs_rebuild(self) -> bool:
        with self._lock:
            version = self._db.execute("PRAGMA user_version").fetchone()[0]
        return version != SCHEMA_VERSION

    def rebuild(self, sessions) -> int:
        """从全部会话 JSONL 重建索引（结构变更或索引文件丢失时）。返回写入的运行数。"""
        with self._lock, self._db:
            self._db.executescript("DROP TABLE IF EXISTS tool_calls; DROP TABLE IF EXISTS run_sources; DROP TABLE IF EXISTS research_runs;")
            self._db.executescript(SCHEMA)
            for session_id in sessions.session_ids():
                for entry in sessions.load(session_id) or []:
                    self._apply(session_id, entry)
            self._db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            return self._db.execute("SELECT COUNT(*) FROM research_runs").fetchone()[0]

    # ---- 增量写入 --------------------------------------------------------

    def record(self, session_id: str, entries: list[dict]):
        """JSONL 写盘成功后调用。整批放在一个事务里：要么全部生效，要么全部回滚。"""
        with self._lock, self._db:
            for entry in entries:
                self._apply(session_id, entry)

    def _upsert(self, task_id, session_id, **fields):
        fields = {k: v for k, v in fields.items() if v is not None}
        self._db.execute(
            "INSERT INTO research_runs (task_id, session_id) VALUES (?, ?) ON CONFLICT(task_id) DO NOTHING", (task_id, session_id))
        if fields:
            assignments = ", ".join(f"{column} = ?" for column in fields)  # 列名来自本模块常量，值全部绑定
            self._db.execute(f"UPDATE research_runs SET {assignments} WHERE task_id = ?", (*fields.values(), task_id))

    def _apply(self, session_id, entry):
        kind, task_id = entry.get("type"), entry.get("runId")
        if not isinstance(task_id, str) or not task_id:
            return
        if kind == "session":
            request = entry.get("request") or {}
            self._upsert(task_id, session_id, target=_text(request.get("target"), 120), question=_text(request.get("question")),
                         as_of_date=_text(request.get("asOfDate"), 20), started_at=_text(entry.get("timestamp"), 40))
        elif kind == "continuation":
            self._upsert(task_id, session_id, kind="continuation", parent_task_id=_text(entry.get("parentTaskId"), 80))
        elif kind in ("followup", "chat_turn"):
            self._upsert(task_id, session_id, kind="followup", parent_task_id=_text(entry.get("rootTaskId"), 80),
                         question=_text(entry.get("userMessage")), started_at=_text(entry.get("timestamp"), 40),
                         status=_text(entry.get("status"), 20))
        elif kind == "run_state":
            self._upsert(task_id, session_id, status=_text(entry.get("status"), 20), finished_at=_text(entry.get("finishedAt"), 40),
                         model_calls=entry.get("modelCalls") if type(entry.get("modelCalls")) is int else None, **_usage(entry.get("usage")))
        elif kind == "report":
            self._apply_report(task_id, session_id, entry.get("report") or {})

    def _apply_report(self, task_id, session_id, report):
        run = report.get("run") or {}
        self._upsert(task_id, session_id, target=_text(report.get("target"), 120), question=_text(report.get("question")),
                     as_of_date=_text(report.get("asOfDate"), 20), status=_text(run.get("status"), 20),
                     stop_reason=_text(run.get("stopReason"), 80), model=_text(run.get("model"), 120),
                     provider=_text(run.get("provider"), 40), started_at=_text(run.get("startedAt"), 40),
                     finished_at=_text(run.get("finishedAt"), 40),
                     model_calls=run.get("modelCalls") if type(run.get("modelCalls")) is int else None, **_usage(run.get("usage")))
        # 报告是该运行的最终结果：来源与工具调用整组替换，避免接续或复核后残留旧行。
        self._db.execute("DELETE FROM run_sources WHERE task_id = ?", (task_id,))
        self._db.executemany(
            "INSERT OR REPLACE INTO run_sources (task_id, source_id, kind, title, published_at) VALUES (?, ?, ?, ?, ?)",
            [(task_id, s["sourceId"], _text(s.get("kind"), 20) or "unknown", _text(s.get("title"), 300), _text(s.get("publishedAt"), 40))
             for s in report.get("sources") or [] if isinstance(s, dict) and isinstance(s.get("sourceId"), str)])
        self._db.execute("DELETE FROM tool_calls WHERE task_id = ?", (task_id,))
        self._db.executemany(
            "INSERT OR REPLACE INTO tool_calls (task_id, call_id, name, status, started_at, finished_at) VALUES (?, ?, ?, ?, ?, ?)",
            [(task_id, c["toolCallId"], _text(c.get("name"), 80) or "unknown", _text(c.get("status"), 20) or "unknown",
              _text(c.get("startedAt"), 40), _text(c.get("finishedAt"), 40))
             for c in report.get("toolCalls") or [] if isinstance(c, dict) and isinstance(c.get("toolCallId"), str)])

    # ---- 查询 ------------------------------------------------------------

    def runs(self, *, target: str = "", status: str = "", kind: str = "", limit: int = 50) -> list[dict]:
        clauses, params = [], []
        for column, value in (("target", target), ("status", status), ("kind", kind)):
            if value:
                clauses.append(f"r.{column} = ?")
                params.append(value)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        sql = f"""
            SELECT r.*, COUNT(DISTINCT s.source_id) AS source_count, COUNT(DISTINCT t.call_id) AS tool_call_count
            FROM research_runs r
            LEFT JOIN run_sources s ON s.task_id = r.task_id
            LEFT JOIN tool_calls t ON t.task_id = r.task_id
            {where}
            GROUP BY r.task_id
            ORDER BY r.started_at DESC
            LIMIT ?"""
        with self._lock:
            rows = self._db.execute(sql, (*params, max(1, min(limit, 200)))).fetchall()
        return [dict(row) for row in rows]

    def stats(self) -> dict:
        """按研究对象汇总：研究次数、完成次数、token、缓存命中率与平均耗时；另给各类工具调用次数。"""
        with self._lock:
            by_target = self._db.execute("""
                SELECT target,
                       COUNT(*)                                           AS runs,
                       SUM(status = 'completed')                          AS completed,
                       SUM(total_tokens)                                  AS total_tokens,
                       ROUND(1.0 * SUM(cache_hit_tokens) / NULLIF(SUM(prompt_tokens), 0), 4) AS cache_hit_ratio,
                       ROUND(AVG((julianday(finished_at) - julianday(started_at)) * 86400), 1) AS avg_seconds
                FROM research_runs
                WHERE kind != 'followup' AND target IS NOT NULL
                GROUP BY target
                HAVING COUNT(*) > 0
                ORDER BY runs DESC, total_tokens DESC""").fetchall()
            tools = self._db.execute("""
                SELECT name, COUNT(*) AS calls, SUM(status = 'completed') AS completed
                FROM tool_calls GROUP BY name ORDER BY calls DESC""").fetchall()
            totals = self._db.execute("""
                SELECT COUNT(*) AS runs, SUM(total_tokens) AS total_tokens, SUM(model_calls) AS model_calls
                FROM research_runs""").fetchone()
        return {"totals": dict(totals), "byTarget": [dict(r) for r in by_target], "tools": [dict(r) for r in tools]}


def safe_record(index: "ResearchIndex | None", session_id: str, entries: list[dict]):
    """索引只是查询视图：写失败记日志，不影响已经落盘的 JSONL，可随时重建。"""
    if index is None:
        return
    try:
        index.record(session_id, entries)
    except (sqlite3.Error, OSError, KeyError, TypeError, ValueError):
        logger.exception("research index update failed for session %s", session_id)
