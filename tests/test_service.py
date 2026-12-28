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
            "Ring.95": "|plex://show/d|", "Ring.0": "|plex://show/e|", "Ring.100": "|plex://show/f|"},
            {name: value for name, value in found.items() if value})
        self.assertEqual({""}, set(service.properties({}).values()))


if __name__ == "__main__":
    unittest.main()
