import asyncio
import json
import os
import unittest

# The shared httpx client reads proxy environment variables.  Tests do not
# need a proxy, and malformed local proxy settings should not break imports.
for _name in (
    "http_proxy",
    "https_proxy",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "all_proxy",
    "ALL_PROXY",
    "no_proxy",
    "NO_PROXY",
):
    os.environ.pop(_name, None)

import core
from choco.cache import TTLCache
from choco.innertube import apply_enrichment
from choco.invidious import _normalize_instances, map_path
from choco.settings import APP_VERSION, BASE_DIR
from choco.templating import templates
from routers import pages
from routers.videos import channel, videoinfo, watch


class TTLCacheTests(unittest.IsolatedAsyncioTestCase):
    async def test_expiry_lru_and_copy(self):
        now = [100.0]
        cache = TTLCache(default_ttl=10, max_entries=2, copy_values=True, clock=lambda: now[0])
        cache.set("a", {"items": [1]})
        value = cache.get("a")
        value["items"].append(2)
        self.assertEqual(cache.get("a"), {"items": [1]})

        cache.set("b", 2)
        self.assertEqual(cache.get("a"), {"items": [1]})  # a becomes most recent
        cache.set("c", 3)
        self.assertIsNone(cache.get("b"))

        now[0] += 11
        self.assertIsNone(cache.get("a"))
        self.assertEqual(cache.peek_stale("c"), 3)

    async def test_get_or_load_single_flight_and_cache_if(self):
        cache = TTLCache(default_ttl=60)
        calls = 0

        async def loader():
            nonlocal calls
            calls += 1
            await asyncio.sleep(0.01)
            return {"ok": True}

        results = await asyncio.gather(
            *[cache.get_or_load("key", loader) for _ in range(5)]
        )
        self.assertEqual(calls, 1)
        self.assertTrue(all(result == {"ok": True} for result in results))

        uncached = TTLCache(default_ttl=60)
        self.assertEqual(
            await uncached.get_or_load("key", loader, cache_if=lambda _value: False),
            {"ok": True},
        )
        self.assertIsNone(uncached.get("key"))


class ProviderHelperTests(unittest.TestCase):
    def test_map_path(self):
        self.assertEqual(
            map_path("/api/trending/music?x=1"),
            ("trending_music", "/api/v1/trending?x=1&type=Music"),
        )
        self.assertEqual(
            map_path("/api/stream/abc?local=true"),
            ("video", "/api/v1/videos/abc?local=true"),
        )
        self.assertEqual(
            map_path("/api/channels/UC123/shorts?continuation=next"),
            ("channel_shorts", "/api/v1/channels/UC123/shorts?continuation=next"),
        )

    def test_normalize_instances(self):
        self.assertEqual(
            _normalize_instances(
                ["https://example.com/", "https://example.com", "ftp://bad", 123]
            ),
            ["https://example.com"],
        )

    def test_enrichment_does_not_mutate_input(self):
        data = {"videos": [{"title": "Hello", "videoId": ""}]}
        enriched = apply_enrichment(
            data,
            [{"title": "Hello", "videoId": "abc123"}],
            "UC123",
        )
        self.assertEqual(data["videos"][0]["videoId"], "")
        self.assertEqual(enriched["videos"][0]["videoId"], "abc123")


class RefactorIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_instances_fetches_shared_list_once(self):
        calls = 0
        original = channel.get_instances

        async def fake_get_instances():
            nonlocal calls
            calls += 1
            return ["https://instance.example"]

        channel.get_instances = fake_get_instances
        try:
            response = await channel.api_instances()
        finally:
            channel.get_instances = original

        payload = json.loads(response.body)
        self.assertEqual(calls, 1)
        self.assertEqual(len(payload["all"]), 28)
        self.assertTrue(
            all(value == ["https://instance.example"] for value in payload["all"].values())
        )

    async def test_access_count_fetches_every_time(self):
        calls = 0
        original = pages.get_client

        class FakeResponse:
            status_code = 200

            def json(self):
                return {"count": 100 + calls}

        class FakeClient:
            async def get(self, *_args, **_kwargs):
                nonlocal calls
                calls += 1
                return FakeResponse()

        async def fake_get_client():
            return FakeClient()

        pages.get_client = fake_get_client
        try:
            self.assertEqual(await pages._fetch_access_count(), 101)
            self.assertEqual(await pages._fetch_access_count(), 102)
            self.assertEqual(calls, 2)
        finally:
            pages.get_client = original

    def test_version_is_single_sourced(self):
        version_json = json.loads((BASE_DIR / "version.json").read_text())
        self.assertEqual(f"{version_json[0]:.2f}", APP_VERSION)
        self.assertEqual(pages.CURRENT_VERSION, APP_VERSION)

    def test_core_facade_and_watch_deduplication(self):
        self.assertIs(core.templates, templates)
        self.assertEqual(videoinfo._videoinfo_cache.default_ttl, 600)
        self.assertFalse(hasattr(watch, "_VIDEOINFO_CACHE"))
        videoinfo_routes = [
            route for route in watch.router.routes if getattr(route, "path", "") == "/api/videoinfo/{video_id}"
        ]
        self.assertEqual(len(videoinfo_routes), 1)

    def test_main_smoke_routes(self):
        from fastapi.testclient import TestClient

        import main

        with TestClient(main.app) as client:
            self.assertEqual(client.get("/version").json(), {"ver": APP_VERSION})
            self.assertEqual(client.get("/whats").json(), {"name": "choco-tube-plus"})
            self.assertEqual(client.get("/login").status_code, 200)


if __name__ == "__main__":
    unittest.main()
