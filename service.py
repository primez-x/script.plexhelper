"""Give the Plex Helper server state of each Plex title to the skin as Home window properties.

Each property holds the Plex ids in that state, as "|plex://movie/...|plex://show/...|".
PlexHelper.Watchlist.Active holds the titles that search, download or import. PlexHelper.Watchlist.Ring.N
holds the downloads that are N percent done.
"""
import json
import threading
import time
import urllib.request
from urllib.parse import urlencode
import uuid

import xbmc
import xbmcaddon
import xbmcgui

POLL_SECONDS = 3
ERROR_SECONDS = 15
NAMES = ["Searching", "Active"] + ["Ring.%d" % step for step in range(101)]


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
                groups["Ring.%d" % item["progress"]].append(guid)
    return {name: "|%s|" % "|".join(guids) if guids else "" for name, guids in groups.items()}


def detail(items, key):
    """Return the state and the percentage of the title with this Plex key, for its details page."""
    item = next((item for guid, item in items.items() if key and guid.rsplit("/", 1)[1] == key), {})
    if item.get("state") not in ("searching", "downloading", "importing", "available"):
        return "", ""
    return item["state"], str(item["progress"]) if item["state"] == "downloading" else ""


def _detail_key(window):
    """Return the Plex key of an open details page of a title that is not in the library."""
    if not xbmc.getCondVisibility("Window.IsVisible(movieinformation)"):
        return ""
    identity = window.getProperty("PKC.Watchlist.Detail.Identity")
    return identity[5:] if identity.startswith("plex.") else window.getProperty("PKC.Watchlist.Detail.RatingKey") if identity else ""


def _watchlist(monitor, window):
    shown, items, failed, watched = {}, {}, False, None
    due = opened = 0
    while not monitor.waitForAbort(0.5):
        if xbmc.getCondVisibility("Window.IsActive(fullscreenvideo)"):
            continue
        now, key = time.monotonic(), _detail_key(window)
        server = xbmcaddon.Addon().getSetting("server").rstrip("/")
        # A new Watchlist title on the page: do not wait for the next check of the server
        added = (key, window.getProperty("PKC.Watchlist.Detail.State")) if key else None
        if added != watched:
            if watched and added == (watched[0], "present"):
                try:
                    urllib.request.urlopen(urllib.request.Request(server + "/poke", method="POST"), timeout=2).close()
                except Exception:
                    pass
            watched, due = added, 0
        if now >= due:
            try:
                with urllib.request.urlopen(server + "/status", timeout=4) as response:
                    items = json.load(response)
                due, failed = now + (1 if key else POLL_SECONDS), False
            except Exception as error:
                items, due = {}, now + ERROR_SECONDS
                if not failed:
                    xbmc.log("script.plexhelper: no status: %s" % type(error).__name__, xbmc.LOGWARNING)
                failed = True
        if monitor.abortRequested():
            return
        wanted = {"Watchlist." + name: value for name, value in properties(items).items()}
        wanted["Detail.State"], wanted["Detail.Progress"] = detail(items, key)
        wanted["Detail.Key"] = key if wanted["Detail.State"] else ""
        for name, value in wanted.items():
            if value != shown.get(name):
                window.setProperty("PlexHelper." + name, value)
        shown = wanted
        if (wanted["Detail.State"] == "available" and now - opened >= 4
                and xbmc.getCondVisibility("Window.IsDialogTopmost(movieinformation)")):
            # PKC replaces the page by the library page when the library has the title. An open menu waits.
            opened = now
            xbmc.executebuiltin("RunPlugin(plugin://plugin.video.plexkodiconnect/?mode=discover_detail&library_only=1&rating_key=%s)" % key)


class Images:
    """One worker, with only the newest source pending for each output."""

    def __init__(self, monitor, window):
        self.monitor, self.window = monitor, window
        self.pending, self.sources = {}, {}
        self.ready = threading.Condition()
        threading.Thread(target=self.run, daemon=True).start()

    def update(self, name, source, mode):
        size = xbmc.getInfoLabel("Skin.String(PlexHelper.Blur.Size)")
        radius = xbmc.getInfoLabel("Skin.String(PlexHelper.Blur.Radius)")
        options = (source, mode, int(size) if size in ("240", "480", "720", "1080") else 480,
                   int(radius) if radius in ("30", "60", "90", "135") else 60)
        with self.ready:
            if self.sources.get(name) == options:
                return
            self.sources[name] = options
            self.window.clearProperty(name)
            self.pending.pop(name, None)
            if source:
                self.pending[name] = options
                self.ready.notify()

    def run(self):
        import xbmcvfs
        import artwork
        folder = xbmcvfs.translatePath("special://profile/addon_data/script.plexhelper/art")
        while not self.monitor.abortRequested():
            with self.ready:
                if not self.pending:
                    self.ready.wait(0.2)
                    continue
                name, options = self.pending.popitem()
            source, mode, size, radius = options
            try:
                path = artwork.render(folder, source, None, mode, size, radius)
            except Exception as error:
                xbmc.log("Plex Helper artwork: " + type(error).__name__, xbmc.LOGDEBUG)
                continue
            with self.ready:
                if path and not self.monitor.abortRequested() and self.sources.get(name) == options:
                    self.window.setProperty(name, path)


