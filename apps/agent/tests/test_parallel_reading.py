"""阅读窗口并发：同一资料的多批笔记同时交给模型，结果按原文顺序提交；失败批之后已成功的批次靠阅读缓存复用。隔离模型，不消耗额度。"""

import asyncio
import json
import unittest
from unittest.mock import patch

from support import DOC_ID, FakeModel, RunnerFixture

from app.core.config import ModelServiceError

METADATA = {"documentId": DOC_ID, "title": "245页隔离年报", "sourceUrl": "https://example.com/report.pdf",
            "publishedAt": "2026-03-10", "pageCount": 245, "fiscalYear": 2025, "reportType": "annual"}
PAGES = [{"page": n, "pageLabel": str(n), "text": f"隔离第{n}页。" * 40} for n in range(1, 246)]


class SlowReader(FakeModel):
    """阅读调用稍作等待，记录同时在途的最大数量。"""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.in_flight = self.max_in_flight = 0

    async def __call__(self, settings, messages, **kwargs):
        if self.kind(messages, kwargs) != "reading":
            return await super().__call__(settings, messages, **kwargs)
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            await asyncio.sleep(0.01)
            return await super().__call__(settings, messages, **kwargs)
        finally:
            self.in_flight -= 1


class ParallelReading(RunnerFixture, unittest.IsolatedAsyncioTestCase):
    async def read(self, model, **limits):
        job, runner = self.runner(model, limits=limits or None)
        runner.source(METADATA)
        with patch.object(self.tools.store, "loaded", return_value=(METADATA, PAGES)):
            await runner.read_all_batches(DOC_ID, METADATA, "isolated-hash")
        return job, runner

    def first_pages(self, runner):
        return [note["facts"][0]["pages"][0] for note in runner.notes[DOC_ID]]

    async def test_batches_overlap_and_commit_in_page_order(self):
        model = SlowReader()
        job, runner = await self.read(model)
        coverage = runner.coverage[DOC_ID]
        self.assertTrue(coverage["textComplete"])
        self.assertEqual(coverage["processedPages"], list(range(1, 246)))
        self.assertEqual(coverage["processedCharacters"], sum(len(p["text"]) for p in PAGES))
        self.assertGreater(model.max_in_flight, 1)
        self.assertLessEqual(model.max_in_flight, runner.limits.reading_concurrency)
        starts = self.first_pages(runner)
        self.assertEqual(starts, sorted(starts))  # 笔记顺序与原文顺序一致
        self.assertEqual(coverage["batches"], model.count("reading"))  # 无失败时每批只调一次模型
        # 同时在途的调用各自带自己的编号结束：开始与结束事件一一配对（前端活动流按编号合并，不能有永远“进行中”的行）。
        started = [e["modelCall"] for e in job.events if e["type"] == "model_started"]
        finished = [e["modelCall"] for e in job.events if e["type"] == "model_finished"]
        self.assertEqual(sorted(finished), sorted(started))
        self.assertEqual(len(set(started)), len(started))

    async def test_concurrency_one_restores_serial_reading(self):
        model = SlowReader()
        _, runner = await self.read(model, reading_concurrency=1)
        self.assertEqual(model.max_in_flight, 1)
        self.assertTrue(runner.coverage[DOC_ID]["textComplete"])

    async def test_failure_mid_window_keeps_earlier_and_reuses_later_batches(self):
        class SecondBatchTimesOut(SlowReader):
            failed = False

            async def __call__(self, settings, messages, **kwargs):
                if self.kind(messages, kwargs) == "reading" and not self.failed:
                    pages = json.loads(messages[1]["content"])["pages"]
                    if pages[0]["page"] > 1:  # 第一个窗口里的第二批
                        self.failed = True
                        self.calls.append(("reading-failed", None, messages, kwargs))
                        raise ModelServiceError("MODEL_TIMEOUT", "临时超时")
                return await super().__call__(settings, messages, **kwargs)

        model = SecondBatchTimesOut()
        job, runner = await self.read(model)
        coverage = runner.coverage[DOC_ID]
        self.assertTrue(coverage["textComplete"])
        self.assertEqual(coverage["processedPages"], list(range(1, 246)))
        self.assertTrue(any(e["type"] == "reading_batch_retry" for e in job.events))
        # 失败批之后已成功的批次写入了阅读缓存，重试时复用，不再付费调用；整体只多出失败那一批的重试。
        self.assertTrue(any(e["type"] == "reading_cache_reused" for e in job.events))
        self.assertEqual(model.count("reading"), coverage["batches"])
        starts = self.first_pages(runner)
        self.assertEqual(starts, sorted(starts))
        self.assertEqual(len(starts), len(set(starts)))  # 没有重复提交的批次


if __name__ == "__main__":
    unittest.main()
