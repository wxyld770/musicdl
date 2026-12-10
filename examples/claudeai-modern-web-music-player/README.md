<div align="right">

**English** · [简体中文](README.zh-CN.md)

</div>

# Soundtrack · 声轨

A modern web-based music **search / download / player** built on top of [musicdl](https://github.com/CharlesPikachu/musicdl).
All integrated sources are selected on first visit. They include NetEase, QQ Music, Kugou, Qianqian, Ximalaya, Lizhi FM, LRTS, Apple Music and StreetVoice. The source picker supports filtering by Chinese or English name, selecting all sources and clearing the selection. The browser remembers manual changes.

## Why it doesn't freeze

musicdl's search is slow because it resolves the **real audio URL for every single result** (multiple network round-trips). A naive blocking `music_client.search()` makes the UI hang for 10–30 seconds. This project avoids that with a few techniques:

- **Per-result streaming.** The backend drives musicdl's `_search` directly, watches the result list it fills in as it resolves each track, and pushes every track to the browser the instant it's ready via Server-Sent Events (SSE). Results appear one by one instead of all at once after a long wait.
- Searches run in batches with a bounded number of processes. A timeout or cancellation frees the corresponding worker. Results already received remain usable.
- Direct audio streams through a backend proxy with HTTP Range support. Apple Music, StreetVoice and YouTube use the platform's embedded player. Playback availability depends on the platform, region and user's account there. Use the app's previous/next buttons to change tracks manually.
- **Live download progress.** Chunked downloads report downloaded MB and speed in real time.

## Run

```bash
# From the root of this checkout
python -m pip install setuptools wheel
PYTHONPATH=. python -m pip install --no-build-isolation . -r examples/claudeai-modern-web-music-player/requirements.txt
cd examples/claudeai-modern-web-music-player
python app.py
# open http://127.0.0.1:5000 in your browser
```

Use `PORT=8080 python app.py` to pick a different port. Downloaded files are saved under `downloads/<source>/`.

## Accounts and playlists

Guests can search and play music. Register or sign in to save favorites and organize tracks into private playlists. The same track can appear in multiple playlists. Signing into the same server from another device restores access to your library.

Accounts, login sessions, favorites and playlist memberships are stored in `instance/player.sqlite3` inside this example. Set `MUSICDL_DB` to a persistent database path when deploying. Behind an HTTPS reverse proxy, preserve the original Host header and set `MUSICDL_COOKIE_SECURE=1`. When you play a saved track, the player requests a fresh audio URL from its original source.

> ⚠️ You need a network environment that can reach the music platforms. For learning and research only — please respect copyright and each platform's terms of service.

## Usage

- The home view shows public playlists or charts for selected sources with a discovery feed. Select a cover to view tracks and play them on the page. Other selected providers are available in keyword search.
- Type a keyword in the top bar to search; results stream in one by one.
- Double-click a track to play it. Direct audio results also have a download button. Embedded players provide their own playback controls.
- Bottom player bar: previous / play-pause / next, seek, volume, live spectrum.
- The "词" button opens the synced lyrics panel; the button in the bottom-right opens the downloads list.
- Shortcuts: `Space` to play/pause, `Alt+←/→` for previous/next track.

## Structure

```
app.py             Flask backend: streaming search (SSE) / audio proxy (Range) / cover proxy / download progress (SSE)
static/index.html  UI markup
static/style.css   Visual styling (dark "recording-studio" theme)
static/app.js      Frontend logic: streaming render / Web Audio spectrum / synced lyrics / downloads
```

## Configuration

`player_sources.py` defines the search providers, concurrency and timeouts:

- `SOURCE_NAMES` lists integrated providers. Register home feeds in `discovery.py`.
- `SEARCH_SIZE_PER_SOURCE` — how many tracks to resolve per source (larger = slower).
- `PER_SOURCE_TIMEOUT` — per-source timeout in seconds.

When a platform returns no playable address, search the other selected providers for the same title. New sources require a browser-compatible audio format or an official embedded player.

## Credits

Built on [CharlesPikachu/musicdl](https://github.com/CharlesPikachu/musicdl).
