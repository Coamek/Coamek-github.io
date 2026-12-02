"""Offline checks for Instagram imports, category routing, and failure handling."""

from contextlib import redirect_stderr
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request

sys.path.insert(0, str(Path(__file__).resolve().parent))
import sync_instagram as sync


LINK = "https://www.instagram.com/p/TESTPOST/"
STAMP = "2026-11-09T12:00:00+0000"


def image(media_id="101", caption="Basketball game", **extra):
    result = {"id": media_id, "media_type": "IMAGE", "caption": caption,
              "media_url": "https://scontent.cdninstagram.com/signed.jpg?secret=temporary",
              "permalink": LINK, "timestamp": STAMP}
    result.update(extra)
    return result


def photo(media_id="101", category="basketball", **extra):
    result = {"id": media_id, "post_id": media_id, "category": category,
              "src": f"{sync.ASSET_DIRECTORY}/{media_id}.jpg", "width": 1200, "height": 1800,
              "alt": "A basketball game", "permalink": LINK, "timestamp": STAMP}
    result.update(extra)
    return result


def page_html(newline="\n"):
    lines = ['<html><body><figure id="curated"><img src="existing.jpg"></figure>']
    for key in sync.MARKER_KEYS:
        lines.extend([f'  <div data-category="{key}">',
                      f"    <!-- instagram:{key}:start -->",
                      f"    <!-- instagram:{key}:end -->", "  </div>"])
    return newline.join(lines + ["</body></html>", ""])


class FakeResponse(BytesIO):
    def __init__(self, payload):
        super().__init__(json.dumps(payload).encode("utf-8"))


class FakeAPI:
    def __init__(self, posts=None, children=None):
        self.posts = posts or []
        self.child_items = children or {}
        self.children_requested = []

    def verify_account(self, username):
        if username != "oamekphotography":
            raise AssertionError("Wrong configured username")
        return "42"

    def media(self, user_id):
        if user_id != "42":
            raise AssertionError("Wrong Instagram user ID")
        return self.posts

    def children(self, post_id):
        self.children_requested.append(post_id)
        return self.child_items[post_id]


class ClassificationTests(unittest.TestCase):
    def test_game_dates_come_from_captions_and_accept_both_date_styles(self):
        for caption, expected in [
            ("badgers men’s basketball vs. denver - 11/2/26", {"title": "Wisconsin vs. Denver", "date": "2026-11-02"}),
            ("basketball vs. oklahoma state - 10-27-26", {"title": "Wisconsin vs. Oklahoma State", "date": "2026-10-27"}),
            ("women’s hockey at Minnesota State – 1/16/2027 #whky", {"title": "Wisconsin at Minnesota State", "date": "2027-01-16"}),
            ("basketball vs. Denver - 2/30/26", None),
            ("Basketball game", None),
        ]:
            with self.subTest(caption=caption):
                self.assertEqual(sync.game_from_caption(caption), expected)

    def test_existing_categories_and_media_day_precedence(self):
        cases = {"Basketball at the Kohl Center #mbb": "basketball", "A hockey game #whky": "hockey",
                 "Basketball and hockey Media Day": "media-day", "#mediaday portraits": "media-day",
                 "A personal photograph": "personal", "Nature and landscapes": "personal", "Travel in Chicago": "personal"}
        for caption, expected in cases.items():
            with self.subTest(caption=caption):
                self.assertEqual(sync.classify_caption(caption), (expected, ""))

    def test_explicit_tags_override_heuristics(self):
        self.assertEqual(sync.classify_caption("basketball hockey #portfolio_personal"), ("personal", ""))
        self.assertEqual(sync.classify_caption("#PORTFOLIO_MEDIA_DAY hockey"), ("media-day", ""))

    def test_conflicts_unknown_and_partial_tags_wait_for_category(self):
        for caption in ("basketball and hockey", "#portfolio_hockey #portfolio_basketball", "A great night!",
                        "#portfolio_personally", "basketballer", "#portfolio_media_day_extra"):
            with self.subTest(caption=caption):
                category, reason = sync.classify_caption(caption)
                self.assertIsNone(category)
                self.assertTrue(reason)


class APITests(unittest.TestCase):
    def make_api(self, payloads, **settings):
        calls = []
        def opener(request, timeout):
            calls.append(request)
            payload = payloads.pop(0)
            if isinstance(payload, Exception):
                raise payload
            return FakeResponse(payload)
        return sync.InstagramAPI("SECRET_TOKEN", opener=opener, **settings), calls

    def test_verify_identity_direct_object_and_data_array(self):
        for identity in ({"user_id": "42", "username": "OamekPhotography"},
                         {"data": [{"user_id": "42", "username": "oamekphotography"}]}):
            api, calls = self.make_api([identity])
            self.assertEqual(api.verify_account("oamekphotography"), "42")
            self.assertEqual(parse_qs(urlsplit(calls[0].full_url).query)["fields"], ["user_id,username"])
            self.assertEqual(calls[0].get_header("Authorization"), "Bearer SECRET_TOKEN")
            self.assertNotIn("SECRET_TOKEN", calls[0].full_url)

    def test_wrong_account_fails_without_exposing_identity_or_token(self):
        api, _ = self.make_api([{"user_id": "42", "username": "another_person"}])
        with self.assertRaises(sync.SyncError) as context:
            api.verify_account("oamekphotography")
        self.assertNotIn("another_person", str(context.exception))
        self.assertNotIn("SECRET_TOKEN", str(context.exception))

    def test_paginated_media_and_children_strip_query_tokens(self):
        api, calls = self.make_api([
            {"data": [image("101")], "paging": {"next": "https://graph.instagram.com/v27.0/42/media?after=page2&access_token=URL_TOKEN"}},
            {"data": [image("102")]},
            {"data": [{"id": "201", "media_type": "IMAGE"}], "paging": {"next": "https://graph.instagram.com/v27.0/100/children?after=child2&access_token=URL_TOKEN"}},
            {"data": [{"id": "202", "media_type": "VIDEO"}]},
        ])
        self.assertEqual([item["id"] for item in api.media("42")], ["101", "102"])
        self.assertEqual([item["id"] for item in api.children("100")], ["201", "202"])
        self.assertEqual(parse_qs(urlsplit(calls[2].full_url).query)["fields"], [sync.CHILD_FIELDS])
        for request in calls:
            self.assertNotIn("access_token", request.full_url)
            self.assertNotIn("URL_TOKEN", request.full_url)

    def test_unsupported_caption_field_has_one_narrow_fallback(self):
        error = HTTPError("https://graph.instagram.com", 400, "Bad request", {},
                          BytesIO(json.dumps({"error": {"code": 100, "message": "Tried accessing nonexisting field (caption) on node type (IGMedia)"}}).encode()))
        api, calls = self.make_api([error, {"data": [image("101", alt_text="Basketball action")]}])
        self.assertEqual(api.media("42")[0]["id"], "101")
        self.assertNotIn("caption", parse_qs(urlsplit(calls[1].full_url).query)["fields"][0].split(","))
        error = HTTPError("https://graph.instagram.com", 400, "SECRET_TOKEN", {},
                          BytesIO(json.dumps({"error": {"code": 100, "message": "Invalid account id SECRET_TOKEN"}}).encode()))
        api, calls = self.make_api([error])
        with self.assertRaises(sync.APIError) as context:
            api.media("42")
        self.assertEqual(len(calls), 1)
        self.assertNotIn("SECRET_TOKEN", str(context.exception))

    def test_untrusted_pagination_and_network_errors_are_safe(self):
        api, _ = self.make_api([{"data": [], "paging": {"next": "https://evil.example/?access_token=SECRET_TOKEN"}}])
        with self.assertRaisesRegex(sync.SyncError, "unexpected pagination host"):
            api.media("42")
        api, _ = self.make_api([URLError("https://example/?access_token=SECRET_TOKEN")])
        with self.assertRaises(sync.SyncError) as context:
            api.media("42")
        self.assertNotIn("SECRET_TOKEN", str(context.exception))

    def test_tokens_trim_pasted_newlines_and_reject_internal_controls(self):
        api = sync.InstagramAPI("  SECRET_TOKEN\r\n")
        self.assertEqual(api.token, "SECRET_TOKEN")
        for token in ("SECRET\nTOKEN", "SECRET\x00TOKEN", "SECRET TOKEN"):
            with self.subTest(token_format=repr(token.replace("SECRET", "..."))):
                with self.assertRaises(sync.SyncError) as context:
                    sync.InstagramAPI(token)
                self.assertNotIn("SECRET", str(context.exception))

    def test_unified_login_uses_configured_instagram_account_and_facebook_host(self):
        api, calls = self.make_api([
            {"id": "42", "username": "oamekphotography"},
            {"data": [image("101")], "paging": {"next": "https://graph.facebook.com/v27.0/42/media?after=page2&access_token=URL_TOKEN"}},
            {"data": [image("102")]},
            {"data": [{"id": "201", "media_type": "IMAGE"}], "paging": {"next": "https://graph.facebook.com/v27.0/100/children?after=page2&access_token=URL_TOKEN"}},
            {"data": [{"id": "202", "media_type": "VIDEO"}]},
        ], login_method="unified", account_id="42")
        self.assertEqual(api.verify_account("oamekphotography"), "42")
        self.assertEqual([item["id"] for item in api.media("42")], ["101", "102"])
        self.assertEqual([item["id"] for item in api.children("100")], ["201", "202"])
        self.assertEqual(urlsplit(calls[0].full_url).path, "/v27.0/42")
        self.assertEqual(parse_qs(urlsplit(calls[0].full_url).query)["fields"], ["id,username"])
        self.assertEqual(urlsplit(calls[1].full_url).path, "/v27.0/42/media")
        self.assertEqual(urlsplit(calls[3].full_url).path, "/v27.0/100/children")
        for request in calls:
            self.assertEqual(urlsplit(request.full_url).netloc, "graph.facebook.com")
            self.assertNotIn("/me", urlsplit(request.full_url).path.replace("/media", ""))
            self.assertNotIn("access_token", request.full_url)
            self.assertNotIn("URL_TOKEN", request.full_url)
            self.assertEqual(request.get_header("Authorization"), "Bearer SECRET_TOKEN")

    def test_pagination_never_switches_between_login_hosts(self):
        cases = [("instagram", None, "graph.facebook.com"), ("unified", "42", "graph.instagram.com")]
        for method, account_id, other_host in cases:
            with self.subTest(login_method=method):
                api, calls = self.make_api([{"data": [], "paging": {"next": f"https://{other_host}/v27.0/42/media?access_token=SECRET_TOKEN"}}],
                                           login_method=method, account_id=account_id)
                with self.assertRaisesRegex(sync.SyncError, "unexpected pagination host"):
                    api.media("42")
                self.assertEqual(len(calls), 1)
                with self.assertRaisesRegex(sync.SyncError, "unexpected API request host"):
                    api.request_json(f"https://{other_host}/v27.0/42")
                self.assertEqual(len(calls), 1)

    def test_authenticated_redirects_cannot_switch_graph_hosts(self):
        handler = sync.GraphRedirectHandler("graph.facebook.com")
        request = Request("https://graph.facebook.com/v27.0/42", headers={"Authorization": "Bearer SECRET_TOKEN"})
        with self.assertRaisesRegex(sync.SyncError, "unexpected API redirect host"):
            handler.redirect_request(request, None, 302, "Found", {}, "https://graph.instagram.com/v27.0/42")

    def test_unified_401_identifies_selected_flow_without_raw_api_error(self):
        raw_error = {"error": {"code": 190, "message": "Invalid OAuth access token SECRET_TOKEN"}}
        error = HTTPError("https://graph.facebook.com", 401, "SECRET_TOKEN", {},
                          BytesIO(json.dumps(raw_error).encode()))
        api, calls = self.make_api([error], login_method="unified", account_id="42")
        with self.assertRaises(sync.APIError) as context:
            api.verify_account("oamekphotography")
        message = str(context.exception)
        for text in ("HTTP 401", "Unified Login", "graph.facebook.com", "account 42"):
            self.assertIn(text, message)
        self.assertNotIn("SECRET_TOKEN", message)
        self.assertNotIn("Invalid OAuth", message)
        self.assertEqual(len(calls), 1)

    def test_opener_still_accepts_the_third_positional_argument(self):
        def opener(request, timeout):
            return FakeResponse({"user_id": "42", "username": "oamekphotography"})
        api = sync.InstagramAPI("SECRET_TOKEN", "v27.0", opener)
        self.assertEqual(api.verify_account("oamekphotography"), "42")
        self.assertEqual(api.host, "graph.instagram.com")


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "instagram-config.json"

    def config(self, **settings):
        config = {"username": "oamekphotography", "api_version": "v27.0", "category_overrides": {}}
        config.update(settings)
        self.path.write_text(json.dumps(config))
        return sync.load_config(self.path)

    def test_legacy_config_defaults_to_instagram_login(self):
        config = self.config()
        self.assertEqual(config["login_method"], "instagram")
        self.assertIsNone(config["instagram_account_id"])

    def test_game_overrides_require_real_iso_dates_and_titles(self):
        valid = {"101": {"title": "Wisconsin vs. Denver", "date": "2026-11-02"}}
        self.assertEqual(self.config(game_overrides=valid)["game_overrides"], valid)
        for invalid in ([], {"101": {"title": "", "date": "2026-11-02"}},
                        {"101": {"title": "Denver", "date": "2026-02-30"}},
                        {"101": {"title": "Denver", "date": "11/2/26"}}):
            with self.subTest(invalid=invalid), self.assertRaises(sync.SyncError):
                self.config(game_overrides=invalid)

    def test_legacy_favorite_settings_are_ignored(self):
        self.assertNotIn("featured_photos", self.config(featured_photos={"100": ["700", "9"]}))

    def test_unified_login_keeps_configured_numeric_account(self):
        for account_id in ("17841477718206518", 17841477718206518):
            config = self.config(login_method="unified", instagram_account_id=account_id)
            self.assertEqual(config["login_method"], "unified")
            self.assertEqual(config["instagram_account_id"], "17841477718206518")

    def test_invalid_login_method_and_missing_or_invalid_account_are_rejected(self):
        for method in ("facebook", "UNIFIED", "", None):
            with self.subTest(login_method=method):
                with self.assertRaisesRegex(sync.SyncError, "login_method"):
                    self.config(login_method=method)
        for account_id in (None, "", "not-a-number", "42/path", True, 42.0):
            with self.subTest(account_id=account_id):
                with self.assertRaisesRegex(sync.SyncError, "numeric instagram_account_id"):
                    self.config(login_method="unified", instagram_account_id=account_id)


