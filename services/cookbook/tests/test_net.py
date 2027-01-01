"""The outbound fetch guard, against an in-process stand-in for the network."""
from __future__ import annotations

import unittest
from unittest import mock

import httpx

from app import net
from app.net import FetchError, NotModified, fetch

HOSTS = frozenset({"good.example"})


def serve(handler):
    """Route every request of net.fetch to ``handler`` instead of the network."""
    real = httpx.AsyncClient

    def client(**kwargs):
        return real(transport=httpx.MockTransport(handler), **kwargs)

    return mock.patch.object(net.httpx, "AsyncClient", client)


class Fetch(unittest.IsolatedAsyncioTestCase):
    async def get(self, handler, url="https://good.example/data", **kwargs):
        kwargs.setdefault("max_bytes", 1000)
        with serve(handler):
            return await fetch(url, allowed_hosts=HOSTS, **kwargs)

    async def test_body_etag_and_params(self):
        seen = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["url"], seen["agent"] = str(request.url), request.headers["user-agent"]
            return httpx.Response(200, content=b"hello", headers={"etag": '"abc"', "content-type": "text/plain"})

        got = await self.get(handler, params={"q": "kip & rijst/../x"})
        self.assertEqual((got.body, got.etag, got.content_type), (b"hello", '"abc"', "text/plain"))
        self.assertIn("q=kip+%26+rijst%2F..%2Fx", seen["url"])     # text from a person stays a parameter
        self.assertEqual(seen["agent"], "Atlas-Cookbook/0.1")

    async def test_other_hosts_and_schemes_are_refused_before_any_request(self):
        def handler(request):
            raise AssertionError("no request may be sent")

        for url in ("https://evil.example/data", "http://good.example/data", "https://user:pw@good.example/",
                    "ftp://good.example/x", "https://good.example.evil.example/"):
            with self.assertRaises(FetchError, msg=url):
                await self.get(handler, url=url)

    async def test_a_redirect_to_another_host_is_refused(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(302, headers={"location": "https://10.0.0.5/internal"})

        with self.assertRaises(FetchError) as ctx:
            await self.get(handler)
        self.assertIn("10.0.0.5", str(ctx.exception))

    async def test_a_redirect_on_the_same_host_is_followed_without_the_params(self):
        urls = []

        def handler(request: httpx.Request) -> httpx.Response:
            urls.append(str(request.url))
            if request.url.path == "/data":
                return httpx.Response(301, headers={"location": "/moved"})
            return httpx.Response(200, content=b"ok")

        got = await self.get(handler, params={"q": "secret"})
        self.assertEqual(got.body, b"ok")
        self.assertEqual(urls[1], "https://good.example/moved")

    async def test_a_redirect_loop_ends(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(302, headers={"location": "/data"})

        with self.assertRaises(FetchError) as ctx:
            await self.get(handler)
        self.assertIn("too many times", str(ctx.exception))

    async def test_size_caps(self):
        def big(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, content=b"x" * 5000)

        with self.assertRaises(FetchError) as ctx:
            await self.get(big)
        self.assertIn("more than", str(ctx.exception))

    async def test_not_modified(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(304 if request.headers.get("if-none-match") == '"abc"' else 200, content=b"new")

        self.assertEqual((await self.get(handler)).body, b"new")
        with self.assertRaises(NotModified):
            await self.get(handler, etag='"abc"')

    async def test_content_type_and_status(self):
        def html(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, content=b"<html>", headers={"content-type": "text/html"})

        with self.assertRaises(FetchError):
            await self.get(html, accept=("image/",))
        self.assertEqual((await self.get(html, accept=("text/",))).body, b"<html>")

        def busy(request: httpx.Request) -> httpx.Response:
            return httpx.Response(429, headers={"retry-after": "7"})

        with self.assertRaises(FetchError) as ctx:
            await self.get(busy)
        self.assertEqual((ctx.exception.status, ctx.exception.retryable, ctx.exception.retry_after), (429, True, 7.0))

    async def test_network_trouble_becomes_a_sentence(self):
        def timeout(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("slow", request=request)

        def down(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("refused", request=request)

        for handler, words in ((timeout, "did not respond in time"), (down, "could not be reached")):
            with self.assertRaises(FetchError) as ctx:
                await self.get(handler)
            self.assertIn(words, str(ctx.exception))
            self.assertTrue(ctx.exception.retryable)


if __name__ == "__main__":
    unittest.main()