BASE = {"Title": "Title", "Label": "Label", "TVShowTitle": "TVShowTitle", "Year": "Year",
        "DBType": "DBType", "Plot": "Plot", "Poster": "Art(poster)", "Clearlogo": "Art(clearlogo)",
        "Icon": "Icon", "FolderPath": "FolderPath", "First_Studio": "Studio", "IMDb_ID": "UniqueID(imdb)",
        "TMDb_ID": "UniqueID(tmdb)", "TVDb_ID": "UniqueID(tvdb)"}
DIRECT = {"Director": "Director", "Writer": "Writer", "Genre": "Genre", "Country": "Country",
          "DateAdded": "DateAdded", "LastPlayed": "LastPlayed", "PlayCount": "PlayCount",
          "FilenameAndPath": "FileNameAndPath", "Premiered": "Premiered", "Tagline": "Tagline",
          "Trailer": "Trailer", "Fanart": "Art(fanart)", "Landscape": "Art(landscape)",
          "TVShow.Fanart": "Art(tvshow.fanart)", "TVShow.Landscape": "Art(tvshow.landscape)",
          "ClearArt": "Art(clearart)", "Status": "Status"}


class Focus:
    def __init__(self, window, slot, images=None):
        self.window, self.slot, self.images = window, slot, images
        self.prefix = "PlexHelper." + slot + "."
        self.identity, self.request, self.due = None, "", None
        self.started = 0
        self.shown = dict.fromkeys(window.getProperty(self.prefix + "Fields").split("|"))
        self.shown.pop("", None)

    def publish(self, fields):
        fields = {k: v for k, v in fields.items() if v}
        for name in self.shown.keys() - fields.keys():
            self.window.clearProperty(self.prefix + name)
        for name, value in fields.items():
            if self.shown.get(name) != value:
                self.window.setProperty(self.prefix + name, value)
        if self.shown.keys() != fields.keys():
            self.window.setProperty(self.prefix + "Fields", "|".join(fields))
        self.shown = fields
        if self.images:
            crop = fields.get("base_Clearlogo") or fields.get("Clearlogo")
            self.images.update(self.prefix + "CropImage", crop if enabled("EnableCrop") else "", "crop")
            if self.slot == "ListItem":
                source = fields.get("Fanart") or fields.get("TVShow.Fanart") or fields.get("Poster")
                if not source and (fields or self.due is None):
                    source = self.window.getProperty("AF3.Blur.Fallback")
                self.images.update(self.prefix + "BlurImage", source if enabled("EnableBlur") else "", "blur")
                self.window.setProperty(self.prefix + "BlurImage.Original", source or "")

    def tick(self, now):
        player = self.slot == "Player"
        label = xbmc.getInfoLabel
        container = "" if player else label("Window.Property(AF3.WidgetContainer)")
        prefix = "VideoPlayer." if player else ("Container(%s).ListItem." % container
                                                 if container.isdecimal() else "ListItem.")
        path = label("Player.Filenameandpath" if player else prefix + "FileNameAndPath")
        title = label("VideoPlayer.Title" if player else prefix + "Label")
        item_id = label(prefix + "DBID") or label(prefix + "Property(ratingKey)")
        if not item_id and title:
            item_id = label(prefix + "UniqueID(plex)") or label(prefix + "UniqueID(tmdb)")
        identity = (prefix, path, title, item_id,
                    self.window.getProperty("PKC.Account.Hash"),
                    self.window.getProperty("AF3.ArtRevision"))
        if self.identity != identity:
            self.identity, self.request = identity, ""
            self.window.clearProperty(self.prefix + "Request")
            self.window.clearProperty(self.prefix + "Result")
            self.due = now + 0.11 if title or path else None
            if self.shown or self.due is None:
                self.publish({})
            return
        if self.due is not None and now >= self.due:
            self.due = None
            self.started = now
            self.start(lambda field: label(prefix + field))
        if self.request and now - self.started > 15:
            self.request = ""
            self.window.clearProperty(self.prefix + "Request")
        if self.request:
            raw = self.window.getProperty(self.prefix + "Result")
            if raw:
                self.window.clearProperty(self.prefix + "Result")
                try:
                    request, result = json.loads(raw)
                except (ValueError, TypeError):
                    return
                if request == self.request and isinstance(result, dict):
                    self.request = ""
                    self.window.clearProperty(self.prefix + "Request")
                    if enabled("DisableRatings"):
                        result = {k: v for k, v in result.items() if not k.startswith(("IMDb_", "RottenTomatoes_"))}
                    self.publish(dict(result, **self.shown))

    def start(self, read):
        fields = {"base_" + name: read(field) for name, field in BASE.items()}
        fields.update({name: read(field) for name, field in DIRECT.items()})
        if not fields["base_Clearlogo"]:
            fields["base_Clearlogo"] = read("Art(tvshow.clearlogo)") or read("Art(artist.clearlogo)")
        if self.window.getProperty("AF3.Blur.SourceImage").startswith("Art(tvshow.fanart"):
            fields["Fanart"] = read("Art(tvshow.fanart1)") or read("Art(fanart1)") or fields["Fanart"]
        for name in ("Title", "Plot", "DBType", "Poster"):
            fields[name] = fields["base_" + name]
        kind = fields["DBType"]
        if self.slot == "Player" and not kind:
            kind = next((k for k in ("movie", "episode") if xbmc.getCondVisibility(
                "VideoPlayer.Content(%ss)" % k)), "")
            fields["base_DBType"] = fields["DBType"] = kind
        person = read("Property(Starlight.PersonKey)")
        if kind == "actor" and not person:
            person = read("Property(ratingKey)")
        if person:
            fields["DBType"] = kind = "actor"
        params = {"slot": self.slot, "plex_type": kind, "dbid": read("DBID"),
                  "guid": read("UniqueID(plex)"), "rating_key": read("Property(ratingKey)"),
                  "tmdb_id": fields["base_TMDb_ID"], "person_key": person}
        if not fields["Fanart"]:
            fields["Fanart"] = read("Property(fanart)") or read("EPGEventIcon") or read("PicturePath")
        self.publish(fields)
        if not person and (kind not in ("movie", "tvshow", "season", "episode") or
                           not any(params[k] for k in ("dbid", "guid", "rating_key", "tmdb_id"))):
            return
        self.request = params["request"] = uuid.uuid4().hex
        self.window.setProperty(self.prefix + "Request", self.request)
        xbmc.executebuiltin("RunPlugin(plugin://plugin.video.plexkodiconnect/starlight/focus?" +
                            urlencode({k: v for k, v in params.items() if v}) + ")")