class DownloadTests(unittest.TestCase):
    url = "https://scontent.cdninstagram.com/image.jpg?access_token=SECRET_URL_TOKEN"

    def opener(self, results):
        calls = []
        def open_image(request, timeout):
            calls.append(request)
            result = results.pop(0)
            if isinstance(result, Exception):
                raise result
            return BytesIO(result)
        return open_image, calls

    def http_error(self, status):
        return HTTPError(self.url, status, "SECRET_HTTP_REASON", {}, BytesIO(b"SECRET_HTTP_BODY"))

    def test_transient_download_errors_retry_with_bounded_backoff(self):
        opener, calls = self.opener([URLError("SECRET_URL_TOKEN"), self.http_error(503), b"JPEG"])
        sleeps = []
        self.assertEqual(sync.download_image(self.url, opener=opener, sleeper=sleeps.append), b"JPEG")
        self.assertEqual(len(calls), 3)
        self.assertEqual(sleeps, [1, 2])
        for status in (408, 429, 500, 502, 503, 504):
            with self.subTest(status=status):
                opener, calls = self.opener([self.http_error(status), b"JPEG"])
                sleeps = []
                self.assertEqual(sync.download_image(self.url, opener=opener, sleeper=sleeps.append), b"JPEG")
                self.assertEqual(len(calls), 2)
                self.assertEqual(sleeps, [1])

    def test_final_download_error_reports_safe_status_or_network_cause(self):
        cases = [([self.http_error(503) for _ in range(3)], "HTTP 503"),
                 ([URLError(TimeoutError("SECRET_TIMEOUT")) for _ in range(3)], "network timeout"),
                 ([OSError("SECRET_NETWORK") for _ in range(3)], "network error")]
        for results, expected in cases:
            with self.subTest(cause=expected):
                opener, calls = self.opener(results)
                sleeps = []
                with self.assertRaises(sync.SyncError) as context:
                    sync.download_image(self.url, opener=opener, sleeper=sleeps.append)
                message = str(context.exception)
                self.assertIn(expected, message)
                self.assertIn("after 3 attempts", message)
                self.assertNotIn("SECRET", message)
                self.assertNotIn("https://", message)
                self.assertEqual(len(calls), 3)
                self.assertEqual(sleeps, [1, 2])

    def test_nontransient_http_errors_fail_immediately_without_exposing_secrets(self):
        for status in (400, 401, 403, 404, 501):
            with self.subTest(status=status):
                opener, calls = self.opener([self.http_error(status)])
                sleeps = []
                with self.assertRaises(sync.SyncError) as context:
                    sync.download_image(self.url, opener=opener, sleeper=sleeps.append)
                self.assertIn(f"HTTP {status} after 1 attempt", str(context.exception))
                self.assertNotIn("SECRET", str(context.exception))
                self.assertNotIn("https://", str(context.exception))
                self.assertEqual(len(calls), 1)
                self.assertEqual(sleeps, [])

    def test_oversized_image_response_is_not_retried(self):
        opener, calls = self.opener([b"image"])
        sleeps = []
        with patch.object(sync, "read_bounded", side_effect=sync.SyncError("Image exceeds the size limit")):
            with self.assertRaisesRegex(sync.SyncError, "size limit"):
                sync.download_image(self.url, opener=opener, sleeper=sleeps.append)
        self.assertEqual(len(calls), 1)
        self.assertEqual(sleeps, [])


class ImportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "data").mkdir()
        self.html = page_html()
        (self.root / "photography.html").write_text(self.html, encoding="utf-8")
        self.set_config()
        self.set_manifest()
        self.downloads = []

    def set_config(self, overrides=None, **settings):
        config = {
            "username": "oamekphotography", "api_version": "v27.0", "category_overrides": overrides or {}
        }
        config.update(settings)
        (self.root / "data/instagram-config.json").write_text(json.dumps(config), encoding="utf-8")

    def set_manifest(self, photos=None, pending=None):
        manifest = {"version": 1, "photos": photos or [], "pending": pending or []}
        (self.root / "data/instagram-photos.json").write_text(json.dumps(manifest), encoding="utf-8")
        for item in photos or []:
            path = self.root / item["src"]
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"existing-jpeg")

    def downloader(self, url):
        self.downloads.append(url)
        return b"downloaded-image"

    def optimizer(self, data, path):
        path.write_bytes(b"optimized:" + data)
        return 1200, 1800

    def run_sync(self, api, **kwargs):
        return sync.run(self.root, token="TOKEN", api=api, downloader=self.downloader,
                        optimizer=kwargs.pop("optimizer", self.optimizer),
                        source_preparer=kwargs.pop("source_preparer", lambda *_: None), **kwargs)

    def file_state(self):
        return {str(path.relative_to(self.root)): path.read_bytes() for path in self.root.rglob("*") if path.is_file()}

    def test_carousel_imports_every_image_skips_video_and_deduplicates(self):
        parent = image("100", media_type="CAROUSEL_ALBUM")
        child = image("201", alt_text="Player with the ball")
        other = image("202")
        api = FakeAPI([parent, parent], {"100": [child, child, image("203", media_type="VIDEO"), other]})
        result = self.run_sync(api)
        self.assertEqual({item["id"] for item in result["photos"]}, {"201", "202"})
        self.assertTrue(all(item["post_id"] == "100" for item in result["photos"]))
        self.assertEqual(len(self.downloads), 2)
        self.assertEqual(api.children_requested, ["100"])
        self.assertEqual([item["id"] for item in result["photos"]], ["201", "202"])
        self.assertEqual([item["carousel_position"] for item in result["photos"]], [0, 3])
        self.assertEqual(result["photos"][0]["alt"], "Player with the ball")
        state = self.file_state()
        manifest_mtime = (self.root / "data/instagram-photos.json").stat().st_mtime_ns
        self.run_sync(api)
        self.assertEqual(len(self.downloads), 2)
        self.assertEqual(self.file_state(), state)
        self.assertEqual((self.root / "data/instagram-photos.json").stat().st_mtime_ns, manifest_mtime)
        saved = (self.root / "data/instagram-photos.json").read_text()
        self.assertNotIn("media_url", saved)
        self.assertNotIn("signed.jpg", saved)
        self.assertNotIn("TOKEN", saved)
        self.assertIn('<figure id="curated"><img src="existing.jpg"></figure>', (self.root / "photography.html").read_text())

    def test_carousel_positions_follow_the_api_sequence_and_refresh_without_redownloads(self):
        api = FakeAPI([image("100", media_type="CAROUSEL_ALBUM")],
                      {"100": [image("9"), image("700"), image("40")]})
        result = self.run_sync(api)
        self.assertEqual([p["id"] for p in result["photos"]], ["9", "700", "40"])
        self.assertEqual([p["carousel_position"] for p in result["photos"]], [0, 1, 2])
        api.child_items["100"] = [image("40"), image("9"), image("700")]
        result = self.run_sync(api)
        self.assertEqual([p["id"] for p in result["photos"]], ["40", "9", "700"])
        self.assertEqual(len(self.downloads), 3)
        self.assertEqual(sync.load_manifest(self.root / "data/instagram-photos.json"), result)

    def test_carousel_sequence_controls_display_even_with_legacy_favorite_settings(self):
        self.set_config(featured_photos={"100": ["700", "9"]})
        api = FakeAPI([image("100", media_type="CAROUSEL_ALBUM")],
                      {"100": [image("9"), image("700"), image("40")]})
        result = self.run_sync(api)
        self.assertEqual([p["id"] for p in result["photos"]], ["9", "700", "40"])
        html = (self.root / "photography.html").read_text()
        self.assertEqual(re.findall(r'data-instagram-id="(\d+)"', html), ["9", "700", "40"])
        sync.run(self.root, render_only=True)
        self.assertEqual((self.root / "photography.html").read_text(), html)

    def test_ordering_keeps_post_blocks_newest_first_and_legacy_sequences_stable(self):
        photos = [photo("9", post_id="100", timestamp="2026-10-01T12:00:00Z", carousel_position=0),
                  photo("999", post_id="100", timestamp="2026-10-01T12:00:00Z", carousel_position=1),
                  photo("40", post_id="200", carousel_position=1), photo("700", post_id="200", carousel_position=0)]
        self.assertEqual([p["id"] for p in sync.sorted_photos(photos)], ["700", "40", "9", "999"])
        legacy = [photo("9", post_id="100"), photo("999", post_id="100")]
        self.assertEqual([p["id"] for p in sync.sorted_photos(legacy)], ["9", "999"])

    def test_split_photographs_keep_top_and_bottom_at_the_original_slide_position(self):
        split = photo("9", post_id="100", carousel_position=0, parts=[
            {"part": name, "src": f"{sync.ASSET_DIRECTORY}/9-{name}.png", "width": 1200, "height": 900, "alt": name}
            for name in ("top", "bottom")])
        photos = [split, photo("700", post_id="100", carousel_position=1)]
        html = sync.render_html(self.html, photos)
        self.assertEqual(re.findall(r'data-instagram-id="(\d+)"(?: data-instagram-part="([^"]+)")?', html),
                         [("9", "top"), ("9", "bottom"), ("700", "")])

    def test_manifest_rejects_invalid_carousel_positions(self):
        for position in (True, -1, "first"):
            self.set_manifest([photo(carousel_position=position)])
            with self.subTest(position=position), self.assertRaisesRegex(sync.SyncError, "carousel position"):
                sync.load_manifest(self.root / "data/instagram-photos.json")

    def test_child_overrides_split_a_carousel_and_parent_skip_wins(self):
        self.set_config({"100": "basketball", "201": "hockey", "202": "skip"})
        api = FakeAPI([image("100", media_type="CAROUSEL_ALBUM")],
                      {"100": [image("201"), image("202"), image("203")]})
        result = self.run_sync(api)
        self.assertEqual({item["id"]: item["category"] for item in result["photos"]}, {"201": "hockey", "203": "basketball"})
        self.set_config({"100": "skip", "201": "hockey"})
        api.children_requested = []
        result = self.run_sync(api)
        self.assertEqual(result["photos"], [])
        self.assertEqual(api.children_requested, [])
        self.assertTrue((self.root / f"{sync.ASSET_DIRECTORY}/201.jpg").is_file())

    def test_unknown_photos_are_pending_and_never_default_to_personal(self):
        self.set_manifest([photo()])
        result = self.run_sync(FakeAPI([image(caption="An amazing evening")]))
        self.assertEqual(result["photos"], [])
        self.assertEqual(result["pending"][0]["id"], "101")
        self.assertTrue(result["pending"][0]["reason"])
        self.assertEqual(self.downloads, [])
        self.assertTrue((self.root / f"{sync.ASSET_DIRECTORY}/101.jpg").is_file())
        self.set_config({"101": "personal"})
        result = self.run_sync(FakeAPI([image(caption="An amazing evening")]))
        self.assertEqual(result["pending"], [])
        self.assertEqual(result["photos"][0]["category"], "personal")

    def test_missing_caption_uses_child_alt_and_empty_caption_is_safe(self):
        api = FakeAPI([image("100", caption="", media_type="CAROUSEL_ALBUM")],
                      {"100": [image("201", alt_text="Hockey player skating"), image("202", alt_text="An athlete")]})
        result = self.run_sync(api)
        self.assertEqual(result["photos"][0]["category"], "hockey")
        self.assertEqual(result["photos"][0]["alt"], "Hockey player skating")
        self.assertEqual(result["pending"][0]["id"], "202")
        self.assertEqual(result["pending"][0]["post_id"], "100")
        self.assertEqual(result["pending"][0]["caption"], "An athlete")

    def test_child_alt_only_resolves_unknown_captions_not_explicit_conflicts(self):
        result = self.run_sync(FakeAPI([image(caption="What a night!", alt_text="Basketball player dunking")]))
        self.assertEqual(result["photos"][0]["category"], "basketball")
        result = self.run_sync(FakeAPI([image(caption="basketball and hockey", alt_text="Basketball player dunking")]))
        self.assertEqual(result["photos"], [])
        self.assertEqual(len(result["pending"]), 1)

    def test_parent_skip_clears_pending_carousel_children(self):
        self.set_manifest(pending=[{"id": "201", "post_id": "100", "caption": "An athlete", "permalink": LINK,
                                    "reason": sync.UNKNOWN_CATEGORY_REASON}])
        self.set_config({"100": "skip"})
        result = self.run_sync(FakeAPI([image("100", media_type="CAROUSEL_ALBUM")]))
        self.assertEqual(result["pending"], [])

    def test_history_is_retained_when_api_does_not_return_it(self):
        self.set_manifest([photo("90")])
        result = self.run_sync(FakeAPI([image("101")]))
        self.assertEqual({item["id"] for item in result["photos"]}, {"90", "101"})

    def test_caption_category_and_alt_updates_without_redownload(self):
        self.set_manifest([photo()])
        result = self.run_sync(FakeAPI([image(caption="#portfolio_hockey", alt_text="Updated hockey alt")]))
        self.assertEqual(result["photos"][0]["category"], "hockey")
        self.assertEqual(result["photos"][0]["alt"], "Updated hockey alt")
        self.assertEqual(self.downloads, [])

    def test_game_metadata_survives_individual_alt_text_and_offline_renders(self):
        self.set_config(game_overrides={"101": {"title": "Wisconsin vs. Denver", "date": "2026-11-02"}})
        result = self.run_sync(FakeAPI([image(caption="A great night #portfolio_basketball", alt_text="Player dunking")]))
        self.assertEqual(result["photos"][0]["game"], {"title": "Wisconsin vs. Denver", "date": "2026-11-02"})
        self.set_config()
        sync.run(self.root, render_only=True)
        rendered = (self.root / "photography.html").read_text()
        self.assertIn('Wisconsin vs. Denver</h3>', rendered)
        self.assertIn('<time datetime="2026-11-02">November 2, 2026</time>', rendered)
        self.assertIn('alt="Player dunking"', rendered)
        self.assertNotIn('November 9, 2026', rendered)

    def test_new_games_automatically_get_caption_headings(self):
        result = self.run_sync(FakeAPI([image(caption="basketball vs. denver - 11/2/26", alt_text="Player dunking")]))
        self.assertEqual(result["photos"][0]["game"]["date"], "2026-11-02")
        rendered = (self.root / "photography.html").read_text()
        self.assertIn('Wisconsin vs. Denver</h3>', rendered)

    def test_games_merge_related_posts_and_sort_by_event_date(self):
        photos = [photo("101", timestamp="2026-11-11T12:00:00Z", game={"title": "Wisconsin vs. Boston", "date": "2026-10-01"}),
                  photo("102", game={"title": "Wisconsin vs. Denver", "date": "2026-11-02"}),
                  photo("103", game={"title": "Wisconsin vs. Denver", "date": "2026-11-02"})]
        rendered = sync.render_html(self.html, photos)
        self.assertEqual(rendered.count('class="photo-game"'), 2)
        self.assertEqual(rendered.count('Wisconsin vs. Denver</h3>'), 1)
        self.assertLess(rendered.index('Wisconsin vs. Denver</h3>'), rendered.index('Wisconsin vs. Boston</h3>'))
        self.assertEqual(rendered.count('data-instagram-id='), 3)
        for game in ({"title": '<script> & "game"', "date": "2026-11-02"},):
            escaped = sync.render_html(self.html, photos[:1], {"101": game})
            self.assertIn('&lt;script&gt; &amp; &quot;game&quot;', escaped)

    def test_hockey_games_on_different_dates_have_separate_galleries(self):
        photos = [photo("101", category="hockey", game={"title": "Wisconsin vs. Boston University", "date": "2026-10-01"}),
                  photo("102", category="hockey", game={"title": "Wisconsin vs. Boston University", "date": "2026-10-02"}),
                  photo("103", category="hockey", game={"title": "Wisconsin vs. Boston University", "date": "2026-10-02"})]
        rendered = sync.render_html(self.html, photos)
        self.assertEqual(rendered.count('class="photo-game"'), 2)
        self.assertEqual(rendered.count('data-instagram-id='), 3)
        self.assertIn('<time datetime="2026-10-01">October 1, 2026</time>', rendered)
        self.assertIn('<time datetime="2026-10-02">October 2, 2026</time>', rendered)

    def test_game_index_refreshes_links_for_imported_and_curated_games(self):
        start, end = '<!-- photography:game-index:start -->', '<!-- photography:game-index:end -->'
        html = self.html.replace('<body>', f'<body><nav>{start}<a href="#obsolete">Old game</a>{end}</nav>')
        curated = ('<section class="photo-game" aria-labelledby="basketball-game-curated">'
                   '<div class="photo-game-heading"><h3 id="basketball-game-curated">Wisconsin vs. UW-Parkside</h3>'
                   '<time datetime="2026-10-10">October 10, 2026</time></div></section>')
        html = html.replace('</body>', curated + '</body>')
        photos = [photo('101', category='hockey', game={"title": "Wisconsin vs. Boston University", "date": "2026-10-01"}),
                  photo('102', category='hockey', game={"title": "Wisconsin vs. Boston University", "date": "2026-10-02"}),
                  photo('103', game={"title": "Wisconsin vs. Denver", "date": "2026-11-02"})]
        rendered = sync.render_html(html, photos)
        index = rendered.split(start)[1].split(end)[0]
        self.assertNotIn('obsolete', index)
        self.assertEqual(index.count('<a href='), 4)
        self.assertIn('October 1, 2026', index)
        self.assertIn('October 2, 2026', index)
        self.assertIn('vs. UW-Parkside', index)
        self.assertNotIn('<h3>', index)
        self.assertLess(index.index('vs. Denver'), index.index('vs. UW-Parkside'))
        self.assertLess(index.index('vs. UW-Parkside'), index.index('vs. Boston University'))
        self.assertCountEqual(re.findall(r'href="#([^"]+)"', index), re.findall(r'<h3 id="([^"]+-game-[^"]+)"', rendered))
        self.assertEqual(sync.render_html(rendered, photos), rendered)
        photos.append(photo('104', game={"title": "Wisconsin vs. Illinois", "date": "2027-01-02"}))
        updated = sync.render_html(rendered, photos).split(start)[1].split(end)[0]
        self.assertEqual(updated.count('<a href='), 5)
        self.assertIn('vs. Illinois', updated)

    def test_broken_game_index_markers_stop_before_network_access(self):
        (self.root / 'photography.html').write_text(self.html.replace('<body>', '<body><!-- photography:game-index:start -->'))
        api = FakeAPI()
        api.verify_account = lambda _: self.fail('Network must not run with broken game index markers')
        with self.assertRaisesRegex(sync.SyncError, 'game index marker pair'):
            self.run_sync(api)

    def enable_game_pages(self):
        html = self.html.replace('<html><body>',
            '<html><head><title>Photography</title></head>'
            '<body class="case-page photography-page photography-index-page">'
            '<main class="case-main">\n<nav>\n<!-- photography:game-index:start -->\n'
            '<!-- photography:game-index:end -->\n</nav>')
        html = html.replace('</body>', '</main></body>')
        (self.root / 'photography.html').write_text(html, encoding='utf-8')

    def test_unified_galleries_sort_events_across_sports_and_preserve_curated_cards(self):
        self.enable_game_pages()
        html = (self.root / 'photography.html').read_text(encoding='utf-8')
        for key in sync.MARKER_KEYS:
            html = re.sub(r'<!-- instagram:' + key + r':start -->.*?<!-- instagram:' + key + r':end -->',
                          '', html, flags=re.DOTALL)
        curated = ('<a class="photo-game-card project" data-curated-gallery id="basketball-game-curated" '
                   'href="curated.html">\n    <div class="photo-game-heading"><h3>Curated game</h3>'
                   '<time datetime="2026-11-11">November 11, 2026</time></div>\n</a>')
        undated = ('<a class="photo-game-card project" data-curated-gallery id="media-day-gallery-curated" '
                   'href="portraits.html"><div class="photo-game-heading"><h3>Portraits</h3></div></a>')
        html = html.replace('</main>', '<!-- photography:galleries:start -->\n' + curated + '\n' + undated +
                            '\n<!-- photography:galleries:end -->\n</main>')
        photos = [photo('101', game={'title': 'Wisconsin vs. Fairfield', 'date': '2026-11-10'},
                        timestamp='2026-11-29T01:00:00Z'),
                  photo('102', category='hockey', game={'title': 'Wisconsin vs. St. Thomas', 'date': '2026-11-14'},
                        timestamp='2026-11-01T01:00:00Z'),
                  photo('103', category='media-day', alt='Team portraits - 11/12/26')]
        pages = {}
        rendered = sync.render_html(html, photos, game_pages=pages)
        parser = sync.GameIndexParser()
        parser.feed(rendered)
        self.assertEqual([game['title'] for game in parser.games],
                         ['Wisconsin vs. St. Thomas', 'Team portraits', 'Curated game',
                          'Wisconsin vs. Fairfield', 'Portraits'])
        self.assertEqual(len(pages), 3)
        index = rendered.split('<!-- photography:game-index:start -->')[1].split('<!-- photography:game-index:end -->')[0]
        self.assertNotIn('<h3>', index)
        self.assertLess(index.index('St. Thomas'), index.index('Team portraits'))
        self.assertLess(index.index('Curated game'), index.index('Fairfield'))
        self.assertEqual(sync.render_html(rendered, photos), rendered)
        photos.append(photo('104', game={'title': 'Wisconsin vs. Illinois', 'date': '2026-11-15'}))
        updated = sync.render_html(rendered, photos)
        parser = sync.GameIndexParser()
        parser.feed(updated)
        self.assertEqual(parser.games[0]['title'], 'Wisconsin vs. Illinois')
        self.assertEqual(len(parser.games), 6)
        self.assertEqual(updated.count('data-curated-gallery'), 2)

    def test_broken_unified_gallery_markers_stop_before_network_access(self):
        (self.root / 'photography.html').write_text(
            '<!-- photography:galleries:start --><!-- photography:galleries:start -->')
        api = FakeAPI()
        api.verify_account = lambda _: self.fail('Network must not run with broken gallery markers')
        with self.assertRaisesRegex(sync.SyncError, 'marker pair for galleries'):
            self.run_sync(api)

    def test_game_cards_link_to_complete_pages_with_carousel_order_and_first_cover(self):
        self.enable_game_pages()
        index_path = self.root / 'photography.html'
        index_path.write_bytes(index_path.read_text(encoding='utf-8').replace('\n', '\r\n').encode('utf-8'))
        parent = image('100', caption='Basketball vs. Denver - 11/2/26', media_type='CAROUSEL_ALBUM')
        self.run_sync(FakeAPI([parent], {'100': [image('203'), image('201'), image('202')]}))
        html = (self.root / 'photography.html').read_text(encoding='utf-8')
        filename = 'photography-basketball-game-2026-11-02-wisconsin-vs-denver.html'
        page = (self.root / filename).read_text(encoding='utf-8')
        self.assertNotIn(b'\r\n', (self.root / filename).read_bytes())
        self.assertEqual(index_path.read_bytes().count(b'\n'), index_path.read_bytes().count(b'\r\n'))
        self.assertEqual(html.count('class="photo-game-card project"'), 1)
        self.assertIn('data-no-lightbox src="assets/photography/web/instagram/203.jpg"', html)
        self.assertNotIn('src="assets/photography/web/instagram/201.jpg"', html)
        self.assertEqual(html.count(f'href="{filename}"'), 2)  # card and Find a game
        self.assertIn('3 photos', html)
        self.assertEqual(re.findall(r'data-instagram-id="(\d+)"', page), ['203', '201', '202'])
        self.assertIn('photography.html#basketball-game-2026-11-02-wisconsin-vs-denver', page)
        self.assertIn('class="case-page photography-page photography-game-page"', page)
        self.assertIn('<script src="photography.js">', page)
        self.assertIn('<script src="script.js">', page)
        self.assertNotIn('data-no-lightbox', page)
        self.assertEqual(page.count('loading="eager"'), 1)

    def test_later_post_updates_same_game_page_and_offline_render_is_idempotent(self):
        self.enable_game_pages()
        caption = 'Basketball vs. Denver - 11/2/26'
        self.run_sync(FakeAPI([image('101', caption=caption)]))
        filename = 'photography-basketball-game-2026-11-02-wisconsin-vs-denver.html'
        self.run_sync(FakeAPI([image('102', caption=caption, timestamp='2026-11-10T12:00:00Z')]))
        self.assertEqual([path.name for path in self.root.glob('photography-*-game-*.html')], [filename])
        page = (self.root / filename).read_text(encoding='utf-8')
        self.assertEqual(re.findall(r'data-instagram-id="(\d+)"', page), ['102', '101'])
        self.assertIn('2 photos', (self.root / 'photography.html').read_text(encoding='utf-8'))
        state = self.file_state()
        sync.run(self.root, render_only=True)
        self.assertEqual(self.file_state(), state)

    def test_portfolio_only_game_photos_survive_new_posts_and_offline_renders(self):
        self.enable_game_pages()
        filename = 'photography-hockey-game-2026-11-15-wisconsin-vs-st-thomas.html'
        figures = []
        for index in range(3):
            source = f'assets/photography/web/hockey/extra-{index}.jpg'
            path = self.root / source
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'portfolio-only-photo')
            pin = 'data-gallery-first data-gallery-cover ' if index == 1 else ''
            figures.append(f'<figure {pin}data-game-title="Wisconsin vs. St. Thomas" data-photo-date="2026-11-15"><img src="{source}" alt="Portfolio photograph {index}" width="1800" height="1200" loading="lazy"></figure>')
        (self.root / 'data' / filename).write_text('\n'.join(figures), encoding='utf-8')
        self.run_sync(FakeAPI([image('101', caption='Hockey vs. St. Thomas - 11/14/26')]))
        page = (self.root / filename).read_text(encoding='utf-8')
        self.assertIn('datetime="2026-11-15"', page)
        self.assertEqual(page.count('<figure'), 3)
        parent = image('100', caption='Hockey vs. St. Thomas - 11/15/26', media_type='CAROUSEL_ALBUM')
        self.run_sync(FakeAPI([parent], {'100': [image(str(200 + i)) for i in range(9)]}))
        page = (self.root / filename).read_text(encoding='utf-8')
        self.assertEqual(page.count('<figure'), 12)
        self.assertIn('12 photos', (self.root / 'photography.html').read_text(encoding='utf-8'))
        first = re.search(r'<figure\b[^>]*>.*?</figure>', page, re.DOTALL)[0]
        self.assertIn('extra-1.jpg', first)
        self.assertIn('loading="eager"', first)
        cover = re.search(r'<div class="photo-game-cover">.*?</div>',
                          (self.root / 'photography.html').read_text(encoding='utf-8'), re.DOTALL)[0]
        self.assertIn('extra-1.jpg', cover)
        other_page = (self.root / filename.replace('2026-11-15', '2026-11-14')).read_text(encoding='utf-8')
        self.assertEqual(other_page.count('<figure'), 1)
        self.assertNotIn('extra-0.jpg', other_page)
        self.assertEqual(len(json.loads((self.root / 'data/instagram-photos.json').read_text())['photos']), 10)
        for index, figure in enumerate(figures):
            expected = figure.replace('loading="lazy"', 'loading="eager"') if index == 1 else figure
            self.assertEqual(page.count(expected), 1)
        state = self.file_state()
        sync.run(self.root, render_only=True)
        self.assertEqual(self.file_state(), state)
        from package_pages import package_site
        (self.root / 'index.html').write_text('<html></html>')
        output = self.root / 'public-site'
        package_site(self.root, output)
        for index in range(3):
            self.assertTrue((output / f'assets/photography/web/hockey/extra-{index}.jpg').is_file())

    def test_saved_carousel_crops_and_splits_survive_api_import_without_duplicates(self):
        self.enable_game_pages()
        filename = 'photography-hockey-game-2026-11-15-wisconsin-vs-st-thomas.html'
        src = f'{sync.ASSET_DIRECTORY}/101.jpg'
        self.set_manifest([photo('101', category='hockey', permalink='https://www.instagram.com/p/OLDER/',
                                 game={'title': 'Wisconsin vs. St. Thomas', 'date': '2026-11-14'})])
        # A saved split slide has two figures at the same carousel position.
        figures = [f'<figure data-game-title="Wisconsin vs. St. Thomas" data-instagram-post-url="{LINK}" data-instagram-position="{position}" data-photo-date="2026-11-15"><img src="{src}" alt="Saved slide" width="1200" height="1800"></figure>'
                   for position in (0, 1, 1)]
        (self.root / 'data' / filename).write_text('\n'.join(figures), encoding='utf-8')
        sync.run(self.root, render_only=True)
        page = (self.root / filename).read_text(encoding='utf-8')
        self.assertEqual(page.count('data-instagram-post-url='), 3)
        self.assertEqual(page.count('<figure'), 3)
        parent = image('100', caption='Hockey vs. St. Thomas - 11/15/26', media_type='CAROUSEL_ALBUM')
        self.run_sync(FakeAPI([parent], {'100': [image('201'), image('202')]}))
        page = (self.root / filename).read_text(encoding='utf-8')
        self.assertEqual(page.count('data-instagram-post-url='), 3)
        self.assertEqual(page.count('<figure'), 3)
        self.assertNotIn('data-instagram-id="201"', page)
        self.assertNotIn('data-instagram-id="202"', page)
        state = self.file_state()
        sync.run(self.root, render_only=True)
        self.assertEqual(self.file_state(), state)

    def test_invalid_game_extras_stop_before_network_or_writes(self):
        (self.root / 'data/photography-hockey-game-example.html').write_text('Missing photographs')
        state = self.file_state()
        api = FakeAPI()
        api.verify_account = lambda _: self.fail('Network must not run with invalid portfolio-only photographs')
        with self.assertRaisesRegex(sync.SyncError, 'must contain'):
            self.run_sync(api)
        self.assertEqual(self.file_state(), state)

    def test_game_extras_cannot_include_photographs_from_another_game_date(self):
        (self.root / 'data/photography-hockey-game-2026-11-14-wisconsin-vs-st-thomas.html').write_text(
            '<figure data-photo-date="2026-11-15"><img src="extra.jpg"></figure>')
        state = self.file_state()
        api = FakeAPI()
        api.verify_account = lambda _: self.fail('Network must not run with mixed game dates')
        with self.assertRaisesRegex(sync.SyncError, 'different game date'):
            self.run_sync(api)
        self.assertEqual(self.file_state(), state)

    def test_split_photographs_stay_in_order_on_game_page(self):
        self.enable_game_pages()
        game = {'title': 'Wisconsin vs. Denver', 'date': '2026-11-02'}
        photos = [photo('101', game=game, parts=[
            {'part': part, 'src': f'{sync.ASSET_DIRECTORY}/101-{part}.png',
             'width': 1800, 'height': 1200, 'alt': f'The {part} photograph'}
            for part in ('top', 'bottom')]), photo('102', game=game)]
        pages = {}
        html = sync.render_html((self.root / 'photography.html').read_text(encoding='utf-8'), photos, {}, pages)
        self.assertIn('3 photos', html)
        self.assertIn('101-top.png', html)
        self.assertNotIn('101-bottom.png', html)
        page = next(iter(pages.values()))
        self.assertLess(page.index('101-top.png', page.index('<main')), page.index('101-bottom.png'))
        self.assertLess(page.index('101-bottom.png'), page.index('102.jpg'))
        self.assertEqual(page.count('class="instagram-photo instagram-photo-horizontal"'), 2)

    def test_hockey_game_keeps_its_url_when_another_game_is_added(self):
        photos = [photo('101', category='hockey', game={'title': 'Wisconsin vs. Boston', 'date': '2026-10-02'})]
        first = '\n'.join(sync.render_game_groups(photos, 'hockey', {}))
        photos.insert(0, photo('102', category='hockey', game={'title': 'Wisconsin vs. Boston', 'date': '2026-10-01'}))
        second = '\n'.join(sync.render_game_groups(photos, 'hockey', {}))
        sections = sync.GAME_SECTION.findall(second)
        self.assertEqual(len(sections), 2)
        self.assertEqual(sync.game_details(first)[1], sync.game_details(sections[0])[1])
        self.assertNotEqual(sync.game_details(sections[0])[1], sync.game_details(sections[1])[1])
        self.assertIn('October 1', sync.render_game_card(sections[1]))
        self.assertIn('1 photo', sync.render_game_card(sections[1]))

    def test_failed_page_save_restores_all_portfolio_files(self):
        self.enable_game_pages()
        original = self.file_state()
        original_write = sync.atomic_write
        def fail_index(path, data):
            if path.name == 'photography.html':
                raise OSError('Simulated interrupted save')
            original_write(path, data)
        with patch.object(sync, 'atomic_write', side_effect=fail_index):
            with self.assertRaisesRegex(sync.SyncError, 'previous portfolio files were restored'):
                self.run_sync(FakeAPI([image('101', caption='Basketball vs. Denver - 11/2/26')]))
        self.assertEqual(self.file_state(), original)

    def test_personal_collection_combines_orientations_in_carousel_order(self):
        self.enable_game_pages()
        photos = [photo(str(201 + position), category='personal', post_id='100',
                        carousel_position=position, width=width, height=height,
                        alt='views of san francisco - 12/23/25 #portfolio_personal')
                  for position, (width, height) in enumerate([(1800, 1200), (1200, 1800), (1800, 1200)])]
        pages = {}
        html = sync.render_html((self.root / 'photography.html').read_text(encoding='utf-8'), photos, {}, pages)
        self.assertEqual(list(pages), ['photography-personal-gallery-collection.html'])
        page = pages['photography-personal-gallery-collection.html']
        self.assertIn('Personal Photography', html)
        self.assertNotIn('photo-gallery-date', page)
        self.assertIn('<p class="case-kicker">Photography</p>', page)
        self.assertIn('3 photos', html)
        self.assertIn('data-no-lightbox src="assets/photography/web/instagram/201.jpg"', html)
        self.assertNotIn('202.jpg', html)
        self.assertEqual(re.findall(r'data-instagram-id="(\d+)"', page), ['201', '202', '203'])
        wide = html.split('<!-- instagram:personal-wide:start -->')[1].split('<!-- instagram:personal-wide:end -->')[0]
        self.assertFalse(wide.strip())

    def test_media_and_personal_pages_are_written_and_refreshed_by_sync(self):
        self.enable_game_pages()
        for category, caption in [('media-day', 'Portraits #portfolio_media_day'), ('personal', 'A lake #portfolio_personal')]:
            with self.subTest(category=category):
                parent = image('100', caption=caption, media_type='CAROUSEL_ALBUM')
                self.run_sync(FakeAPI([parent], {'100': [image('201'), image('202')]}))
                target = f'{category}-gallery-100' if category == 'media-day' else 'personal-gallery-collection'
                filename = f'photography-{target}.html'
                self.assertTrue((self.root / filename).is_file())
                # A new slide in the same post refreshes that page and its cover count.
                self.run_sync(FakeAPI([parent], {'100': [image('201'), image('202'), image('203')]}))
                page = (self.root / filename).read_text(encoding='utf-8')
                self.assertEqual(re.findall(r'data-instagram-id="(\d+)"', page), ['201', '202', '203'])
                self.assertIn('3 photos', (self.root / 'photography.html').read_text(encoding='utf-8'))
                self.assertIn(f'photography.html#{target}', page)
                stable = self.file_state()
                sync.run(self.root, render_only=True)
                self.assertEqual(self.file_state(), stable)

    def test_media_day_preserves_description_and_portrait_captions(self):
        self.enable_game_pages()
        section = ('<section class="photo-game" aria-labelledby="media-day-gallery-curated">'
                   '<div class="photo-game-heading"><h3>Mega Media Day</h3></div>'
                   '<figure><img src="assets/portrait.jpg" alt="Athlete portrait" loading="lazy">'
                   '<figcaption>Track &amp; Field</figcaption></figure></section>')
        intro = '<p class="case-section-description media-day-description">The story of the shoot.</p>'
        filename, page = sync.render_game_page((self.root / 'photography.html').read_text(encoding='utf-8'), section, intro)
        self.assertEqual(filename, 'photography-media-day-gallery-curated.html')
        self.assertIn('<p class="case-kicker">Photography</p>', page)
        self.assertIn(intro, page)
        self.assertIn('<figcaption>Track &amp; Field</figcaption>', page)
        self.assertNotIn('data-lightbox-caption="false"', page)
        self.assertNotIn('photo-gallery-date', page)

    def test_all_personal_posts_and_curated_photos_share_one_persistent_gallery(self):
        self.enable_game_pages()
        index_path = self.root / 'photography.html'
        html = index_path.read_text(encoding='utf-8').replace('<main class="case-main">',
            '<main class="case-main"><!-- photography:curated-personal -->')
        index_path.write_text(html, encoding='utf-8')
        curated = '<figure><img src="assets/personal-curated.jpg" alt="Original photo" width="1200" height="1800" loading="lazy"></figure>'
        source = self.root / 'data/photography-personal.html'
        source.write_text(curated, encoding='utf-8')
        for media_id, caption in [('101', 'A lake #portfolio_personal'), ('102', 'A city #portfolio_personal')]:
            self.run_sync(FakeAPI([image(media_id, caption=caption)]))
        files = list(self.root.glob('photography-personal-*.html'))
        self.assertEqual([path.name for path in files], ['photography-personal-gallery-collection.html'])
        page = files[0].read_text(encoding='utf-8')
        self.assertEqual(re.findall(r'data-instagram-id="(\d+)"', page), ['101', '102'])
        self.assertIn(curated, page)
        self.assertIn('3 photos', index_path.read_text(encoding='utf-8'))
        self.assertLess(page.index('102.jpg', page.index('<main')), page.index('personal-curated.jpg'))
        self.assertEqual(source.read_text(encoding='utf-8'), curated)
        stable = self.file_state()
        sync.run(self.root, render_only=True)
        self.assertEqual(self.file_state(), stable)

    def test_missing_curated_personal_source_stops_before_network_or_writes(self):
        self.enable_game_pages()
        path = self.root / 'photography.html'
        path.write_text(path.read_text(encoding='utf-8') + '<!-- photography:curated-personal -->', encoding='utf-8')
        original = self.file_state()
        api = FakeAPI()
        api.verify_account = lambda _: self.fail('The source must be validated before contacting Instagram')
        with self.assertRaisesRegex(sync.SyncError, 'data/photography-personal.html'):
            self.run_sync(api)
        self.assertEqual(self.file_state(), original)

    def test_pinned_personal_post_stays_first_and_merges_curated_and_split_slides(self):
        self.enable_game_pages()
        curated = ('<figure data-gallery-cover data-gallery-first-post="100" data-instagram-post-id="100" data-instagram-position="0">'
                   '<img src="assets/cover.jpg" alt="Cover" width="1200" height="1800" loading="lazy"></figure>'
                   '<figure><img src="assets/other.jpg" alt="Another photograph" width="1200" height="1800" loading="lazy"></figure>'
                   '<figure data-instagram-post-id="100" data-instagram-position="2">'
                   '<img src="assets/last-slide.jpg" alt="Last slide" width="1200" height="1800" loading="lazy"></figure>')
        photos = [photo('201', category='personal', post_id='200', timestamp='2026-11-10T12:00:00Z'),
                  photo('101', category='personal', post_id='100', carousel_position=1, parts=[
                      {'part': part, 'src': f'{sync.ASSET_DIRECTORY}/101-{part}.png',
                       'width': 1800, 'height': 1200, 'alt': part}
                      for part in ('top', 'bottom')])]
        for newer_post in (False, True):
            if newer_post:
                photos.insert(0, photo('301', category='personal', post_id='300', timestamp='2026-11-11T12:00:00Z'))
            pages = {}
            html = sync.render_html((self.root / 'photography.html').read_text(encoding='utf-8'), photos, {}, pages, curated)
            page = pages['photography-personal-gallery-collection.html']
            sources = re.findall(r'<img\b[^>]*\bsrc="([^"]+)"', page)
            self.assertEqual(sources[:4], ['assets/cover.jpg', f'{sync.ASSET_DIRECTORY}/101-top.png',
                                         f'{sync.ASSET_DIRECTORY}/101-bottom.png', 'assets/last-slide.jpg'])
            self.assertEqual(sources[4:], ([f'{sync.ASSET_DIRECTORY}/301.jpg'] if newer_post else [])
                             + [f'{sync.ASSET_DIRECTORY}/201.jpg', 'assets/other.jpg'])
            self.assertIn('data-no-lightbox src="assets/cover.jpg"', html)

    def test_collection_titles_escape_caption_markup_and_do_not_invent_dates(self):
        self.enable_game_pages()
        pages = {}
        html = sync.render_html((self.root / 'photography.html').read_text(encoding='utf-8'),
            [photo(category='personal', alt='Travel <script>alert(1)</script> & friends')], {}, pages)
        page = next(iter(pages.values()))
        self.assertIn('Travel &lt;script&gt;alert(1)&lt;/script&gt; &amp; friends', html)
        self.assertIn('Travel &lt;script&gt;alert(1)&lt;/script&gt; &amp; friends', page)
        self.assertNotIn('<script>alert(1)</script>', html + page)
        self.assertNotIn('photo-gallery-date', page)
        self.assertEqual(sync.collection_from_caption('#portfolio_media_day', 'media-day'), ('Media Day', ''))
        self.assertEqual(sync.collection_from_caption('A trip - 2/30/26', 'personal')[1], '')

    def test_hockey_series_keep_different_weekends_opponents_and_weekdays_separate(self):
        for first, second in [
            (("Boston", "2026-10-02"), ("Boston", "2026-10-09")),
            (("Boston", "2026-10-02"), ("Minnesota State", "2026-10-03")),
            (("Boston", "2026-10-05"), ("Boston", "2026-10-06")),
        ]:
            with self.subTest(first=first, second=second):
                photos = [photo(str(index), category="hockey", game={"title": f"Wisconsin vs. {title}", "date": event_date})
                          for index, (title, event_date) in enumerate((first, second), 101)]
                self.assertEqual(sync.render_html(self.html, photos).count('class="photo-game"'), 2)
        photos = [photo("101", game={"title": "Wisconsin vs. Denver", "date": "2026-10-02"}),
                  photo("102", game={"title": "Wisconsin vs. Denver", "date": "2026-10-03"})]
        self.assertEqual(sync.render_html(self.html, photos).count('class="photo-game"'), 2)

    def test_hockey_games_stay_separate_across_month_year_boundaries_and_nonconsecutive_days(self):
        for dates in [
            ("2026-10-31", "2026-11-01"),
            ("2026-12-31", "2027-01-01"),
            ("2026-10-16", "2026-10-18"),
        ]:
            with self.subTest(dates=dates):
                photos = [photo(str(index), category="hockey", game={"title": "Wisconsin vs. Boston", "date": event_date})
                          for index, event_date in enumerate(dates, 101)]
                rendered = sync.render_html(self.html, photos)
                self.assertEqual(rendered.count('class="photo-game"'), 2)
                for event_date in dates:
                    self.assertIn(f'<time datetime="{event_date}">', rendered)

    def test_api_or_download_failure_preserves_all_files(self):
        original = self.file_state()
        api = FakeAPI()
        api.media = lambda _: (_ for _ in ()).throw(sync.SyncError("API failed"))
        with self.assertRaises(sync.SyncError):
            self.run_sync(api)
        self.assertEqual(self.file_state(), original)
        calls = []
        def fail_second(data, path):
            calls.append(path)
            if len(calls) == 2:
                raise sync.SyncError("Image failed")
            return self.optimizer(data, path)
        with self.assertRaises(sync.SyncError):
            self.run_sync(FakeAPI([image("101"), image("102")]), optimizer=fail_second)
        self.assertEqual(self.file_state(), original)
        def failed_download(url):
            raise sync.SyncError("An Instagram image could not be downloaded (HTTP 503 after 3 attempts).")
        with self.assertRaisesRegex(sync.SyncError, "Instagram media 101:.*HTTP 503"):
            sync.run(self.root, token="TOKEN", api=FakeAPI([image("101")]),
                     downloader=failed_download, optimizer=self.optimizer)
        self.assertEqual(self.file_state(), original)

    def test_markers_are_validated_before_network_or_write(self):
        (self.root / "photography.html").write_text(self.html.replace("<!-- instagram:hockey:end -->", ""))
        original = self.file_state()
        api = FakeAPI()
        api.verify_account = lambda _: self.fail("API must not run before marker validation")
        with self.assertRaisesRegex(sync.SyncError, "marker pair"):
            self.run_sync(api)
        self.assertEqual(self.file_state(), original)

    def test_offline_render_preserves_curated_content_and_crlf(self):
        (self.root / "photography.html").write_bytes(page_html("\r\n").encode())
        sync.run(self.root, render_only=True)
        self.assertEqual((self.root / "photography.html").read_bytes(), page_html("\r\n").encode())
        self.set_manifest([photo(alt='Basketball "action" <script>alert(1)</script> & fans')])
        sync.run(self.root, render_only=True)
        rendered = (self.root / "photography.html").read_bytes()
        self.assertIn(b"&quot;action&quot; &lt;script&gt;alert(1)&lt;/script&gt; &amp; fans", rendered)
        self.assertNotIn(b"<script>", rendered)
        self.assertEqual(rendered.count(b"\n"), rendered.count(b"\r\n"))
        state = self.file_state()
        sync.run(self.root, render_only=True)
        self.assertEqual(self.file_state(), state)

    def test_render_routes_orientation_sorts_newest_and_spans_sports_landscapes(self):
        photos = [photo("101", timestamp="2026-10-01T01:00:00Z"), photo("102", width=1800, height=1200),
                  photo("103", category="personal", width=1800, height=1200), photo("104", category="personal")]
        rendered = sync.render_html(self.html, photos)
        basketball = rendered.split("<!-- instagram:basketball:start -->")[1].split("<!-- instagram:basketball:end -->")[0]
        self.assertLess(basketball.index('data-instagram-id="102"'), basketball.index('data-instagram-id="101"'))
        self.assertIn('class="instagram-photo instagram-photo-horizontal"', basketball)
        wide = rendered.split("<!-- instagram:personal-wide:start -->")[1].split("<!-- instagram:personal-wide:end -->")[0]
        vertical = rendered.split("<!-- instagram:personal-vertical:start -->")[1].split("<!-- instagram:personal-vertical:end -->")[0]
        self.assertIn('data-instagram-id="103"', wide)
        self.assertIn('data-instagram-id="104"', vertical)

    def test_no_token_exits_nonzero_with_actionable_message(self):
        stderr = StringIO()
        with patch.dict(os.environ, {}, clear=True), redirect_stderr(stderr):
            result = sync.main(["--root", str(self.root)])
        self.assertEqual(result, 1)
        self.assertIn("INSTAGRAM_ACCESS_TOKEN", stderr.getvalue())

    def test_malformed_token_cli_error_never_exposes_credentials(self):
        stderr = StringIO()
        with patch.dict(os.environ, {"INSTAGRAM_ACCESS_TOKEN": "VERY_SECRET\nTOKEN"}), redirect_stderr(stderr):
            result = sync.main(["--root", str(self.root)])
        self.assertEqual(result, 1)
        self.assertNotIn("VERY_SECRET", stderr.getvalue())
        self.assertNotIn("Traceback", stderr.getvalue())
        self.assertIn("invalid whitespace", stderr.getvalue())

    def test_run_passes_the_configured_login_method_and_account_to_the_api(self):
        self.set_config(login_method="unified", instagram_account_id="42")
        with patch.object(sync, "InstagramAPI", return_value=FakeAPI()) as constructor:
            sync.run(self.root, token="TOKEN")
        constructor.assert_called_once_with("TOKEN", "v27.0", login_method="unified", account_id="42")

    def test_unified_username_or_account_id_mismatch_preserves_all_files(self):
        self.set_config(login_method="unified", instagram_account_id="42")
        original = self.file_state()
        for identity in ({"id": "42", "username": "other_person"}, {"id": "99", "username": "oamekphotography"}):
            calls = []
            def opener(request, timeout):
                calls.append(request)
                return FakeResponse(identity)
            api = sync.InstagramAPI("TOKEN", opener=opener, login_method="unified", account_id="42")
            with self.subTest(identity_case="username" if identity["id"] == "42" else "account ID"):
                with self.assertRaises(sync.SyncError):
                    self.run_sync(api)
                self.assertEqual(len(calls), 1)
                self.assertEqual(self.file_state(), original)

    def test_github_actions_emits_escaped_safe_error_annotations(self):
        error = sync.api_error({"error": {"message": "SECRET_TOKEN"}}, 401,
                               "Unified Login on graph.facebook.com for configured Instagram account 42")
        stderr = StringIO()
        with patch.dict(os.environ, {"GITHUB_ACTIONS": "true"}), patch.object(sync, "run", side_effect=error), redirect_stderr(stderr):
            result = sync.main(["--root", str(self.root)])
        self.assertEqual(result, 1)
        annotation = next(line for line in stderr.getvalue().splitlines() if line.startswith("::error::"))
        self.assertIn("HTTP 401", annotation)
        self.assertIn("Unified Login", annotation)
        self.assertNotIn("SECRET_TOKEN", stderr.getvalue())
        stderr = StringIO()
        with patch.dict(os.environ, {"GITHUB_ACTIONS": "true"}), patch.object(sync, "run", side_effect=sync.SyncError("10%\r\nRetry")), redirect_stderr(stderr):
            sync.main(["--root", str(self.root)])
        self.assertIn("::error::Instagram sync: 10%25%0D%0ARetry", stderr.getvalue())
        stderr = StringIO()
        with patch.dict(os.environ, {"GITHUB_ACTIONS": "false"}), patch.object(sync, "run", side_effect=error), redirect_stderr(stderr):
            sync.main(["--root", str(self.root)])
        self.assertNotIn("::error::", stderr.getvalue())


