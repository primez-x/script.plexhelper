# Plex Helper

Plex data for Kodi skins. Arctic Fuse 3 uses Plex Helper to show the search and download progress of Plex
Watchlist titles. This project is not affiliated with Plex.

The repository has two parts:

- The Kodi add-on `script.plexhelper` (this folder). The add-on reads the server and sets Home window properties.
- The server in `server/`. The server runs next to Plex, Radarr and Sonarr.

## Server

The server checks the Plex Watchlist every 4 seconds and sends new titles to Radarr or Sonarr. With
`FRIENDS=true`, the server also sends titles from the Watchlists of friends. The server never removes a title.

`GET /status` returns the state of each title: `{"plex://movie/…": {"title": …, "state": …, "progress": …}}`.
`POST /poke` makes the server read the Watchlist now.

The answer also holds every other new download and search in Radarr and Sonarr, such as a new episode of a show
in the library. Upgrades of files in the library and imports that wait for a person are not in the answer. `ready` is
`true` for one hour after new files of a title arrive.

While a show searches or downloads, the answer also holds the seasons and episodes in progress.

| State | Meaning |
|---|---|
| `watchlisted` | Not in Radarr or Sonarr yet |
| `accepted` | In Radarr or Sonarr, but no search or download runs. Often the title is not released yet |
| `searching` | A search runs |
| `downloading` | `progress` is 0 to 99. A Watchlist show counts each aired episode, and another show counts the episodes of the active download |
| `importing` | The download is complete |
| `available` | The files are in place |

The answer has no keys, but `/status` needs no password. Keep the port inside your home network.

```yaml
plexhelper:
  build: ./script.plexhelper/server
  environment:
    - PLEX_DISCOVER_URL=https://discover.provider.plex.tv
    - PLEX_METADATA_URL=https://metadata.provider.plex.tv
    - PLEX_PREFERENCES=/config/plex.xml
    - RADARR_URL=http://radarr:7878
    - RADARR_CONFIG=/config/radarr.xml
    - RADARR_PROFILE=name of a Radarr quality profile
    - RADARR_ROOT=/data/Media/Movies
    - SONARR_URL=http://sonarr:8989
    - SONARR_CONFIG=/config/sonarr.xml
    - SONARR_PROFILE=name of a Sonarr quality profile
    - SONARR_ROOT=/data/Media/TV
    - FRIENDS=true
  volumes:
    - /path/to/Plex Media Server/Preferences.xml:/config/plex.xml:ro
    - /path/to/radarr/config.xml:/config/radarr.xml:ro
    - /path/to/sonarr/config.xml:/config/sonarr.xml:ro
  ports:
    - 8475:8475
```

The server reads the Plex token and the Radarr and Sonarr keys from these files.

## Add-on

Set the address of the server in the add-on settings. The skin reads these Home window properties:

- `PlexHelper.Watchlist.Searching`, `PlexHelper.Watchlist.Active`: Plex ids as `|plex://movie/…|plex://show/…|`.
- `PlexHelper.Detail.State` (`searching`, `downloading`, `importing` or `available`) and `PlexHelper.Detail.Progress`:
  the title on the open details page.
- `PlexHelper.Downloads.State` (`searching`, `downloading`, `importing` or `ready`), `.Title` (empty for more than one
  title), `.Count` and `.Progress`: one status for all titles in progress.
- `PlexHelper.Downloads.Keys`: the Plex keys of these titles, with a dot between them. A row with focus keeps its titles.
- `PlexHelper.Downloads.RowFocused`: `true` while an item with the property `PlexDownload` has focus on Home.
- `PlexHelper.Watchlist.Ring.N`: Plex ids of the downloads that are N percent done.

## Test

`python3 -m unittest discover -s tests`
