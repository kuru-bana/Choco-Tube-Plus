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
        self.assertNotIn("/api/zerniostream/{video_id}", watch_paths)
        self.assertNotIn("/api/siastream/{video_id}", watch_paths)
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

    def test_piped_stream_candidates_use_real_response_shape(self):
        result = streams._parse_piped_streams(
            {
                "title": "Title",
                "duration": 213,
                "livestream": False,
                "hls": None,
                "dash": None,
                "videoStreams": [
                    {"url": "https://player.odycdn.com/video.mp4", "quality": "LBRY",
                     "format": "MP4", "videoOnly": False, "height": 0, "bitrate": 0},
                    {"url": "https://player.odycdn.com/video.m3u8", "quality": "LBRY HLS",
                     "format": "HLS", "videoOnly": False},
                    {"url": "https://proxy.piped.private.coffee/videoplayback",
                     "quality": "360p", "format": "MPEG_4", "videoOnly": False,
                     "itag": 18},
                    {"url": "not-a-url", "quality": "720p", "format": "MP4",
                     "videoOnly": False},
                ],
                "audioStreams": [],
            },
            "https://api.piped.private.coffee",
        )
        self.assertEqual(result["candidates"][0]["quality"], "LBRY")
        self.assertEqual(result["candidates"][0]["stream_type"], "combined")
        self.assertEqual(result["candidates"][1]["quality"], "360p")
        self.assertEqual(result["candidates"][2]["stream_type"], "hls")
        self.assertEqual(result["duration"], 213)

    def test_piped_adaptive_only_keeps_audio_candidate(self):
        result = streams._parse_piped_streams(
            {
                "videoStreams": [
                    {"url": "https://proxy.example/v720", "quality": "720p",
                     "format": "MP4", "videoOnly": True, "height": 720,
                     "codec": "avc1.64001f", "bitrate": 2_000_000},
                    {"url": "https://proxy.example/v360", "quality": "360p",
                     "format": "MP4", "videoOnly": True, "height": 360},
                ],
                "audioStreams": [
                    {"url": "https://proxy.example/audio", "quality": "128kbps",
                     "format": "M4A", "bitrate": 128_000},
                ],
            },
            "https://piped.example",
        )
        candidate = streams._select_piped_candidate(result, want_proxy=False)
        metadata = streams._piped_response_metadata(result, candidate)
        self.assertEqual(candidate["quality"], "720p")
        self.assertFalse(metadata["has_audio"])
        self.assertEqual(metadata["audio_url"], "https://proxy.example/audio")

    def test_related_from_search_filters_self_and_non_videos(self):
        related = videoinfo._related_from_search(
            [
                {"type": "video", "videoId": "self0000000", "title": "Self"},
                {"type": "channel", "authorId": "UC123", "author": "Channel"},
                {"type": "video", "videoId": "other000000", "title": "Other"},
                {"videoId": "notitle0000"},
                "junk",
            ],
            "self0000000",
        )
        self.assertEqual([v["videoId"] for v in related], ["other000000"])

    def test_clean_title_query_strips_decorations(self):
        self.assertEqual(
            videoinfo._clean_title_query(
                "【最新版】辛い時に聞きたいMIMI×Kotohaメドレー"
            ),
            "辛い時に聞きたいMIMI Kotohaメドレー",
        )

    def test_author_icon_and_sub_count_detection(self):
        empty = {
            "authorThumbnails": [{"url": "", "width": 32}],
            "subCountText": "-",
        }
        self.assertFalse(videoinfo._has_author_icon(empty))
        self.assertFalse(videoinfo._has_sub_count(empty))
        full = {
            "authorThumbnails": [{"url": "https://example.com/a.jpg"}],
            "subCount": 4770,
        }
        self.assertTrue(videoinfo._has_author_icon(full))
        self.assertTrue(videoinfo._has_sub_count(full))

    def test_parse_acethinker_normalizes_formats(self):
        result = streams._parse_acethinker(
            {
                "res_data": {
                    "title": "T",
                    "duration": 100,
                    "formats": [
                        {"url": "https://rr.example/v?itag=18", "quality": "360p",
                         "ext": "mp4", "vcodec": "av01.0.01M.08", "acodec": "opus",
                         "filesize": "1000000"},
                        {"url": "https://rr.example/v?itag=137", "quality": "1080p",
                         "ext": "mp4", "vcodec": "avc1.640028", "acodec": "none",
                         "filesize": "5000000"},
                        {"url": "https://rr.example/v?itag=140", "quality": "high",
                         "ext": "m4a", "vcodec": "none", "acodec": "mp4a.40.2",
                         "filesize": "1600000"},
                    ],
                }
            },
            "abcdefghijk",
        )
        self.assertEqual(result["_source"], "acethinker")
        self.assertEqual(len(result["formatStreams"]), 1)
        self.assertEqual(result["formatStreams"][0]["qualityLabel"], "360p")
        types = [f["type"] for f in result["adaptiveFormats"]]
        self.assertEqual(types, ["video/mp4", "audio/mp4"])

    def test_parse_freemake_normalizes_qualities(self):
        result = streams._parse_freemake(
            {
                "status": "Success",
                "metaInfo": {"title": "T", "duration": 153},
                "qualities": [
                    {"url": "https://rr.example/v?itag=137",
                     "qualityInfo": {"itag": 137, "format": "Mp4",
                                     "qualityLabel": "1080p", "audioBitrate": 0}},
                    {"url": "https://rr.example/v?itag=140",
                     "qualityInfo": {"itag": 140, "format": "M4a",
                                     "qualityLabel": "", "audioBitrate": 128}},
                    {"url": "https://rr.example/v?itag=18",
                     "qualityInfo": {"itag": 18, "format": "Mp4",
                                     "qualityLabel": "360p", "audioBitrate": 96}},
                ],
            },
            "abcdefghijk",
        )
        self.assertEqual(result["_source"], "freemake")
        self.assertEqual(len(result["formatStreams"]), 1)
        self.assertEqual(result["formatStreams"][0]["itag"], "18")
        audio = [f for f in result["adaptiveFormats"] if f["type"] == "audio/mp4"]
        self.assertEqual(audio[0]["bitrate"], "128000")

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