class SplitImageTests(unittest.TestCase):
    def setUp(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("Pillow is not installed")
        self.Image = Image
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / "data").mkdir()
        (self.root / "photography.html").write_text(page_html())
        self.source = self.root / f"{sync.ASSET_DIRECTORY}/101.jpg"
        self.source.parent.mkdir(parents=True)
        original = Image.new("RGB", (12, 8))
        original.putdata([(x * 19, y * 31, (x + y) * 12) for y in range(8) for x in range(12)])
        original.save(self.source, "JPEG", quality=95)
        self.config = {"username": "oamekphotography", "image_splits": {
            "101": {"at": 0.5, "alt_top": "Player & teammate", "alt_bottom": "A player on the court"}}}
        self.save_config()
        (self.root / "data/instagram-photos.json").write_text(json.dumps({
            "version": 1, "photos": [photo(width=12, height=8)], "pending": []}))

    def save_config(self):
        (self.root / "data/instagram-config.json").write_text(json.dumps(self.config))

    def state(self):
        return {str(p.relative_to(self.root)): p.read_bytes() for p in self.root.rglob("*") if p.is_file()}

    def test_offline_split_produces_two_lossless_independent_landscape_images(self):
        original_bytes = self.source.read_bytes()
        result = sync.run(self.root, render_only=True)
        parts = result["photos"][0]["parts"]
        self.assertEqual([p["part"] for p in parts], ["top", "bottom"])
        with self.Image.open(self.source) as original:
            for part, top in zip(parts, (0, 4)):
                with self.Image.open(self.root / part["src"]) as extracted:
                    self.assertEqual(extracted.format, "PNG")
                    self.assertEqual(extracted.size, (12, 4))
                    self.assertEqual(extracted.tobytes(), original.crop((0, top, 12, top + 4)).tobytes())
        self.assertEqual(self.source.read_bytes(), original_bytes)
        html = (self.root / "photography.html").read_text()
        self.assertNotIn('src="assets/photography/web/instagram/101.jpg"', html)
        self.assertEqual(html.count('class="instagram-photo instagram-photo-horizontal"'), 2)
        self.assertIn('data-instagram-part="top"', html)
        self.assertIn('data-instagram-part="bottom"', html)
        self.assertIn('alt="Player &amp; teammate"', html)
        self.assertIn('id="curated"', html)
        stable = self.state()
        sync.run(self.root, render_only=True)
        self.assertEqual(self.state(), stable)

    def test_trimmed_exports_preserve_pixels_and_survive_sync_and_missing_file(self):
        self.config["image_splits"]["101"]["trim_rows"] = {"top": [0, 1], "bottom": [1, 1]}
        self.save_config()
        original_bytes = self.source.read_bytes()
        # Cache the native source, as with a previously imported Instagram pair.
        native = self.source.with_name("101-source.png")
        with self.Image.open(self.source) as original:
            original.save(native, "PNG")
        saved = photo(width=12, height=8, split_source={
            "src": f"{sync.ASSET_DIRECTORY}/101-source.png", "width": 12, "height": 8})
        (self.root / "data/instagram-photos.json").write_text(json.dumps({
            "version": 1, "photos": [saved], "pending": []}))
        native_bytes = native.read_bytes()
        api = FakeAPI([image()])
        def no_download(_):
            self.fail("The cached source must be reused for trimmed exports")
        result = sync.run(self.root, token="TOKEN", api=api, downloader=no_download)
        with self.Image.open(native) as original:
            for part, bounds in zip(result["photos"][0]["parts"], ((0, 0, 12, 3), (0, 5, 12, 7))):
                with self.Image.open(self.root / part["src"]) as exported:
                    self.assertEqual(exported.tobytes(), original.crop(bounds).tobytes())
                    self.assertEqual(exported.size, (part["width"], part["height"]))
        self.assertEqual(self.source.read_bytes(), original_bytes)
        self.assertEqual(native.read_bytes(), native_bytes)
        sync.load_manifest(self.root / "data/instagram-photos.json")
        stable = self.state()
        sync.run(self.root, render_only=True)
        self.assertEqual(self.state(), stable)
        # Authenticated sync rebuilds manifest key order; the saved crops stay identical.
        synced = sync.run(self.root, token="TOKEN", api=api, downloader=no_download)
        self.assertEqual(synced, result)
        stable = self.state()
        (self.root / f"{sync.ASSET_DIRECTORY}/101-bottom.png").unlink()
        sync.run(self.root, token="TOKEN", api=api, downloader=no_download)
        self.assertEqual(self.state(), stable)

    def test_invalid_trim_settings_preserve_existing_files(self):
        for trims in (None, {"left": [0, 1]}, {"top": [True, 0]}, {"top": [-1, 0]},
                      {"top": [0]}, {"top": [0, 1.5]}, {"top": [2, 2]}):
            self.config["image_splits"]["101"]["trim_rows"] = trims
            self.save_config()
            original = self.state()
            with self.subTest(trims=trims), self.assertRaisesRegex(sync.SyncError, "trim_rows"):
                sync.run(self.root, render_only=True)
            self.assertEqual(self.state(), original)

    def test_trimmed_manifest_rejects_unaccounted_or_misplaced_rows(self):
        self.config["image_splits"]["101"]["trim_rows"] = {"top": [0, 1]}
        self.save_config()
        result = sync.run(self.root, render_only=True)
        manifest_path = self.root / "data/instagram-photos.json"
        for first, last in (([0, 0], [0, 0]), ([0, 0], [1, 0]), ([0, -1], [0, 0])):
            result["photos"][0]["parts"][0]["trim_rows"] = first
            result["photos"][0]["parts"][1]["trim_rows"] = last
            manifest_path.write_text(json.dumps(result))
            with self.subTest(first=first, last=last), self.assertRaises(sync.SyncError):
                sync.load_manifest(manifest_path)

    def test_future_sync_keeps_parts_without_redownloading_source_and_restores_missing_part(self):
        api = FakeAPI([image()])
        def unexpected_download(_):
            raise AssertionError("A saved source image should not be downloaded again")
        sync.run(self.root, token="TOKEN", api=api, downloader=lambda _: self.source.read_bytes())
        stable = self.state()
        (self.root / f"{sync.ASSET_DIRECTORY}/101-bottom.png").unlink()
        result = sync.run(self.root, token="TOKEN", api=api, downloader=unexpected_download)
        self.assertEqual(len(result["photos"]), 1)
        self.assertEqual(len(result["photos"][0]["parts"]), 2)
        self.assertEqual(self.state(), stable)

    def test_invalid_split_and_corrupt_source_preserve_files(self):
        self.config["image_splits"]["101"]["at"] = 1
        self.save_config()
        original = self.state()
        with self.assertRaisesRegex(sync.SyncError, "split"):
            sync.run(self.root, render_only=True)
        self.assertEqual(self.state(), original)
        self.config["image_splits"]["101"]["at"] = 0.5
        self.save_config()
        self.source.write_bytes(b"corrupt-jpeg")
        original = self.state()
        with self.assertRaisesRegex(sync.SyncError, "Could not split"):
            sync.run(self.root, render_only=True)
        self.assertEqual(self.state(), original)

    def test_manifest_rejects_split_part_outside_its_media_paths(self):
        result = sync.run(self.root, render_only=True)
        result["photos"][0]["parts"][0]["src"] = "../../private.png"
        (self.root / "data/instagram-photos.json").write_text(json.dumps(result))
        with self.assertRaisesRegex(sync.SyncError, "invalid split image part"):
            sync.load_manifest(self.root / "data/instagram-photos.json")

    def test_automatic_import_splits_before_resizing_and_preserves_every_source_pixel(self):
        from PIL import ImageDraw
        original = self.Image.new("RGB", (2400, 3200), (12, 32, 64))
        original.paste((230, 200, 180), (0, 1600, 2400, 3200))
        draw = ImageDraw.Draw(original)
        draw.line((17, 20, 2200, 1500), fill=(59, 91, 157), width=3)
        draw.line((17, 1620, 2200, 3100), fill=(137, 91, 59), width=3)
        original.putpixel((15, 24), (11, 23, 57))
        exif = self.Image.Exif()
        exif[270] = "Private camera metadata"
        data = BytesIO()
        original.save(data, "PNG", exif=exif)
        self.config["image_splits"] = {}
        self.save_config()
        (self.root / "data/instagram-photos.json").write_text(json.dumps({"version": 1, "photos": [], "pending": []}))
        result = sync.run(self.root, token="TOKEN", api=FakeAPI([image()]), downloader=lambda _: data.getvalue())
        imported = result["photos"][0]
        self.assertEqual((imported["width"], imported["height"]), (1350, 1800))
        self.assertEqual(imported["split_at"], 0.5)
        self.assertEqual((imported["split_source"]["width"], imported["split_source"]["height"]), (2400, 3200))
        with self.Image.open(self.root / imported["split_source"]["src"]) as source:
            self.assertEqual(source.tobytes(), original.tobytes())
            self.assertEqual(dict(source.getexif()), {})
        for part, top in zip(imported["parts"], (0, 1600)):
            self.assertEqual((part["width"], part["height"]), (2400, 1600))
            with self.Image.open(self.root / part["src"]) as extracted:
                self.assertEqual(extracted.format, "PNG")
                self.assertEqual(extracted.tobytes(), original.crop((0, top, 2400, top + 1600)).tobytes())
                self.assertEqual(dict(extracted.getexif()), {})
        sync.load_manifest(self.root / "data/instagram-photos.json")
        stable = self.state()
        def no_download(_):
            self.fail("A preserved full-resolution source must be reused")
        sync.run(self.root, token="TOKEN", api=FakeAPI([image()]), downloader=no_download)
        self.assertEqual(self.state(), stable)
        from package_pages import package_site
        (self.root / "index.html").write_text("<html></html>")
        output = self.root / "public-site"
        package_site(self.root, output)
        self.assertFalse((output / imported["split_source"]["src"]).exists())
        self.assertTrue(all((output / part["src"]).is_file() for part in imported["parts"]))

    def test_saved_preview_is_upgraded_once_to_the_full_download_resolution(self):
        original_bytes = self.source.read_bytes()
        source = self.Image.new("RGB", (24, 16), "red")
        source.paste("blue", (0, 8, 24, 16))
        data = BytesIO()
        source.save(data, "PNG")
        downloads = []
        def download(_):
            downloads.append(True)
            return data.getvalue()
        result = sync.run(self.root, token="TOKEN", api=FakeAPI([image()]), downloader=download)
        self.assertEqual(len(downloads), 1)
        self.assertEqual(self.source.read_bytes(), original_bytes)
        self.assertEqual([(part["width"], part["height"]) for part in result["photos"][0]["parts"]], [(24, 8), (24, 8)])
        sync.run(self.root, token="TOKEN", api=FakeAPI([image()]), downloader=download)
        self.assertEqual(len(downloads), 1)
        native = self.root / result["photos"][0]["split_source"]["src"]
        native.unlink()
        sync.run(self.root, token="TOKEN", api=FakeAPI([image()]), downloader=download)
        self.assertEqual(len(downloads), 2)
        self.assertTrue(native.is_file())

    def test_an_image_can_be_explicitly_kept_whole(self):
        sync.run(self.root, render_only=True)
        self.config["image_splits"]["101"] = False
        self.save_config()
        result = sync.run(self.root, render_only=True)
        self.assertNotIn("parts", result["photos"][0])
        self.assertNotIn("split_at", result["photos"][0])
        self.assertIn('src="assets/photography/web/instagram/101.jpg"', (self.root / "photography.html").read_text())

    def test_manifest_rejects_native_source_paths_and_dimensions_outside_the_contract(self):
        for invalid in ({"src": "../../private.png", "width": 2400, "height": 3200},
                        {"src": f"{sync.ASSET_DIRECTORY}/101-source.png", "width": 10000, "height": 10000}):
            saved = photo(width=12, height=8, split_source=invalid)
            (self.root / "data/instagram-photos.json").write_text(json.dumps({"version": 1, "photos": [saved], "pending": []}))
            with self.subTest(invalid=invalid), self.assertRaisesRegex(sync.SyncError, "full-resolution split source"):
                sync.load_manifest(self.root / "data/instagram-photos.json")


