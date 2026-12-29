#!/usr/bin/env python3
"""Send Plex Watchlist titles to Radarr and Sonarr and report the progress of every download."""

import json
import os
import signal
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

POLL_SECONDS = 4
FRIENDS_SECONDS = 60
RETRY_SECONDS = 5 * 60
KEEP_SECONDS = 60 * 60  # A finished title stays in the status for open details pages
PAGE_SIZE = 100  # Plex sends 20 rows without a size and rejects more than 100 seasons or episodes
REFRESH_SECONDS = 30
# Radarr and Sonarr start the search a few seconds after an add
SEARCH_START_SECONDS = 30
DOWNLOAD_REFRESH_SECONDS = 10
CLIENT_ID = "plexhelper-server"
ACTIVE = ("searching", "downloading", "importing")
SEARCHES = ("MoviesSearch", "SeriesSearch", "SeasonSearch", "MissingEpisodeSearch")


def log(event, **fields):
    print(json.dumps({"time": time.strftime("%FT%T%z"), "event": event, **fields}), flush=True)


def request(url, headers=None, body=None, method=None):
    data = None if body is None else json.dumps(body).encode()
    headers = {"Accept": "application/json", "User-Agent": "Mozilla/5.0 PlexHelper", **(headers or {})}
    if data is not None:
        headers["Content-Type"] = "application/json"
    with urllib.request.urlopen(urllib.request.Request(url, data, headers, method=method), timeout=15) as response:
        return json.loads(response.read() or b"null"), response.headers


def reason(error):
    """Describe an error without the URL, which can hold a key."""
    return f"HTTP {error.code}" if isinstance(error, urllib.error.HTTPError) else type(error).__name__


class Arr:
    """Radarr (movies) or Sonarr (shows)."""

    def __init__(self, env, name):
        self.name, self.movies = name, name == "radarr"
        prefix = name.upper()
        self.url, self.config = env[prefix + "_URL"], env[prefix + "_CONFIG"]
        self.profile, self.root = env[prefix + "_PROFILE"], env[prefix + "_ROOT"]
        self.queue, self.searching, self.refreshed = {}, set(), 0

    def api(self, path, body=None, **query):
        url = f"{self.url}/api/v3/{path}" + ("?" + urllib.parse.urlencode(query) if query else "")
        key = ET.parse(self.config).findtext("ApiKey")
        return request(url, {"X-Api-Key": key}, body)[0]

    def find(self, number):
        rows = self.api("movie", tmdbId=number) if self.movies else self.api("series", tvdbId=number)
        return rows[0] if rows else None

    def add(self, number):
        profile = next(p["id"] for p in self.api("qualityprofile") if p["name"] == self.profile)
        common = {"qualityProfileId": profile, "rootFolderPath": self.root, "monitored": True}
        if self.movies:
            found = self.api("movie/lookup/tmdb", tmdbId=number)
            return self.api("movie", {**found, **common, "minimumAvailability": "released",
                                      "addOptions": {"searchForMovie": True}})
        found = self.api("series/lookup", term=f"tvdb:{number}")[0]
        return self.api("series", {**found, **common, "seasonFolder": True,
                                   "addOptions": {"monitor": "all", "searchForMissingEpisodes": True}})

    def refresh(self):
        """Read the download queue and the running searches, by movie or series id."""
        field = "movieId" if self.movies else "seriesId"
        queue = {}
        for row in self.api("queue/details"):
            if row.get("episodeHasFile"):
                continue  # A better copy of an episode that the library has
            if row.get("errorMessage") and not row.get("size"):
                continue  # The download program gave up; Radarr or Sonarr searches again
            state = row.get("trackedDownloadState", "")
            if state == "importBlocked" or state.startswith("import") and row.get("trackedDownloadStatus") == "warning":
                continue  # The import waits for a person
            queue.setdefault(row.get(field), []).append(row)
        searching = set()
        for command in self.api("command"):
            if command["name"] in SEARCHES and command["status"] in ("queued", "started"):
                body = command.get("body") or {}
                searching.update(body.get("movieIds") or [body.get("seriesId")])
        self.queue, self.searching = queue, searching


