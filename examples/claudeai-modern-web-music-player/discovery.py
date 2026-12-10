"""Public playlist discovery for the web player's source selector."""
from dataclasses import dataclass, field
from functools import lru_cache
from threading import Lock
from time import monotonic

from flask import Blueprint, abort, current_app, jsonify
from werkzeug.exceptions import HTTPException

from discovery_apple import fetch_apple, fetch_apple_tracks
from discovery_migu_kuwo import fetch_kuwo, fetch_kuwo_tracks, fetch_migu, fetch_migu_tracks
from discovery_netease_qq import fetch_netease, fetch_netease_tracks, fetch_qq, fetch_qq_tracks
from discovery_streetvoice import PLAYLIST_KEY, fetch_streetvoice, fetch_streetvoice_tracks


FETCHERS = {
    'AppleMusicClient': fetch_apple,
    'MiguMusicClient': fetch_migu,
    'NeteaseMusicClient': fetch_netease,
    'KuwoMusicClient': fetch_kuwo,
    'QQMusicClient': fetch_qq,
    'StreetVoiceMusicClient': fetch_streetvoice,
}
TRACK_FETCHERS = {
    'AppleMusicClient': fetch_apple_tracks,
    'MiguMusicClient': fetch_migu_tracks,
    'NeteaseMusicClient': fetch_netease_tracks,
    'KuwoMusicClient': fetch_kuwo_tracks,
    'QQMusicClient': fetch_qq_tracks,
    'StreetVoiceMusicClient': fetch_streetvoice_tracks,
}
FRESH_SECONDS = 15 * 60
STALE_SECONDS = 24 * 60 * 60
RETRY_SECONDS = 5


@dataclass
class FeedCache:
    lock: Lock = field(default_factory=Lock)
    items: list = field(default_factory=list)
    updated: float = 0
    retry_after: float = 0

    def read(self, load, label, error):
        with self.lock:
            now = monotonic()
            if self.updated and now - self.updated < FRESH_SECONDS:
                return self.items, False
            if now >= self.retry_after:
                try:
                    items = load()
                except Exception:
                    current_app.logger.warning('Playlist provider unavailable: %s', label, exc_info=True)
                    self.retry_after = monotonic() + RETRY_SECONDS
                else:
                    self.items = items
                    self.updated = monotonic()
                    return items, False
            if self.updated and monotonic() - self.updated < STALE_SECONDS:
                return self.items, True
            abort(503, error)


feeds = {source: FeedCache() for source in FETCHERS}


def popular_playlists(source):
    if source not in FETCHERS:
        return jsonify(error='未知音乐源'), 404
    def load():
        items = FETCHERS[source]()
        if not items:
            raise ValueError('Empty playlist feed')
        return items[:12]

    items, stale = feeds[source].read(load, source, '暂时无法获取该平台的歌单')
    return jsonify(items=items, stale=stale)


@lru_cache(maxsize=64)
def _playlist_cache(source, playlist_id):
    return FeedCache()


def _playlist_tracks(source, playlist_id):
    valid_id = (PLAYLIST_KEY.fullmatch(playlist_id) if source == 'StreetVoiceMusicClient' else
                1 <= len(playlist_id) <= 24 and playlist_id.isascii() and playlist_id.isdigit())
    if source not in TRACK_FETCHERS or not valid_id:
        abort(404, '找不到这张歌单')
    items, _ = _playlist_cache(source, playlist_id).read(
        lambda: TRACK_FETCHERS[source](playlist_id), f'{source}/{playlist_id}', '暂时无法获取这张歌单，请重试'
    )
    return items


def create_discovery(resolve_playback):
    discovery = Blueprint('discovery', __name__, url_prefix='/api/discovery')
    discovery.add_url_rule('/<source>', view_func=popular_playlists)

    @discovery.errorhandler(HTTPException)
    def discovery_error(error):
        return jsonify(error=error.description), error.code

    @discovery.get('/<source>/<playlist_id>/tracks')
    def playlist_tracks(source, playlist_id):
        return jsonify(items=_playlist_tracks(source, playlist_id))

    @discovery.post('/<source>/<playlist_id>/tracks/<track_id>/resolve')
    def playlist_track_playback(source, playlist_id, track_id):
        tracks = _playlist_tracks(source, playlist_id)
        track = next((track for track in tracks if track['id'] == track_id), None)
        if track is None:
            abort(404, '歌单中没有这首歌')
        if track.get('web_playable') is False:
            abort(403, '平台限制这首歌在网页上播放')
        payload = resolve_playback(source, track)
        if payload is None:
            if source == 'MiguMusicClient':
                abort(502, '未获取到咪咕的可用播放地址，可切换音源搜索这首歌')
            abort(502, '该音源暂时无法播放这首歌')
        return jsonify(track=payload)

    return discovery