class AutomaticSplitDetectionTests(unittest.TestCase):
    def setUp(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("Pillow is not installed")
        self.Image = Image

    def test_recognizes_the_four_confirmed_pairs_and_leaves_other_denver_photos_whole(self):
        root = Path(__file__).resolve().parent.parent
        confirmed = {"18129220813852542", "17917986375496649", "18135895597792877", "17914181052482611"}
        photos = json.loads((root / "data/instagram-photos.json").read_text(encoding="utf-8"))["photos"]
        for photo in photos:
            if "DfnoyjDESkS" not in photo["permalink"] and photo["id"] not in confirmed:
                continue
            with self.subTest(media_id=photo["id"]), self.Image.open(root / photo["src"]) as source:
                self.assertEqual(sync.detect_stacked_photos(source), 900 if photo["id"] in confirmed else None)

    def test_smooth_portraits_landscapes_and_off_center_straight_edges_stay_whole(self):
        cases = [self.Image.new("RGB", (600, 800), "black"),
                 self.Image.linear_gradient("L").resize((600, 800)).convert("RGB"),
                 self.Image.new("RGB", (800, 600), "red")]
        off_center = self.Image.new("RGB", (600, 800), "black")
        off_center.paste("white", (0, 472, 600, 800))
        cases.append(off_center)
        for index, source in enumerate(cases):
            with self.subTest(index=index):
                self.assertIsNone(sync.detect_stacked_photos(source))


class ImageTests(unittest.TestCase):
    def test_real_optimizer_resizes_orients_and_removes_exif(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("Pillow is not installed")
        image = Image.new("RGB", (2400, 1200), "red")
        exif = Image.Exif()
        exif[274] = 6  # EXIF orientation rotates landscape pixels to portrait.
        exif[270] = "Private camera metadata"
        data = BytesIO()
        image.save(data, "JPEG", exif=exif)
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "photo.jpg"
            self.assertEqual(sync.optimize_image(data.getvalue(), output), (900, 1800))
            with Image.open(output) as result:
                self.assertEqual(result.size, (900, 1800))
                self.assertEqual(dict(result.getexif()), {})
                self.assertEqual(result.mode, "RGB")


if __name__ == "__main__":
    unittest.main()
