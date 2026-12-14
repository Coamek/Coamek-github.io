from pathlib import Path
import copy
import json
import re
import tempfile
import unittest

import edit_best_hits as editor
import photography_order as ordering
import sync_instagram as sync


class AllGalleryOrderTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = Path(__file__).resolve().parent.parent
        self.home = (self.source / "photography.html").read_text(encoding="utf-8")
        (self.root / "photography.html").write_text(self.home, encoding="utf-8")
        self.galleries = ordering.discover_galleries(self.source)
        for gallery in self.galleries:
            name = gallery["filename"]
            (self.root / name).write_bytes((self.source / name).read_bytes())

    def test_each_gallery_saves_all_photos_and_updates_its_own_cover(self):
        self.assertTrue(self.galleries)
        self.assertIn(ordering.BEST_HITS, {gallery["filename"] for gallery in self.galleries})
        for gallery in self.galleries:
            name = gallery["filename"]
            with self.subTest(gallery=name):
                path = self.root / name
                before = path.read_text(encoding="utf-8")
                figures = ordering.figures_from(before)
                order = list(figures)
                order = order[-1:] + order[:-1]
                new_version = editor.save_order(self.root, order, ordering.version(before), name)
                updated = path.read_text(encoding="utf-8")
                self.assertEqual(list(ordering.figures_from(updated)), order)
                self.assertEqual(new_version, ordering.version(updated))
                for source, figure in ordering.figures_from(updated).items():
                    without_loading = lambda text: re.sub(r'loading="[^"]*"', "", text)
                    self.assertEqual(without_loading(figure), without_loading(figures[source]))
                home = (self.root / "photography.html").read_text(encoding="utf-8")
                if name == ordering.BEST_HITS:
                    self.assertEqual(ordering.SOURCE.findall(ordering.PREVIEW.search(home)[0]), order[:4])
                else:
                    card = next(match[0] for match in re.finditer(r'<a\b[^>]*>.*?</a>', home, re.S)
                                if f'href="{name}"' in match[0] and 'photo-game-card' in match[0])
                    self.assertEqual(ordering.SOURCE.search(card)[1], order[0])
                self.assertEqual(ordering.load_orders(self.root)[name], order)

    def test_copy_edits_do_not_block_saving_or_get_overwritten(self):
        name = ordering.BEST_HITS
        path = self.root / name
        original = path.read_text(encoding="utf-8")
        order = list(ordering.figures_from(original))
        path.write_text(original.replace("<main", "<p>New artist note.</p><main", 1), encoding="utf-8")
        editor.save_order(self.root, list(reversed(order)), ordering.version(original), name)
        self.assertIn("New artist note.", path.read_text(encoding="utf-8"))

    def test_manual_order_and_cover_survive_regeneration_with_new_photo(self):
        name = "photography-basketball-game-2026-11-22-wisconsin-vs-lafayette.html"
        all_photos = json.loads((self.source / "data/instagram-photos.json").read_text(encoding="utf-8"))["photos"]
        photos = [photo for photo in all_photos if photo.get("game", {}).get("date") == "2026-11-22"]
        pages = {}
        initial_home = sync.render_html(self.home, photos, game_pages=pages)
        (self.root / "photography.html").write_text(initial_home, encoding="utf-8")
        (self.root / name).write_text(pages[name], encoding="utf-8")
        order = list(reversed(list(ordering.figures_from(pages[name]))))
        editor.save_order(self.root, order, ordering.version(pages[name]), name)
        new_photo = copy.deepcopy(photos[-1])
        new_photo.update(id="99999999999999999", src="assets/photography/web/instagram/new-photo.jpg",
                         carousel_position=max(photo.get("carousel_position", 0) for photo in photos) + 1)
        for key in ("parts", "split_source", "split_at"):
            new_photo.pop(key, None)
        pages = {}
        regenerated = sync.render_html(initial_home, photos + [new_photo], game_pages=pages)
        output = ordering.apply_saved_orders(self.root, regenerated, pages)
        self.assertEqual(list(ordering.figures_from(pages[name])), order + [new_photo["src"]])
        card = next(match[0] for match in re.finditer(r'<a\b[^>]*>.*?</a>', output, re.S)
                    if f'href="{name}"' in match[0] and 'photo-game-card' in match[0])
        self.assertEqual(ordering.SOURCE.search(card)[1], order[0])

    def test_paths_outside_discovered_galleries_are_rejected(self):
        with self.assertRaises(ValueError):
            editor.save_order(self.root, [], "anything", "../index.html")
        with self.assertRaises(ValueError):
            editor.save_order(self.root, [], "anything", "photography.html")


if __name__ == "__main__":
    unittest.main()