def enabled(setting):
    return xbmc.getCondVisibility("Skin.HasSetting(PlexHelper.%s)" % setting)


def main():
    class Monitor(xbmc.Monitor):
        playback_changed = True

        def onNotification(self, sender, method, data):
            if method in ("Player.OnAVStart", "Player.OnStop"):
                self.playback_changed = True

    monitor, window = Monitor(), xbmcgui.Window(10000)
    threading.Thread(target=_watchlist, args=(monitor, window), daemon=True).start()
    images = Images(monitor, window)
    focus, player = (Focus(window, name, images) for name in ("ListItem", "Player"))
    wait, simple, playing = 0.08, None, True
    while not monitor.waitForAbort(wait):
        fullscreen = xbmc.getCondVisibility("Window.IsActive(fullscreenvideo) + !Window.IsVisible(videoosd) + "
                                  "!Window.IsVisible(1141) + !Window.IsVisible(1193) + !Window.IsVisible(movieinformation)")
        if fullscreen and not (monitor.playback_changed or player.due is not None or player.request):
            wait = 0.25
            continue
        wait = 0.065
        now = time.monotonic()
        monitor.playback_changed = False
        has_video = xbmc.getCondVisibility("Player.HasVideo")
        if has_video:
            player.tick(now)
        elif playing:
            player.identity, player.request, player.due = None, "", None
            window.clearProperty(player.prefix + "Request")
            window.clearProperty(player.prefix + "Result")
            player.publish({})
        playing = has_video
        if fullscreen:
            continue
        if not xbmc.getCondVisibility("!String.IsEmpty(Window.Property(AF3.ContextMenu))"):
            focus.tick(now)
        source = window.getProperty("AF3.SimpleBackground")
        state = (source, window.getProperty("AF3.ArtRevision"))
        if state != simple:
            simple = state
            images.update("PlexHelper.SimpleBackground.BlurImage", source if enabled("EnableBlur") else "", "blur")
            window.setProperty("PlexHelper.SimpleBackground.BlurImage.Original", source)


if __name__ == "__main__":
    main()
