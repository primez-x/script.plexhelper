"""End to end: the real service against fake Plex, Radarr and Sonarr servers.

Failure modes covered: a new title is slow to arrive or arrives twice, another tool adds the
title first, Radarr is down when the title arrives, a Plex error empties the status, a title
without an id is retried on each pass, season packs count once per episode, a show loses the
download state when the first episode leaves the Watchlist, an upgrade of a file counts as
progress, an episode that is not aired yet holds a season below 100%, and a key leaks into
the status.

Downloads that are not on the Watchlist: a new episode of a library show does not show, starts at
99%, or never reports that the episode is ready; an upgrade or a blocked import shows as a
download; an aborted download reports ready; a title is added to Radarr or Sonarr because of its
download; the same title shows twice; a title that Plex does not know is looked up on each pass.
"""

import json
import sys
import tempfile
import threading
import unittest
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import plexhelper_server as server


class Fake:
    def __init__(self):
        self.watchlist, self.friends, self.plex_status = [], [], 200
        self.library = {"radarr": [], "sonarr": []}
        self.queue = {"radarr": [], "sonarr": []}
        self.commands = {"radarr": [], "sonarr": []}
        self.episodes, self.children, self.children_reads = [], {}, 0
        self.plex_ids, self.matches = {}, 0
        self.posts, self.down, self.full_lists, self.race = [], set(), 0, False
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def reply(self, body, status=200, **headers):
                data = json.dumps(body).encode()
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                url = urllib.parse.urlsplit(self.path)
                query = dict(urllib.parse.parse_qsl(url.query))
                _, app, *rest = url.path.split("/")
                if app == "plexmeta" and rest[-1] == "matches":
                    fake.matches += 1
                    guid = fake.plex_ids.get(query["guid"])
                    return self.reply({"MediaContainer": {"Metadata": [{"guid": guid}] if guid else []}})
                if app == "plexmeta":
                    fake.children_reads += 1
                    start = int(query.get("X-Plex-Container-Start", 0))
                    size = int(query.get("X-Plex-Container-Size", 20))
                    rows = fake.children[rest[-2]]
                    return self.reply({"MediaContainer": {"totalSize": len(rows), "Metadata": rows[start:start + size]}},
                                      200 if size <= 100 else 400)
                if app == "plex":
                    if fake.plex_status != 200:
                        return self.reply({}, fake.plex_status)
                    tag = str(hash(json.dumps(fake.watchlist)))
                    if self.headers.get("If-None-Match") == tag:
                        self.send_response(304)
                        return self.end_headers()
                    fake.full_lists += 1
                    return self.reply({"MediaContainer": {"totalSize": len(fake.watchlist), "Metadata": fake.watchlist}}, ETag=tag)
                if app == "rss":
                    return self.reply({"items": fake.friends})
                if app in fake.down:
                    return self.reply({}, 503)
                what = "/".join(rest[2:])
                if what in ("movie", "series"):
                    field = "tmdbId" if what == "movie" else "tvdbId"
                    return self.reply([r for r in fake.library[app] if str(r[field]) == query[field]])
                if len(rest) == 4 and rest[2] in ("movie", "series") and rest[3].isdigit():
                    return self.reply(next(r for r in fake.library[app] if r["id"] == int(rest[3])))
                if what == "movie/lookup/tmdb":
                    return self.reply({"tmdbId": int(query["tmdbId"]), "title": "found"})
                if what == "series/lookup":
                    return self.reply([{"tvdbId": int(query["term"].split(":")[1]), "title": "found", "seasons": []}])
                if what == "qualityprofile":
                    return self.reply([{"id": 7, "name": "UHD"}])
                if what == "queue/details":
                    return self.reply(fake.queue[app])
                if what == "command":
                    return self.reply(fake.commands[app])
                if what == "episode":
                    return self.reply(fake.episodes)
                self.reply({}, 404)

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                _, app, *rest = self.path.split("?")[0].split("/")
                if app == "plex":
                    return self.reply({"RSSInfo": [{"url": fake.url + "/rss/feed"}]})
                if app in fake.down:
                    return self.reply({}, 503)
                if rest[-1] == "command":
                    return self.reply({}, 201)
                if fake.race:
                    fake.library[app].append({"id": 5, "tmdbId": body["tmdbId"], "hasFile": False, "isAvailable": True})
                    return self.reply({}, 400)
                fake.posts.append((app, body))
                row = dict(body, id=len(fake.library[app]) + 1, hasFile=False, isAvailable=True, statistics={"episodeFileCount": 0, "episodeCount": 0})
                fake.library[app].append(row)
                self.reply(row, 201)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = "http://127.0.0.1:%d" % self.server.server_port
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


