"""Apple Music's official most-played song chart for the Hong Kong storefront."""

from threading import Lock
from time import monotonic
from urllib.parse import urlsplit

import requests


STOREFRONT_ID = '143463'
CHART_FEED = 'https://rss.marketingtools.apple.com/api/v2/hk/music/most-played/100/songs.json'
CHART_TTL = 15 * 60
_chart_lock = Lock()
_cached_tracks = []
_expires_at = 0


def _load_tracks():
    response = requests.get(CHART_FEED, timeout=(3, 12))
    response.raise_for_status()
    rows = response.json()['feed']['results']
    tracks = [row for row in rows if row.get('kind') == 'songs' and
              str(row.get('id', '')).isascii() and str(row.get('id', '')).isdecimal() and row.get('name')]
    if not tracks:
        raise ValueError('Apple Music chart is empty')
    return tracks


def _chart():
    global _cached_tracks, _expires_at
    with _chart_lock:
        if not _cached_tracks or monotonic() >= _expires_at:
            _cached_tracks = _load_tracks()
            _expires_at = monotonic() + CHART_TTL
        return _cached_tracks


def fetch_apple():
    top = _chart()[0]
    cover = top.get('artworkUrl100') or ''
    parsed = urlsplit(cover)
    if parsed.scheme != 'https' or not (parsed.hostname or '').endswith('.mzstatic.com'):
        cover = ''
    return [{'id': STOREFRONT_ID, 'title': '香港热门歌曲榜', 'cover': cover,
             'url': 'https://music.apple.com/hk/charts'}]


def fetch_apple_tracks(playlist_id):
    if playlist_id != STOREFRONT_ID:
        return []
    return [{'id': str(row['id']), 'song_name': row['name'], 'singers': row.get('artistName') or '',
             'album': '', 'duration': ''} for row in _chart()]
