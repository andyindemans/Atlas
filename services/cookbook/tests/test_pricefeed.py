"""The price feed: stored copy, refresh outcomes, and never losing a good index."""
from __future__ import annotations

import asyncio
import unittest
from pathlib import Path
from unittest import mock

from app import prices
from app.net import FetchError, Fetched, NotModified
from app.pricefeed import Meta, PriceFeed

SAMPLE = (Path(__file__).parent / "fixtures" / "prices_sample.json").read_bytes()


class MemoryStorage:
    def __init__(self, stored: tuple[bytes, Meta] | None = None) -> None:
        self.stored = stored
        self.saves = 0

    def load(self):
        return self.stored

    def save(self, raw: bytes, meta: Meta) -> None:
        self.stored, self.saves = (raw, meta), self.saves + 1

    def save_meta(self, meta: Meta) -> None:
        assert self.stored is not None
        self.stored = (self.stored[0], meta)


class FakeSource:
    """Stands in for net.fetch: answers from a script, records what was asked."""

    def __init__(self, *answers) -> None:
        self.answers = list(answers)
        self.etags: list[str] = []

    async def __call__(self, url, *, allowed_hosts, etag="", max_bytes, timeout=20.0, accept=(), **_):
        self.etags.append(etag)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return Fetched(body=answer, etag='"v1"', content_type="text/plain", url=url)


class Feed(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        patcher = mock.patch.object(prices, "MIN_STORE_PRODUCTS", 100)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def test_first_download_is_stored_and_served(self):
        storage, source = MemoryStorage(), FakeSource(SAMPLE)
        feed = PriceFeed(storage, fetch=source)
        self.assertEqual(feed.status()["status"], "loading")
        self.assertEqual(await feed.refresh(), "updated")
        self.assertEqual(storage.saves, 1)
        self.assertEqual(source.etags, [""])
        status = feed.status()
        self.assertEqual(status["status"], "ready")
        self.assertEqual([s["id"] for s in status["stores"]], ["ah", "jumbo"])
        self.assertTrue(status["updated_at"].endswith("Z"))
        self.assertEqual(feed.index.estimate("ah", "kipfilet", 600, "g").status, "exact")

    async def test_not_modified_keeps_the_copy_and_notes_the_check(self):
        storage = MemoryStorage()
        feed = PriceFeed(storage, fetch=FakeSource(SAMPLE, NotModified()))
        await feed.refresh()
        index, checked = feed.index, feed.meta.checked_at
        feed._clock = lambda: checked + 3600
        self.assertEqual(await feed.refresh(), "not-modified")
        self.assertIs(feed.index, index)
        self.assertEqual(feed.meta.checked_at, checked + 3600)
        self.assertEqual(storage.saves, 1)

    async def test_the_stored_etag_makes_the_request_conditional(self):
        source = FakeSource(SAMPLE, NotModified())
        feed = PriceFeed(MemoryStorage(), fetch=source)
        await feed.refresh()
        await feed.refresh()
        self.assertEqual(source.etags, ["", '"v1"'])

    async def test_a_failure_never_drops_the_live_index(self):
        for bad in (FetchError("GitHub could not be reached."), b"<html>busy</html>", b"[]"):
            feed = PriceFeed(MemoryStorage(), fetch=FakeSource(SAMPLE, bad))
            await feed.refresh()
            index = feed.index
            self.assertEqual(await feed.refresh(), "failed")
            self.assertIs(feed.index, index)
            self.assertTrue(feed.last_error)
            self.assertEqual(feed.status()["status"], "ready")

    async def test_nothing_at_all_is_unavailable(self):
        feed = PriceFeed(MemoryStorage(), fetch=FakeSource(FetchError("GitHub could not be reached.")))
        self.assertEqual(await feed.refresh(), "failed")
        self.assertIsNone(feed.index)
        status = feed.status()
        self.assertEqual(status["status"], "unavailable")
        self.assertIn("GitHub", status["error"])

    async def test_restart_serves_the_stored_copy_before_any_download(self):
        storage = MemoryStorage()
        first = PriceFeed(storage, fetch=FakeSource(SAMPLE))
        await first.refresh()
        second = PriceFeed(storage, fetch=FakeSource(FetchError("offline")))
        self.assertTrue(await second.load_stored())
        self.assertEqual(second.status()["status"], "ready")
        self.assertEqual(await second.refresh(), "failed")
        self.assertIsNotNone(second.index)

    async def test_a_corrupt_stored_copy_is_ignored(self):
        meta = Meta(etag="", sha256="0" * 64, size=3, fetched_at=1.0, checked_at=1.0)
        feed = PriceFeed(MemoryStorage((b"[]", meta)), fetch=FakeSource(SAMPLE))
        self.assertFalse(await feed.load_stored())
        self.assertIsNone(feed.index)

    async def test_stale_after_three_days_without_a_check(self):
        feed = PriceFeed(MemoryStorage(), fetch=FakeSource(SAMPLE))
        await feed.refresh()
        self.assertFalse(feed.status()["stale"])
        checked = feed.meta.checked_at
        feed._clock = lambda: checked + 4 * 86400
        self.assertTrue(feed.status()["stale"])

    async def test_only_the_configured_host_is_fetched(self):
        seen = {}

        async def source(url, *, allowed_hosts, **_):
            seen["hosts"] = allowed_hosts
            raise FetchError("no")

        await PriceFeed(MemoryStorage(), url="https://mirror.example/prices.json", fetch=source).refresh()
        self.assertEqual(seen["hosts"], frozenset({"mirror.example"}))

    async def test_run_retries_after_a_failure_and_can_be_cancelled(self):
        feed = PriceFeed(MemoryStorage(), fetch=FakeSource(FetchError("down"), SAMPLE, NotModified()))
        waits: list[float] = []
        done = asyncio.Event()

        async def sleep(seconds: float) -> None:
            waits.append(seconds)
            if len(waits) >= 2:
                done.set()
                await asyncio.Event().wait()

        feed._sleep = sleep
        task = asyncio.create_task(feed.run())
        await asyncio.wait_for(done.wait(), 5)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(waits[0], 30 * 60)                    # the retry after the failed download
        self.assertTrue(0.9 * 6 * 3600 <= waits[1] <= 1.1 * 6 * 3600)
        self.assertEqual(feed.status()["status"], "ready")


if __name__ == "__main__":
    unittest.main()