def movie(name, tmdb):
    return {"type": "movie", "guid": f"plex://movie/{name}", "title": name, "Guid": [{"id": f"tmdb://{tmdb}"}] if tmdb else []}


def show(name, tvdb):
    return {"type": "show", "guid": f"plex://show/{name}", "title": name, "Guid": [{"id": f"tvdb://{tvdb}"}]}


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.fake = Fake()
        self.addCleanup(self.fake.server.server_close)
        self.addCleanup(self.fake.server.shutdown)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        (root / "Preferences.xml").write_text('<Preferences PlexOnlineToken="plex-secret"/>')
        for name in ("radarr", "sonarr"):
            (root / f"{name}.xml").write_text("<Config><ApiKey>arr-secret</ApiKey></Config>")
        self.service = server.Service({
            "PLEX_DISCOVER_URL": self.fake.url + "/plex", "PLEX_METADATA_URL": self.fake.url + "/plexmeta", "PLEX_PREFERENCES": root / "Preferences.xml",
            "RADARR_URL": self.fake.url + "/radarr", "RADARR_CONFIG": root / "radarr.xml",
            "RADARR_PROFILE": "UHD", "RADARR_ROOT": "/movies",
            "SONARR_URL": self.fake.url + "/sonarr", "SONARR_CONFIG": root / "sonarr.xml",
            "SONARR_PROFILE": "UHD", "SONARR_ROOT": "/tv", "FRIENDS": "true"})
        self.clock = 1000.0
        self.service.now = lambda: self.clock

    def tick(self, seconds=5):
        self.clock += seconds
        self.service.tick()

    def state(self, guid):
        return self.service.items.get(guid)

    def test_new_movie_goes_to_radarr_once_with_a_search(self):
        self.tick()
        self.fake.watchlist = [movie("a", 1)]
        self.tick()
        self.tick()
        self.assertEqual(1, len(self.fake.posts))
        app, body = self.fake.posts[0]
        self.assertEqual(("radarr", 1, 7, "/movies", True, True), (
            app, body["tmdbId"], body["qualityProfileId"], body["rootFolderPath"],
            body["monitored"], body["addOptions"]["searchForMovie"]))
        self.assertEqual("searching", self.state("plex://movie/a")["state"])
        self.assertEqual(2, self.fake.full_lists, "an unchanged Watchlist must cost only a 304")

    def test_new_show_goes_to_sonarr_with_all_seasons(self):
        self.fake.watchlist = [show("s", 9)]
        self.tick()
        app, body = self.fake.posts[0]
        self.assertEqual(("sonarr", 9, "/tv", True), (app, body["tvdbId"], body["rootFolderPath"], body["seasonFolder"]))
        self.assertEqual({"monitor": "all", "searchForMissingEpisodes": True}, body["addOptions"])

    def test_title_that_another_tool_added_is_not_added_again(self):
        self.fake.library["radarr"] = [{"id": 5, "tmdbId": 1, "hasFile": False, "isAvailable": False}]
        self.fake.watchlist = [movie("a", 1)]
        self.tick()
        self.assertEqual([], self.fake.posts)
        self.assertEqual({"state": "accepted", "title": "a"}, self.state("plex://movie/a"))

    def test_title_that_another_tool_adds_at_the_same_moment_is_found(self):
        self.fake.watchlist, self.fake.race = [movie("a", 1)], True
        self.tick()
        self.assertEqual("accepted", self.state("plex://movie/a")["state"])

    def test_radarr_outage_is_retried_and_a_title_without_id_is_not_hammered(self):
        self.fake.watchlist = [movie("a", 1), movie("noid", None)]
        self.fake.down = {"radarr"}
        self.tick()
        self.assertEqual("watchlisted", self.state("plex://movie/a")["state"])
        self.fake.down = set()
        self.tick(server.RETRY_SECONDS)
        self.assertEqual(1, len(self.fake.posts))
        self.assertEqual("watchlisted", self.state("plex://movie/noid")["state"])

    def test_plex_error_keeps_the_last_status(self):
        self.fake.watchlist = [movie("a", 1)]
        self.tick()
        self.fake.plex_status = 503
        self.tick(120)
        self.assertIsNotNone(self.state("plex://movie/a"))

    def test_movie_runs_from_search_to_download_to_import(self):
        self.fake.library["radarr"] = [{"id": 5, "tmdbId": 1, "hasFile": False, "isAvailable": True}]
        self.fake.watchlist = [movie("a", 1)]
        self.fake.commands["radarr"] = [{"name": "MoviesSearch", "status": "started", "body": {"movieIds": [5]}}]
        self.tick()
        self.assertEqual("searching", self.state("plex://movie/a")["state"])
        self.fake.commands["radarr"][0]["status"] = "completed"
        self.fake.queue["radarr"] = [{"movieId": 5, "size": 1000, "sizeleft": 250, "trackedDownloadState": "downloading"}]
        self.tick()
        self.assertEqual(("downloading", 75), (self.state("plex://movie/a")["state"], self.state("plex://movie/a")["progress"]))
        self.fake.queue["radarr"][0].update(size=0, sizeleft=0, errorMessage="Aborted, cannot be completed")
        self.tick()
        self.assertNotEqual("downloading", self.state("plex://movie/a")["state"])
        self.fake.queue["radarr"][0].update(size=1000, sizeleft=0, errorMessage="")
        self.tick()
        self.assertEqual("importing", self.state("plex://movie/a")["state"])
        self.fake.queue["radarr"][0].update(trackedDownloadState="importPending")
        self.tick()
        self.assertEqual("importing", self.state("plex://movie/a")["state"])
        self.fake.queue["radarr"], self.fake.library["radarr"][0]["hasFile"] = [], True
        self.tick()
        self.assertEqual("available", self.state("plex://movie/a")["state"])

    def test_show_progress_counts_episodes_and_outlives_the_watchlist(self):
        self.fake.library["sonarr"] = [{"id": 3, "tvdbId": 9, "statistics": {"episodeFileCount": 1, "episodeCount": 4}}]
        self.fake.watchlist = [show("s", 9)]
        # A season pack repeats the size of the whole pack on each episode
        self.fake.queue["sonarr"] = [{"seriesId": 3, "episodeId": e, "size": 900, "sizeleft": 450, "trackedDownloadState": "downloading"} for e in (1, 2)]
        self.tick()
        self.assertEqual(50, self.state("plex://show/s")["progress"])
        self.fake.watchlist = []
        self.tick()
        self.assertEqual("downloading", self.state("plex://show/s")["state"])
        self.fake.queue["sonarr"] = []
        self.tick()
        self.assertIsNone(self.state("plex://show/s"))

    def episode(self, number, season, episode, file=False, aired=True, monitored=True):
        air = "2020-01-01T00:00:00Z" if aired else "2999-01-01T00:00:00Z"
        return {"id": number, "seasonNumber": season, "episodeNumber": episode, "title": f"E{number}",
                "hasFile": file, "monitored": monitored, "airDateUtc": air}

    def test_season_and_episode_progress(self):
        self.fake.library["sonarr"] = [{"id": 3, "tvdbId": 9, "statistics": {"episodeFileCount": 1, "episodeCount": 4}}]
        self.fake.watchlist = [show("s", 9)]
        self.fake.children = {
            "s": [{"index": n, "ratingKey": f"s{n}", "guid": f"plex://season/{n}"} for n in (0, 1, 2)],
            "s0": [], "s1": [{"index": n, "guid": f"plex://episode/1-{n}"} for n in (1, 2)],
            "s2": [{"index": n, "guid": f"plex://episode/2-{n}"} for n in (1, 2, 3)]}
        self.fake.episodes = [self.episode(1, 1, 1, file=True), self.episode(2, 1, 2), self.episode(3, 2, 1),
                              self.episode(4, 2, 2), self.episode(5, 2, 3, aired=False), self.episode(6, 0, 1, monitored=False)]
        self.fake.queue["sonarr"] = [
            {"seriesId": 3, "episodeId": 1, "episodeHasFile": True, "size": 100, "sizeleft": 0, "trackedDownloadState": "downloading"},
            {"seriesId": 3, "episodeId": 2, "size": 100, "sizeleft": 50, "trackedDownloadState": "downloading"},
            {"seriesId": 3, "episodeId": 3, "size": 100, "sizeleft": 0, "trackedDownloadState": "importPending"}]
        self.tick()
        self.assertEqual({"plex://show/s": ("downloading", 62), "plex://season/1": ("downloading", 75),
                          "plex://season/2": ("downloading", 50), "plex://episode/1-2": ("downloading", 50),
                          "plex://episode/2-1": ("importing", 100)},
                         {guid: (i["state"], i["progress"]) for guid, i in self.service.items.items()})
        self.tick()
        self.assertEqual(4, self.fake.children_reads, "Plex ids are read once for each show")

    def test_long_season_reports_every_episode(self):
        self.fake.library["sonarr"] = [{"id": 3, "tvdbId": 9, "statistics": {"episodeFileCount": 0, "episodeCount": 170}}]
        self.fake.watchlist = [show("s", 9)]
        self.fake.children = {"s": [{"index": 1, "ratingKey": "s1", "guid": "plex://season/1"}],
                              "s1": [{"index": n, "guid": f"plex://episode/{n}"} for n in range(1, 171)]}
        self.fake.episodes = [self.episode(n, 1, n) for n in range(1, 171)]
        self.fake.queue["sonarr"] = [{"seriesId": 3, "episodeId": n, "size": 100, "sizeleft": 40} for n in range(1, 171)]
        self.tick()
        self.assertEqual(172, len(self.service.items))

    def test_search_shows_on_the_missing_seasons_and_episodes(self):
        self.fake.library["sonarr"] = [{"id": 3, "tvdbId": 9, "statistics": {"episodeFileCount": 1, "episodeCount": 2}}]
        self.fake.watchlist = [show("s", 9)]
        self.fake.children = {"s": [{"index": n, "ratingKey": f"s{n}", "guid": f"plex://season/{n}"} for n in (1, 2)],
                              "s1": [{"index": 1, "guid": "plex://episode/1-1"}], "s2": [{"index": 1, "guid": "plex://episode/2-1"}]}
        self.fake.episodes = [self.episode(1, 1, 1, file=True), self.episode(2, 2, 1)]
        self.fake.commands["sonarr"] = [{"name": "MissingEpisodeSearch", "status": "started", "body": {"seriesId": 3}}]
        self.tick()
        self.assertEqual({"plex://show/s", "plex://season/2", "plex://episode/2-1"}, set(self.service.items))
        self.assertEqual({"searching"}, {i["state"] for i in self.service.items.values()})

    def test_show_state_survives_a_plex_metadata_error(self):
        self.fake.library["sonarr"] = [{"id": 3, "tvdbId": 9, "statistics": {"episodeFileCount": 0, "episodeCount": 1}}]
        self.fake.watchlist = [show("s", 9)]
        self.fake.queue["sonarr"] = [{"seriesId": 3, "episodeId": 2, "size": 100, "sizeleft": 50}]
        self.tick()
        self.assertEqual(["plex://show/s"], list(self.service.items))

    def test_finished_title_stays_after_the_watchlist_drops_the_title(self):
        self.fake.library["radarr"] = [{"id": 5, "tmdbId": 1, "hasFile": False, "isAvailable": True}]
        self.fake.watchlist = [movie("a", 1), movie("b", 2)]
        self.fake.library["radarr"].append({"id": 6, "tmdbId": 2, "hasFile": False, "isAvailable": True})
        self.fake.queue["radarr"] = [{"movieId": 5, "size": 100, "sizeleft": 1, "trackedDownloadState": "downloading"}]
        self.tick()
        self.fake.queue["radarr"], self.fake.library["radarr"][0]["hasFile"] = [], True
        self.tick()
        self.fake.watchlist = []
        self.tick()
        # An open details page can still show that the title is ready; a title that never arrived goes
        self.assertEqual({"plex://movie/a": "available"}, {k: v["state"] for k, v in self.service.items.items()})
        self.tick(server.KEEP_SECONDS)
        self.assertEqual({}, self.service.items)

    def test_poke_reads_the_watchlist_at_once(self):
        http = server.serve(self.service, "127.0.0.1", 0)
        self.addCleanup(http.server_close)
        self.addCleanup(http.shutdown)
        urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:%d/poke" % http.server_port, method="POST"))
        self.assertTrue(self.service.wake.is_set())

    def test_upgrades_are_not_downloads(self):
        self.fake.library["sonarr"] = [{"id": 3, "tvdbId": 9, "statistics": {"episodeFileCount": 4, "episodeCount": 4}}]
        self.fake.library["radarr"] = [{"id": 5, "tmdbId": 1, "hasFile": True}]
        self.fake.watchlist = [show("s", 9), movie("a", 1)]
        self.fake.queue["sonarr"] = [{"seriesId": 3, "episodeId": 1, "episodeHasFile": True, "size": 100, "sizeleft": 50}]
        self.fake.queue["radarr"] = [{"movieId": 5, "size": 100, "sizeleft": 50}]
        self.tick()
        self.assertEqual({"available"}, {self.state(g)["state"] for g in ("plex://show/s", "plex://movie/a")})

    def test_friends_titles_are_added_but_not_shown(self):
        self.fake.friends = [{"title": "f", "category": "movie", "guids": ["imdb://tt1", "tmdb://44"]}]
        self.tick()
        self.assertEqual([44], [b["tmdbId"] for _, b in self.fake.posts])
        self.assertEqual({}, self.service.items)

    def library_show(self, files, count):
        self.fake.library["sonarr"] = [{"id": 3, "tvdbId": 9, "title": "s", "statistics": {"episodeFileCount": files, "episodeCount": count}}]
        self.fake.plex_ids = {"tvdb://9": "plex://show/s"}
        self.fake.children = {"s": []}

    def test_new_episode_of_a_library_show_counts_only_that_episode(self):
        self.library_show(99, 101)  # One more episode is missing and stays missing
        self.fake.queue["sonarr"] = [{"seriesId": 3, "episodeId": 1, "size": 100, "sizeleft": 90}]
        self.tick()
        self.assertEqual({"state": "downloading", "progress": 10, "title": "s"}, self.state("plex://show/s"))
        self.fake.library["sonarr"][0]["statistics"]["episodeFileCount"], self.fake.queue["sonarr"] = 100, []
        self.tick()
        self.assertTrue(self.state("plex://show/s")["ready"])
        self.assertEqual([], self.fake.posts)
        self.tick(server.KEEP_SECONDS)
        self.assertEqual({}, self.service.items)

    def test_batch_progress_does_not_fall_when_an_episode_arrives(self):
        self.library_show(10, 12)
        self.fake.queue["sonarr"] = [{"seriesId": 3, "episodeId": e, "size": 100, "sizeleft": 50} for e in (1, 2)]
        self.tick()
        self.assertEqual(50, self.state("plex://show/s")["progress"])
        self.fake.library["sonarr"][0]["statistics"]["episodeFileCount"] = 11
        self.fake.queue["sonarr"].pop()
        self.tick()
        self.assertEqual(75, self.state("plex://show/s")["progress"])

    def test_friends_download_shows_once_and_moves_to_the_own_watchlist(self):
        self.fake.friends = [{"title": "f", "category": "movie", "guids": ["tmdb://44"]}]
        self.fake.plex_ids = {"tmdb://44": "plex://movie/f"}
        self.tick()
        self.fake.library["radarr"][0]["title"] = "f"
        self.fake.queue["radarr"] = [{"movieId": 1, "size": 100, "sizeleft": 40}]
        self.tick()
        self.assertEqual({"plex://movie/f": {"state": "downloading", "progress": 60, "title": "f"}}, self.service.items)
        self.fake.watchlist, self.fake.queue["radarr"] = [movie("f", 44)], []
        self.tick(server.FRIENDS_SECONDS)
        self.tick()
        self.assertEqual(["plex://movie/f"], list(self.service.items))
        self.assertEqual(1, len(self.fake.posts))

    def test_aborted_download_is_not_ready(self):
        self.library_show(1, 3)
        self.fake.queue["sonarr"] = [{"seriesId": 3, "episodeId": 1, "size": 100, "sizeleft": 90}]
        self.tick()
        self.fake.queue["sonarr"] = []
        self.tick()
        self.assertEqual({}, self.service.items)

    def test_upgrades_and_blocked_imports_of_other_titles_do_not_show(self):
        self.library_show(4, 4)
        self.fake.library["radarr"] = [{"id": 5, "tmdbId": 1, "title": "a", "hasFile": True}, {"id": 6, "tmdbId": 2, "title": "b", "hasFile": False}]
        self.fake.plex_ids.update({"tmdb://1": "plex://movie/a", "tmdb://2": "plex://movie/b"})
        self.fake.commands["sonarr"] = [{"name": "SeriesSearch", "status": "started", "body": {"seriesId": 3}},
                                        {"name": "MissingEpisodeSearch", "status": "started", "body": {}}]
        self.fake.queue["radarr"] = [{"movieId": 5, "size": 100, "sizeleft": 50}, {"size": 100, "sizeleft": 50},
                                     {"movieId": 6, "size": 100, "sizeleft": 0, "trackedDownloadState": "importBlocked"},
                                     {"movieId": 6, "size": 100, "sizeleft": 0, "trackedDownloadState": "importPending", "trackedDownloadStatus": "warning"}]
        self.tick()
        self.assertEqual({}, self.service.items)
        self.assertEqual(0, self.fake.matches)

    def test_watchlist_title_without_id_follows_its_download(self):
        self.fake.library["radarr"] = [{"id": 5, "tmdbId": 1, "title": "a", "hasFile": False, "statistics": {"movieFileCount": 0}}]
        self.fake.plex_ids = {"tmdb://1": "plex://movie/a"}
        self.fake.watchlist = [movie("a", None)]
        self.fake.queue["radarr"] = [{"movieId": 5, "size": 100, "sizeleft": 50}]
        self.tick()
        self.assertEqual(50, self.state("plex://movie/a")["progress"])
        self.fake.queue["radarr"][0]["sizeleft"] = 20
        self.tick()
        self.assertEqual((80, 1), (self.state("plex://movie/a")["progress"], self.fake.matches))

    def test_title_that_plex_does_not_know_is_not_looked_up_on_each_pass(self):
        self.library_show(1, 2)
        self.fake.plex_ids = {}
        self.fake.queue["sonarr"] = [{"seriesId": 3, "episodeId": 1, "size": 100, "sizeleft": 90}]
        self.tick()
        self.tick()
        self.assertEqual(({}, 1), (self.service.items, self.fake.matches))

    def test_http_client_gets_the_status_and_no_secrets(self):
        self.tick()
        http = server.serve(self.service, "127.0.0.1", 0)
        self.addCleanup(http.server_close)
        self.addCleanup(http.shutdown)
        url = "http://127.0.0.1:%d" % http.server_port
        self.assertEqual({}, json.load(urllib.request.urlopen(url + "/status")))
        self.fake.watchlist = [movie("a", 1)]
        self.tick()
        body = urllib.request.urlopen(url + "/status").read().decode()
        self.assertIn("plex://movie/a", body)
        self.assertNotIn("secret", body)


if __name__ == "__main__":
    unittest.main()