def downloaded(record):
    """Return the finished share of one download, 0 to 1."""
    return (record["size"] - record["sizeleft"]) / record["size"] if record.get("size") else 0


def importing(record):
    # All bytes are here: the download program still repairs or unpacks the files, or the import runs
    return downloaded(record) == 1 or record.get("trackedDownloadState", "").startswith("import")


def files(row):
    """Return how many files of a movie or show are in the library."""
    return row.get("statistics", {}).get("episodeFileCount", int(row.get("hasFile", False)))


class Title:
    def __init__(self, media_type, name, ids, own):
        self.media_type, self.name, self.own = media_type, name, own
        self.number = ids.get("tmdb" if media_type == "movie" else "tvdb")
        self.row, self.checked, self.added, self.retry = None, 0, None, 0
        self.listed, self.status = True, {"state": "watchlisted"}
        self.done, self.base = None, None  # Time of the last arrival, and the file count before the active download
        self.queued = False  # Found in the queue of Radarr or Sonarr, not on a Watchlist
        self.guids = None  # Plex ids by (season, episode); episode None is the season


class Service:
    def __init__(self, env):
        self.env, self.now = env, time.time
        self.arrs = {"movie": Arr(env, "radarr"), "show": Arr(env, "sonarr")}
        self.titles, self.etag, self.plex_retry, self.plex_errors = {}, None, 0, 0
        self.friends_url, self.friends_next = None, 0
        self.items, self.wake = {}, threading.Event()
        self.skipped = {}  # Time of the next look at a download that is an upgrade or that Plex does not know

    def plex(self, path, body=None, base="PLEX_DISCOVER_URL", **headers):
        token = ET.parse(self.env["PLEX_PREFERENCES"]).getroot().get("PlexOnlineToken")
        return request(self.env[base] + path, {
            "X-Plex-Token": token, "X-Plex-Client-Identifier": CLIENT_ID, "X-Plex-Product": "Plex Helper", **headers}, body)

    def merge(self, own, found):
        """Track new titles and mark the titles that left this list."""
        for key, (media_type, name, ids) in found.items():
            if key not in self.titles:
                self.titles[key] = Title(media_type, name, ids, own)
            self.titles[key].listed = True
        for key, title in self.titles.items():
            if title.own == own and key not in found:
                title.listed = False

    def read_watchlist(self):
        if self.now() < self.plex_retry:
            return
        found, start, etag = {}, 0, None
        try:
            while True:
                headers = {"If-None-Match": self.etag} if self.etag and not start else {}
                data, answer = self.plex("/library/sections/watchlist/all?includeGuids=1"
                                         f"&X-Plex-Container-Start={start}&X-Plex-Container-Size=100", **headers)
                box, etag = data["MediaContainer"], etag or answer["ETag"]
                rows = box.get("Metadata", [])
                for row in rows:
                    if row["type"] in self.arrs:
                        found[row["guid"]] = row["type"], row["title"], dict(g["id"].split("://", 1) for g in row.get("Guid", []))
                start += len(rows)
                if start >= box["totalSize"]:
                    break
                if not rows:
                    raise ValueError("incomplete Watchlist")
            self.etag, self.plex_errors = etag if start <= 100 else None, 0
            self.merge(True, found)
        except urllib.error.HTTPError as error:
            if error.code == 304:
                self.plex_errors = 0
                return
            self.plex_failed(error)
        except Exception as error:
            self.plex_failed(error)

    def plex_failed(self, error):
        self.plex_errors += 1
        self.plex_retry = self.now() + min(60, POLL_SECONDS * 2 ** min(self.plex_errors, 5))
        log("plex_error", reason=reason(error))

    def read_friends(self):
        if self.env["FRIENDS"] != "true" or self.now() < self.friends_next:
            return
        self.friends_next = self.now() + FRIENDS_SECONDS
        try:
            if not self.friends_url:
                self.friends_url = self.plex("/rss?format=json", {"feedType": "friendsWatchlist"})[0]["RSSInfo"][0]["url"]
            found = {}
            for row in request(self.friends_url + "?format=json")[0]["items"]:
                if row["category"] in self.arrs:
                    ids = dict(g.split("://", 1) for g in row["guids"])
                    found["friend:" + "|".join(row["guids"])] = row["category"], row["title"], ids
            self.merge(False, found)
        except Exception as error:
            self.friends_url = None
            log("friends_error", reason=reason(error))

    def send(self, title, arr):
        """Find the title in Radarr or Sonarr, or add the title there."""
        active = title.status["state"] in ACTIVE
        if title.row and not active and self.now() - title.checked < REFRESH_SECONDS:
            return
        if not title.row and self.now() < title.retry:
            return
        title.retry = self.now() + RETRY_SECONDS
        if not title.number:
            log("no_id", title=title.name)
            return
        title.row, title.checked = arr.find(title.number), self.now()
        if not title.row and title.listed:
            try:
                title.row = arr.add(title.number)
            except urllib.error.HTTPError:
                # Another tool can add the title between the lookup and the add
                title.row = arr.find(title.number)
                if not title.row:
                    raise
                return
            title.added = self.now()
            log("added", app=arr.name, title=title.name)

    def find_downloads(self, media_type, arr):
        """Track the downloads and searches of titles that are not on the own Watchlist."""
        known = {t.row["id"] for t in self.titles.values() if t.own and t.row and t.media_type == media_type}
        for number in (arr.queue.keys() | arr.searching) - known - {None}:
            if self.now() < self.skipped.get((media_type, number), 0):
                continue
            self.skipped[media_type, number] = self.now() + RETRY_SECONDS
            try:
                row = arr.api(f"{'movie' if arr.movies else 'series'}/{number}")
                title = Title(media_type, row["title"], {"tmdb": row.get("tmdbId"), "tvdb": row.get("tvdbId")}, True)
                title.row, title.listed, title.queued = row, False, True
                if self.progress(title, arr)["state"] not in ACTIVE:
                    continue
                kind, source = (1, "tmdb") if arr.movies else (2, "tvdb")
                found = self.plex(f"/library/metadata/matches?type={kind}&guid={source}://{title.number}",
                                  base="PLEX_METADATA_URL")[0]["MediaContainer"].get("Metadata", [])
                if len(found) == 1:
                    tracked = self.titles.setdefault(found[0]["guid"], title)
                    # A Watchlist title can lack the id that Radarr and Sonarr use
                    tracked.number, tracked.row = title.number, row
                else:
                    log("no_match", app=arr.name, title=title.name)
            except Exception as error:
                log("title_error", app=arr.name, id=number, reason=reason(error))

    def progress(self, title, arr):
        row = title.row
        if not row:
            return {"state": "watchlisted"}
        if row.get("hasFile"):
            return {"state": "available"}
        queue = arr.queue.get(row["id"], [])
        if queue:
            done = [downloaded(q) for q in queue]
            if all(map(importing, queue)):
                return {"state": "importing", "progress": 100}
            if title.queued:
                # A new episode of a long show must not start at 99 percent
                arrived = files(row) - (files(row) if title.base is None else title.base)
                share = (arrived + sum(done)) / (arrived + len(queue))
            elif title.media_type == "show":
                share = (files(row) + sum(done)) / max(row["statistics"]["episodeCount"], files(row) + len(queue))
            else:
                share = max(done)
            return {"state": "downloading", "progress": min(99, int(share * 100))}
        if title.media_type == "show" and 0 < row["statistics"]["episodeCount"] <= files(row):
            return {"state": "available"}
        if row["id"] in arr.searching or (title.added and self.now() - title.added < SEARCH_START_SECONDS):
            return {"state": "searching"}
        return {"state": "accepted"}

    def children(self, key):
        rows, total = [], 1
        while len(rows) < total:
            box = self.plex(f"/library/metadata/{key}/children?X-Plex-Container-Start={len(rows)}&X-Plex-Container-Size={PAGE_SIZE}",
                            base="PLEX_METADATA_URL")[0]["MediaContainer"]
            page, total = box.get("Metadata", []), box.get("totalSize", 0)
            rows += page
            if not page:
                break
        return rows

    def parts(self, key, title, arr):
        """Return the state of each season and episode of a show that searches or downloads, by Plex id."""
        if title.guids is None:
            guids = {}
            for season in self.children(key.rsplit("/", 1)[1]):
                guids[season["index"], None] = season["guid"]
                for episode in self.children(season["ratingKey"]):
                    guids[season["index"], episode["index"]] = episode["guid"]
            title.guids = guids
        queue = {q["episodeId"]: q for q in arr.queue.get(title.row["id"], [])}
        now, seasons, result = time.strftime("%FT%TZ", time.gmtime()), {}, {}
        for row in arr.api("episode", seriesId=title.row["id"]):
            record, season = queue.get(row["id"]), row["seasonNumber"]
            if row["hasFile"]:
                state, progress = "available", 100
            elif record:
                state, progress = ("importing", 100) if importing(record) else ("downloading", int(downloaded(record) * 100))
            elif row["monitored"] and (row.get("airDateUtc") or "9") <= now:
                state, progress = "searching" if title.status["state"] == "searching" else "missing", 0
            else:
                continue
            seasons.setdefault(season, []).append((state, progress))
            if state not in ("available", "missing"):
                result[season, row["episodeNumber"]] = {"state": state, "progress": progress}
        for season, episodes in seasons.items():
            states = {state for state, _ in episodes}
            if states & {"downloading", "importing"}:
                result[season, None] = {"state": "downloading", "progress": sum(p for _, p in episodes) // len(episodes)}
            elif "searching" in states:
                result[season, None] = {"state": "searching", "progress": 0}
        return {title.guids[number]: status for number, status in result.items() if number in title.guids}

    def tick(self):
        self.read_watchlist()
        self.read_friends()
        parts = {}
        for media_type, arr in self.arrs.items():
            try:
                arr.refresh()
            except Exception as error:
                log("arr_error", app=arr.name, reason=reason(error))
                continue
            self.find_downloads(media_type, arr)
            titles = {k: t for k, t in self.titles.items() if t.media_type == media_type}
            for key, title in titles.items():
                try:
                    self.send(title, arr)
                    title.status = self.progress(title, arr)
                    if title.status["state"] in ACTIVE:
                        if title.base is None:
                            title.base, title.done = files(title.row), None
                    elif title.base is not None and files(title.row) > title.base:
                        title.base, title.done = None, self.now()
                    if title.own and media_type == "show" and title.status["state"] in ACTIVE:
                        parts.update(self.parts(key, title, arr))
                except Exception as error:
                    log("title_error", app=arr.name, title=title.name, reason=reason(error))
                kept = title.done and self.now() - title.done < KEEP_SECONDS
                if not (title.listed or title.status["state"] in ACTIVE or kept):
                    del self.titles[key]
            if (any(t.status["state"] == "downloading" for t in titles.values())
                    and self.now() - arr.refreshed >= DOWNLOAD_REFRESH_SECONDS):
                # Otherwise the sizes in the queue change only once a minute
                arr.refreshed = self.now()
                try:
                    arr.api("command", {"name": "RefreshMonitoredDownloads"})
                except Exception as error:
                    log("arr_error", app=arr.name, reason=reason(error))
        items = {k: {**t.status, "title": t.name, **({"ready": True} if t.done else {})}
                 for k, t in self.titles.items() if t.own}
        items.update(parts)
        if items != self.items:
            for key, item in items.items():
                if "title" in item and item["state"] != self.items.get(key, {}).get("state"):
                    log("state", title=item["title"], state=item["state"])
            self.items = items

    def run(self):
        while True:
            try:
                self.tick()
            except Exception as error:
                log("tick_error", reason=reason(error))
            self.wake.wait(POLL_SECONDS)
            self.wake.clear()


def serve(service, host, port):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_):
            pass

        def reply(self, body, status=200):
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path != "/status":
                return self.reply({}, 404)
            self.reply(service.items)

        def do_POST(self):
            """/poke reads the Watchlist now."""
            if self.path != "/poke":
                return self.reply({}, 404)
            service.wake.set()
            self.reply({})

    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, lambda *_: os._exit(0))
    main = Service(os.environ)
    serve(main, "0.0.0.0", int(os.environ.get("PORT", "8475")))
    log("started")
    main.run()
