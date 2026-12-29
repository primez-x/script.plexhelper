import sys
import types
import unittest
from pathlib import Path

for name in ("xbmc", "xbmcaddon", "xbmcgui"):
    sys.modules.setdefault(name, types.ModuleType(name))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import service


class PropertyTests(unittest.TestCase):
    def test_each_state_reaches_its_property(self):
        found = service.properties({
            "plex://movie/a": {"state": "watchlisted"}, "plex://movie/b": {"state": "accepted"},
            "plex://movie/c": {"state": "searching"}, "plex://show/d": {"state": "downloading", "progress": 99},
            "plex://show/e": {"state": "downloading", "progress": 3}, "plex://show/f": {"state": "importing", "progress": 100}})
        self.assertEqual({
            "Searching": "|plex://movie/c|",
            "Active": "|plex://movie/c|plex://show/d|plex://show/e|plex://show/f|",
            "Ring.99": "|plex://show/d|", "Ring.3": "|plex://show/e|", "Ring.100": "|plex://show/f|"},
            {name: value for name, value in found.items() if value})
        self.assertEqual({""}, set(service.properties({}).values()))

    def test_details_page_shows_the_state_of_its_own_title(self):
        items = {"plex://movie/a1": {"state": "downloading", "progress": 42}, "plex://show/b2": {"state": "searching"},
                 "plex://movie/c3": {"state": "accepted"}, "plex://movie/d4": {"state": "available"}}
        self.assertEqual(("downloading", "42"), service.detail(items, "a1"))
        self.assertEqual(("searching", ""), service.detail(items, "b2"))
        self.assertEqual(("available", ""), service.detail(items, "d4"))
        for key in ("c3", "", "1", "none"):
            self.assertEqual(("", ""), service.detail(items, key), key)


class DownloadsTests(unittest.TestCase):
    """Failure modes: progress reloads the row; the row loses a title that has focus; a season counts as a
    title; Kodi starts with old "ready" messages; a message is lost behind a menu or a movie; a message
    stays; an outage of the server repeats a message."""

    def setUp(self):
        self.downloads = service.Downloads()

    def poll(self, now=0, row=False, visible=True, **items):
        kinds = {"s": ("searching", {}), "i": ("importing", {"progress": 100}), "r": ("available", {"ready": True}), "a": ("accepted", {})}
        self.downloads.update({"plex://movie/" + key: dict(
            {"title": key.upper(), "state": "downloading", "progress": value} if isinstance(value, int) else
            dict(kinds[value][1], title=key.upper(), state=kinds[value][0])) for key, value in items.items()})
        return self.fields(now, row, visible)

    def fields(self, now=0, row=False, visible=True):
        found = self.downloads.fields(now, row, visible)
        return tuple(found["Downloads." + name] for name in ("Keys", "State", "Title", "Count", "Progress"))

    def test_pill_and_row_follow_the_titles(self):
        self.assertEqual(("", "", "", "", ""), self.poll(x="a"))
        self.assertEqual(("x", "searching", "X", "1", "0"), self.poll(x="s"))
        self.assertEqual(("x.y", "downloading", "X", "1", "40"), self.poll(x=40, y="s"))
        self.assertEqual(("y.x", "downloading", "", "2", "50"), self.poll(x=20, y=80))
        self.assertEqual(("y.x", "importing", "", "2", "100"), self.poll(x="i", y="i"))

    def test_progress_does_not_change_the_row(self):
        self.poll(x=40, y=30)
        self.assertEqual("x.y", self.poll(x=41, y=90)[0])

    def test_seasons_and_episodes_are_not_titles(self):
        self.downloads.update({"plex://show/a": {"title": "A", "state": "downloading", "progress": 5},
                               "plex://season/b": {"state": "downloading", "progress": 50}})
        self.assertEqual(("a", "downloading", "A", "1", "5"), self.fields())

    def test_row_with_focus_keeps_a_finished_title(self):
        self.poll(x=90, y=10)
        self.assertEqual("x.y.z", self.poll(row=True, x="r", y=95, z=99)[0])
        self.assertEqual("x.y.z", self.poll(row=True, x="r", y="r", z="r")[0])
        self.assertEqual("", self.fields()[0])

    def test_ready_message_waits_for_the_hub_and_ends(self):
        self.poll(x=90, y=10)
        self.poll(visible=False, x="r", y=20)
        self.assertEqual("downloading", self.fields(100, visible=False)[1])
        self.assertEqual(("ready", "X", "1"), self.fields(200)[1:4])
        self.assertEqual("ready", self.fields(200 + service.READY_SECONDS - 1)[1])
        self.assertEqual("downloading", self.fields(200 + service.READY_SECONDS)[1])
        self.assertEqual("downloading", self.poll(300, x="r", y=30)[1])

    def test_titles_that_finish_together_share_one_message(self):
        self.poll(x=90, y=10)
        self.assertEqual(("", "ready", "", "2"), self.poll(1, x="r", y="r")[:4])

    def test_start_of_kodi_does_not_announce_old_titles(self):
        self.assertEqual("", self.poll(x="r")[1])
        self.assertEqual("ready", self.poll(x="r", y="r")[1])

    def test_outage_clears_the_view_and_does_not_repeat_a_message(self):
        self.poll(x=90, y="r")
        self.downloads.clear()
        self.assertEqual("", self.fields()[0])
        self.assertEqual(("", "ready", "X", "1"), self.poll(x="r", y="r")[:4])


