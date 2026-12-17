import json
import os
import unittest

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

from choco.errors import upstream_error_response
from routers.videos import piped, shorts, shorts_normalize, streams, transcript, videoinfo, watch


class ErrorResponseTests(unittest.TestCase):
    def test_upstream_error_keeps_shape_and_hides_exception(self):
        with self.assertLogs("choco.upstream", level="WARNING") as logs:
            response = upstream_error_response(
                "piped",
                "search",
                RuntimeError("secret-token-in-exception"),
                message="検索できませんでした",
                instance="https://piped.example/path?token=secret",
            )

        self.assertEqual(response.status_code, 502)
        self.assertEqual(
            json.loads(response.body),
            {"error": "検索できませんでした", "provider": "piped"},
        )
        log_text = "\n".join(logs.output)
        self.assertIn("provider=piped", log_text)
        self.assertIn("instance=piped.example", log_text)
        self.assertNotIn("secret", log_text)


class SplitRouterTests(unittest.TestCase):
    def test_watch_and_shorts_routes_are_preserved(self):
        watch_paths = [getattr(route, "path", "") for route in watch.router.routes]
        shorts_paths = [getattr(route, "path", "") for route in shorts.router.routes]

        self.assertEqual(watch_paths.count("/api/videoinfo/{video_id}"), 1)
        self.assertIn("/api/transcript-langs/{video_id}", watch_paths)
        self.assertIn("/api/pipedstream/{video_id}", watch_paths)
        self.assertIn("/proxy/piped-stream", watch_paths)
        self.assertIn("/proxy/stream/{path:path}", watch_paths)
        self.assertIn("/api/rapidstream/{video_id}", watch_paths)
        self.assertIn("/api/zerniostream/{video_id}", watch_paths)
        self.assertIn("/api/siastream/{video_id}", watch_paths)
        self.assertEqual(
            shorts_paths,
            [
                "/api/innertube-shorts-search",
                "/api/innertube-shorts-search-cont",
                "/api/choco-shorts-search",
                "/api/xeroxyt-shorts-search-stream",
            ],
        )
        self.assertIs(shorts._normalize_choco_item, shorts_normalize._normalize_choco_item)
        self.assertTrue(hasattr(transcript, "transcript_langs"))
        self.assertTrue(hasattr(videoinfo, "api_video_info"))
        self.assertTrue(hasattr(streams, "api_piped_stream"))
        self.assertTrue(hasattr(streams, "proxy_stream"))

    def test_piped_helpers_after_split(self):
        converted = piped._piped_to_invidious(
            {
                "title": "Title",
                "uploader": "Author",
                "uploaderUrl": "/channel/UC123",
                "views": 10,
                "relatedStreams": [],
            }
        )
        self.assertEqual(converted["authorId"], "UC123")
        self.assertEqual(converted["_source"], "piped")

        manifest = streams._rewrite_hls_manifest(
            "#EXTM3U\nsegment.ts\n",
            "https://proxy.example/video/index.m3u8",
        )
        self.assertIn("/proxy/piped-stream?url=https%3A//proxy.example", manifest)

    def test_shorts_normalizers_after_split(self):
        item = shorts_normalize._normalize_choco_item(
            {"id": "abcdefghijk", "title": "Short", "views": "1.2K views"}
        )
        self.assertEqual(item["videoId"], "abcdefghijk")
        self.assertEqual(item["viewCount"], 1200)

        shorts_list, cont_key = shorts_normalize._parse_innertube_search_shorts(
            {
                "_contKey": "next",
                "results": [
                    {"type": "Reel", "id": "abcdefghijk", "title": "Reel"},
                    {"type": "Video", "id": "longvideo01", "duration": {"seconds": 300}},
                ],
            }
        )
        self.assertEqual([item["videoId"] for item in shorts_list], ["abcdefghijk"])
        self.assertEqual(cont_key, "next")

    def test_request_id_header_on_api_routes(self):
        from fastapi.testclient import TestClient

        import main

        with TestClient(main.app) as client:
            response = client.get(
                "/api/thumb",
                params={"url": "https://example.com/image.jpg"},
                headers={"x-request-id": "test-request"},
                cookies={"choco_auth": "choco_session_ok"},
            )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.headers["x-request-id"], "test-request")


if __name__ == "__main__":
    unittest.main()
