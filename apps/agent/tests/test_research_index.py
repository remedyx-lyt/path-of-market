"""SQLite 研究索引：JSONL 写盘后同步、可从 JSONL 重建、写索引失败不影响 JSONL、查询参数绑定。不联网。"""

from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

import support  # noqa: F401  （设置导入路径）

from app.storage.research_index import ResearchIndex
from app.storage.sessions import SessionStore

SESSION = "11111111-1111-4111-8111-111111111111"
RUN, FOLLOWUP = "22222222-2222-4222-8222-222222222222", "33333333-3333-4333-8333-333333333333"
USAGE = {"prompt_tokens": 1000, "completion_tokens": 100, "total_tokens": 1100, "prompt_cache_hit_tokens": 600, "prompt_cache_miss_tokens": 400}


def entries():
    """一次研究 + 一次追问在 JSONL 里的关键条目（形状与真实会话一致）。"""
    return [
        {"type": "session", "id": SESSION, "sessionId": SESSION, "runId": RUN, "timestamp": "2026-11-01T00:00:00+00:00",
         "request": {"target": "宁德时代", "question": "公司详细情况", "asOfDate": "2026-10-23"}},
        {"type": "report", "id": "r1", "parentId": SESSION, "sessionId": SESSION, "runId": RUN, "report": {
            "target": "宁德时代", "question": "公司详细情况", "asOfDate": "2026-10-23",
            "run": {"taskId": RUN, "status": "completed", "stopReason": "research_completed", "model": "deepseek-flash",
                    "provider": "deepseek", "startedAt": "2026-11-01T00:00:00+00:00", "finishedAt": "2026-11-01T00:20:00+00:00",
                    "modelCalls": 180, "usage": USAGE},
            "sources": [{"sourceId": "cninfo-1", "kind": "document", "title": "2025年年度报告", "publishedAt": "2026-03-10"},
                        {"sourceId": "akshare-300750", "kind": "database", "title": "三大报表"}],
            "toolCalls": [{"toolCallId": "c1", "name": "find_documents", "status": "completed"},
                          {"toolCallId": "c2", "name": "read_document", "status": "completed"}]}},
        {"type": "run_state", "id": "s1", "parentId": "r1", "sessionId": SESSION, "runId": RUN, "status": "completed",
         "finishedAt": "2026-11-01T00:20:00+00:00", "modelCalls": 180, "usage": USAGE},
        {"type": "followup", "id": "f1", "parentId": "s1", "sessionId": SESSION, "runId": FOLLOWUP, "rootTaskId": RUN,
         "timestamp": "2026-11-01T01:00:00+00:00", "userMessage": "海外收入怎么变的？", "status": "completed"},
    ]


class ResearchIndexTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.index = ResearchIndex(self.dir / "research-index.sqlite3")
        self.addCleanup(self.index.close)
        self.store = SessionStore(self.dir, index=self.index)
        self.index.rebuild(self.store)

    def test_append_updates_index_in_same_step(self):
        self.store.append(SESSION, entries())
        runs = {r["task_id"]: r for r in self.index.runs()}
        main = runs[RUN]
        self.assertEqual((main["target"], main["status"], main["model_calls"], main["total_tokens"], main["cache_hit_tokens"]),
                         ("宁德时代", "completed", 180, 1100, 600))
        self.assertEqual((main["source_count"], main["tool_call_count"]), (2, 2))
        self.assertEqual((runs[FOLLOWUP]["kind"], runs[FOLLOWUP]["parent_task_id"]), ("followup", RUN))

    def test_filters_and_stats_use_sql(self):
        self.store.append(SESSION, entries())
        self.assertEqual([r["task_id"] for r in self.index.runs(target="宁德时代", kind="research")], [RUN])
        self.assertEqual(self.index.runs(target="不存在' OR '1'='1"), [])  # 参数绑定，注入字符串只是普通值
        stats = self.index.stats()
        row = stats["byTarget"][0]
        self.assertEqual((row["target"], row["runs"], row["completed"], row["cache_hit_ratio"], row["avg_seconds"]),
                         ("宁德时代", 1, 1, 0.6, 1200.0))
        self.assertEqual({t["name"]: t["calls"] for t in stats["tools"]}, {"find_documents": 1, "read_document": 1})

    def test_index_can_be_rebuilt_from_jsonl(self):
        self.store.append(SESSION, entries())
        before = self.index.runs()
        fresh = ResearchIndex(self.dir / "rebuilt.sqlite3")
        self.addCleanup(fresh.close)
        self.assertTrue(fresh.needs_rebuild())
        self.assertEqual(fresh.rebuild(self.store), 2)
        self.assertFalse(fresh.needs_rebuild())
        self.assertEqual(fresh.runs(), before)

    def test_report_replaces_sources_instead_of_accumulating(self):
        self.store.append(SESSION, entries())
        rerun = dict(entries()[1], id="r2")
        rerun["report"] = dict(rerun["report"], sources=[{"sourceId": "cninfo-2", "kind": "document"}])
        self.store.append(SESSION, [rerun])
        self.assertEqual(self.index.runs(target="宁德时代", kind="research")[0]["source_count"], 1)

    def test_index_failure_does_not_block_jsonl(self):
        class Broken:
            def record(self, session_id, batch):
                raise sqlite3.OperationalError("disk I/O error")

        store = SessionStore(self.dir / "other", index=Broken())
        with self.assertLogs("path_of_market.index", level="ERROR"):
            self.assertEqual(store.append(SESSION, entries()), 4)
        self.assertEqual(len(store.load(SESSION)), 4)  # JSONL 照常落盘，索引之后可重建


if __name__ == "__main__":
    unittest.main()
