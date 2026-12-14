from pathlib import Path
import json
import tempfile
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import edit_best_hits as editor


class OrganizerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.page = self.root / "photography-best-hits.html"
        self.home = self.root / "photography.html"
        self.page.write_text('<meta property="og:image" content="old"><div class="case-gallery photo-gallery">'
                             + "\n".join(f'<figure data-source-photo="original-{i}.jpg"><img src="assets/{i}.jpg" alt="Photo {i}" width="100" height="150" loading="lazy"></figure>' for i in range(5))
                             + '</div><p>Keep this gallery text.</p>', encoding="utf-8")
        self.home.write_bytes(b'<p>Keep the introduction.</p>\r\n<div class="photo-best-hits-preview">old cover</div>\r\n')

    def test_saved_order_updates_cover_sharing_image_and_loading_without_losing_metadata(self):
        order = [f"assets/{i}.jpg" for i in (4, 1, 0, 3, 2)]
        new_version = editor.save_order(self.root, order, editor.version(self.page.read_text()))
        page = self.page.read_text()
        self.assertEqual(list(editor.figures_from(page)), order)
        self.assertEqual(new_version, editor.version(page))
        self.assertIn('data-source-photo="original-4.jpg"', page)
        self.assertIn('alt="Photo 4"', page)
        self.assertIn('content="https://connoroamek.me/assets/4.jpg"', page)
        self.assertEqual(page.count('loading="eager"'), 4)
        self.assertIn("Keep this gallery text.", page)
        home = self.home.read_bytes()
        self.assertIn(b"<p>Keep the introduction.</p>\r\n", home)
        self.assertEqual(home.count(b"data-no-lightbox"), 4)
        self.assertIn(b"5 photos", home)
        self.assertLess(home.index(b"assets/4.jpg"), home.index(b"assets/1.jpg"))
        self.assertNotIn(b"assets/2.jpg", home)

    def test_invalid_or_stale_orders_never_change_files(self):
        before = (self.page.read_bytes(), self.home.read_bytes())
        version = editor.version(self.page.read_text())
        for order, base in [(["assets/0.jpg"] * 5, version),
                            (["assets/0.jpg"], version),
                            ([f"assets/{i}.jpg" for i in range(5)], "stale"),
                            (None, version), ([{}, [], 3], version)]:
            with self.subTest(order=order, base=base), self.assertRaises(ValueError):
                editor.save_order(self.root, order, base)
            self.assertEqual((self.page.read_bytes(), self.home.read_bytes()), before)

    def test_http_save_requires_local_origin_and_session_token(self):
        server = editor.create_server(self.root, 0)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(server.server_close)
        self.addCleanup(worker.join, 2)
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_port}"
        body = json.dumps({"order": [f"assets/{i}.jpg" for i in reversed(range(5))],
                           "version": editor.version(self.page.read_text())}).encode()
        before = self.page.read_bytes()
        for origin, token in [("https://example.com", server.token), (base, "wrong")]:
            request = Request(base + "/_best-hits-order", data=body,
                              headers={"Origin": origin, "X-Editor-Token": token})
            with self.assertRaises(HTTPError) as error:
                urlopen(request)
            self.assertEqual(error.exception.code, 403)
            self.assertEqual(self.page.read_bytes(), before)
        request = Request(base + "/_best-hits-order", data=body,
                          headers={"Origin": base, "X-Editor-Token": server.token})
        with urlopen(request) as response:
            self.assertIn("version", json.load(response))
        self.assertEqual(list(editor.figures_from(self.page.read_text()))[0], "assets/4.jpg")
        with self.assertRaises(HTTPError) as error:
            urlopen(base + "/.git/config")
        self.assertEqual(error.exception.code, 404)


if __name__ == "__main__":
    unittest.main()