class FocusTests(unittest.TestCase):
    def test_focus_debounce_stale_reply_and_empty_focus(self):
        from unittest.mock import Mock
        import json
        values, labels = {}, {}
        window = Mock()
        window.getProperty.side_effect = lambda name: values.get(name, "")
        window.setProperty.side_effect = values.__setitem__
        window.clearProperty.side_effect = lambda name: values.pop(name, None)
        service.xbmc.getInfoLabel = lambda name: labels.get(name, "")
        service.xbmc.getCondVisibility = lambda name: False
        service.xbmc.executebuiltin = Mock()
        focus = service.Focus(window, "ListItem")
        for n, kind in enumerate(("movie", "tvshow", "episode", "actor", "")):
            labels.clear()
            if kind:
                labels.update({"ListItem.Label": kind, "ListItem.DBType": kind,
                               "ListItem.Property(ratingKey)": "a" * 24,
                               "ListItem.FileNameAndPath": "plugin://example/" + kind})
            focus.tick(n)
            self.assertFalse(values.get("PlexHelper.ListItem.Title"))
            focus.tick(n + 0.15)
            if kind:
                request = values["PlexHelper.ListItem.Request"]
                values["PlexHelper.ListItem.Result"] = json.dumps(["obsolete", {"Title": "wrong"}])
                focus.tick(n + 0.18)
                self.assertNotEqual("wrong", values.get("PlexHelper.ListItem.Title"))
                values["PlexHelper.ListItem.Result"] = json.dumps([request, {"Title": kind}])
                focus.tick(n + 0.2)
                self.assertEqual(kind, values["PlexHelper.ListItem.Title"])
            else:
                self.assertFalse(values.get("PlexHelper.ListItem.Title"))
            print(kind or "empty", {k: v for k, v in values.items() if k.endswith(("Title", "DBType", "Key"))})

    def test_art_is_read_from_the_image_cache_of_kodi(self):
        import tempfile
        from unittest.mock import patch
        import artwork
        opened = []

        class File:
            def __init__(self, path):
                opened.append(path)

            def readBytes(self, size):
                return b""

            def close(self):
                pass
        with tempfile.TemporaryDirectory() as tmp, patch.dict(sys.modules, xbmcvfs=types.SimpleNamespace(File=File)):
            for source in ("http://plex/photo?a=1&b=/x y", "image://http%3a%2f%2fplex/", "resource://art/a.png"):
                with self.assertRaises(Exception):
                    artwork.render(tmp, source, None, "blur")
        self.assertEqual(["image://http%3A%2F%2Fplex%2Fphoto%3Fa%3D1%26b%3D%2Fx%20y/", "image://http%3a%2f%2fplex/",
                          "image://resource%3A%2F%2Fart%2Fa.png/"], opened)

    def test_blur_also_writes_the_page_and_menu_backgrounds(self):
        from PIL import Image
        import tempfile
        import artwork
        with tempfile.TemporaryDirectory() as tmp:
            image = Image.new("RGB", (800, 450), "blue")
            image.paste("red", (400, 0, 800, 450))
            path = artwork.render(tmp, "a", image, "blur", 240, 5)
            with Image.open(path) as plain, Image.open(path + "-tiled.jpg") as tiled, Image.open(path + "-rounded.png") as rounded:
                w, h = plain.size
                self.assertEqual((2 * w, 2 * h), tiled.size)
                # The picture is top right; its mirror images continue the colours to the left and below
                for x, y, red in ((w + 5, 5, 0), (2 * w - 5, 5, 1), (w - 5, 5, 0), (5, 5, 1), (2 * w - 5, 2 * h - 5, 1)):
                    r, _, b = tiled.getpixel((x, y))
                    self.assertEqual(bool(red), r > b, (x, y))
                self.assertEqual((w, h), rounded.size)
                self.assertEqual([0, 255, 255], [rounded.getpixel(p)[3] for p in ((0, 0), (artwork.CORNER, 0), (w // 2, h // 2))])
            Path(path + "-tiled.jpg").unlink()
            artwork.render(tmp, "a", image, "blur", 240, 5)
            self.assertTrue(Path(path + "-tiled.jpg").exists(), "a partly cleaned cache entry is made again")

    def test_art_preserves_opaque_pixels_and_bounds_cache(self):
        from PIL import Image
        import tempfile
        from unittest.mock import patch
        import artwork
        with tempfile.TemporaryDirectory() as tmp, patch.object(artwork, "LIMIT", 2):
            image = Image.new("RGBA", (200, 100))
            image.paste("red", (40, 20, 160, 80))
            for index in range(3):
                path = artwork.render(tmp, str(index), image, "crop")
                with Image.open(path) as result:
                    self.assertEqual((120, 60), result.size)
            self.assertEqual(2, len(list(Path(tmp).iterdir())))
            self.assertFalse(artwork.render(tmp, "blank", Image.new("RGBA", (20, 20)), "crop"))

if __name__ == "__main__":
    unittest.main()
