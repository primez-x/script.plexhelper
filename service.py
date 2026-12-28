"""Give the Plex Helper server state of each Plex title to the skin as Home window properties.

Each property holds the Plex ids in that state, as "|plex://movie/...|plex://show/...|".
PlexHelper.Watchlist.Active holds the titles that search, download or import. PlexHelper.Watchlist.Ring.N
holds the downloads that are N percent done, in steps of 5.
"""
import json
import urllib.request

import xbmc
import xbmcaddon
import xbmcgui

POLL_SECONDS = 3
ERROR_SECONDS = 15
NAMES = ["Searching", "Active"] + ["Ring.%d" % step for step in range(0, 101, 5)]


def properties(items):
    """Return the value of each window property for a /status answer."""
    groups = {name: [] for name in NAMES}
    for guid, item in items.items():
        state = item["state"]
        if state in ("searching", "downloading", "importing"):
            groups["Active"].append(guid)
            if state == "searching":
                groups["Searching"].append(guid)
            else:
                groups["Ring.%d" % (item["progress"] // 5 * 5)].append(guid)
    return {name: "|%s|" % "|".join(guids) if guids else "" for name, guids in groups.items()}


def main():
    monitor, window = xbmc.Monitor(), xbmcgui.Window(10000)
    shown, failed = {}, False  # The first pass also clears the values of an earlier run
    wait = 0.1  # Kodi waits without end on 0
    while not monitor.waitForAbort(wait):
        try:
            server = xbmcaddon.Addon().getSetting("server").rstrip("/")
            with urllib.request.urlopen(server + "/status", timeout=4) as response:
                wanted = properties(json.load(response))
            wait, failed = POLL_SECONDS, False
        except Exception as error:
            # Without the service the skin shows the plain Watchlist badge
            wanted, wait = properties({}), ERROR_SECONDS
            if not failed:
                xbmc.log("script.plexhelper: no status: %s" % error, xbmc.LOGWARNING)
            failed = True
        for name, value in wanted.items():
            if value != shown.get(name):
                window.setProperty("PlexHelper.Watchlist." + name, value)
        shown = wanted


if __name__ == "__main__":
    main()
