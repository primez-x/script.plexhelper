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
