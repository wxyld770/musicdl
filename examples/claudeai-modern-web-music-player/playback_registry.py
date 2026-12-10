"""Bounded playback tokens and short-lived reuse of an exact recording."""

import threading
import time
import uuid
from collections import OrderedDict
from concurrent.futures import Future

from player_sources import PrefetchBusy


class TrackRegistry:
    def __init__(self, limit=2048, reuse_ttl=180, token_ttl=7200, clock=time.monotonic):
        self._limit = limit
        self._reuse_ttl = reuse_ttl
        self._token_ttl = token_ttl
        self._clock = clock
        self._lock = threading.Lock()
        self._tracks = OrderedDict()
        self._by_track = {}
        self._pending = {}

    @staticmethod
    def _key(source, identifier):
        return (source, str(identifier)) if identifier is not None and str(identifier) else None

    def _discard(self, token):
        entry = self._tracks.pop(token, None)
        if entry and self._by_track.get(entry['key']) == token:
            del self._by_track[entry['key']]

    def invalidate(self, token):
        with self._lock:
            self._discard(token)

    def get(self, token):
        with self._lock:
            entry = self._tracks.get(token)
            if entry is not None:
                if self._clock() - entry['created'] >= self._token_ttl:
                    self._discard(token)
                    return None
                self._tracks.move_to_end(token)
            return entry

    def _cached(self, key, failed_token=None):
        token = self._by_track.get(key)
        if token is None:
            return None
        if token == failed_token:
            self._discard(token)
            return None
        entry = self._tracks[token]
        if self._clock() - entry['created'] >= min(self._reuse_ttl, self._token_ttl):
            del self._by_track[key]
            return None
        self._tracks.move_to_end(token)
        return token, entry['song_info']

    def publish(self, song, source):
        key = self._key(source, song.identifier)
        with self._lock:
            cached = self._cached(key)
            if cached is not None:
                return cached
            token = uuid.uuid4().hex[:16]
            self._tracks[token] = {
                'song_info': song, 'source': source, 'key': key, 'created': self._clock(),
                'headers': dict(song.default_download_headers or {}),
                'cookies': dict(song.default_download_cookies or {}),
            }
            if key is not None:
                self._by_track[key] = token
            if len(self._tracks) > self._limit:
                self._discard(next(iter(self._tracks)))
            return token, song

    def add(self, song, source):
        return self.publish(song, source)[0]

    def resolve(self, source, identifier, load, *, failed_token=None, prefetch=False):
        key = self._key(source, identifier)
        if key is None:
            song = load()
            return self.publish(song, source) if song is not None else None
        with self._lock:
            cached = self._cached(key, failed_token)
            if cached is not None:
                return cached
            future = self._pending.get(key)
            leader = future is None
            if leader:
                future = self._pending[key] = Future()
            elif prefetch:
                raise PrefetchBusy
        if not leader:
            try:
                return future.result()
            except PrefetchBusy:
                # The background request couldn't reserve a worker. A click can.
                return self.resolve(source, identifier, load, failed_token=failed_token)
        try:
            song = load()
            result = self.publish(song, source) if song is not None else None
        except BaseException as exc:
            with self._lock:
                self._pending.pop(key)
                future.set_exception(exc)
            raise
        with self._lock:
            self._pending.pop(key)
            if result is None:
                result = self._cached(key)
            future.set_result(result)
        return result
