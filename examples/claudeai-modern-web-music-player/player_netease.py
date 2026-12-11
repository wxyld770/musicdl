"""Anonymous NetEase catalog search and verification of public MP3s."""

import json
import re
import time
import unicodedata
from urllib.parse import urlsplit

import requests

from musicdl.modules.utils.data import SongInfo


_API = 'https://music.163.com/api'
_COVER = re.compile(r'翻唱|(?<![a-z])cover(?![a-z])', re.I)


def _cdn_url(value):
    if not isinstance(value, str):
        return ''
    try:
        url = urlsplit(value)
        if (url.scheme in {'http', 'https'} and url.port is None and
                re.fullmatch(r'[a-z0-9-]+\.music\.126\.net', url.netloc)):
            return url._replace(scheme='https').geturl()
    except ValueError:
        pass
    return ''


def _terms(value):
    return re.findall(r'[^\W_]+', unicodedata.normalize('NFKC', value).casefold())


def _names(artists):
    return [a['name'] for a in artists or [] if isinstance(a, dict) and a.get('name')]


def _rank(row, words, covers):
    title = row.get('name') or ''
    original = row.get('originSongSimpleData') or {}
    if covers and row.get('originCoverType') != 2 and not _COVER.search(title):
        return None
    artists = _names(row.get('ar'))
    fields = [title, *artists, *(row.get('alia') or [])]
    if covers:
        fields.extend([original.get('name') or '', *_names(original.get('artists'))])
    searchable = [''.join(_terms(field)) for field in fields]
    # Accept joined artist + title queries too, while dropping unrelated suggestions.
    for artist in searchable[1:1 + len(artists)]:
        searchable.extend([artist + searchable[0], searchable[0] + artist])
    if not all(any(word in field for field in searchable) for word in words):
        return None
    if covers:
        query = ''.join(words)
        if ''.join(_terms(original.get('name') or '')) == query or searchable[0].startswith(query):
            return 0
        return 1
    return 0


def _verified_mp3(session, url):
    try:
        with session.get(url, headers={'Range': 'bytes=0-15'}, allow_redirects=False,
                         stream=True, timeout=(1.5, 2)) as response:
            ctype = response.headers.get('Content-Type', '').split(';')[0].lower()
            if response.status_code not in (200, 206) or ctype not in {'audio/mpeg', 'audio/mp3'}:
                return False
            prefix = next(response.iter_content(16), b'')
            return prefix.startswith(b'ID3') or (len(prefix) >= 2 and prefix[0] == 255 and prefix[1] & 224 == 224)
    except requests.RequestException:
        return False


def _track(row, ext, **playback):
    album = row.get('al') or {}
    seconds = (row.get('dt') or 0) // 1000
    return SongInfo(source='NeteaseMusicClient', identifier=str(row['id']), ext=ext,
                    song_name=row['name'], singers=' / '.join(_names(row.get('ar'))),
                    album=album.get('name'), cover_url=_cdn_url(album.get('picUrl')),
                    duration_s=seconds, duration=f'{seconds // 60}:{seconds % 60:02d}', **playback)


def search_public_netease(keyword, limit, *, cancelled=None):
    """Yield up to limit public MP3s, followed by up to limit provider-restricted records."""
    deadline = time.monotonic() + 8

    def stopped():
        return (cancelled is not None and cancelled.is_set()) or time.monotonic() >= deadline

    if limit < 1 or not keyword.strip() or stopped():
        return
    covers = bool(_COVER.search(keyword))
    words = _terms(_COVER.sub(' ', keyword) if covers else keyword)
    if not words and not covers:
        return
    with requests.Session() as session:
        def fetch(path, params):
            response = session.get(_API + path, params=params, timeout=(2, 3), allow_redirects=False)
            response.raise_for_status()
            data = response.json()
            if data.get('code') != 200:
                raise ValueError('NetEase catalog unavailable')
            return data

        catalog = fetch('/cloudsearch/pc', {'s': keyword, 'type': 1, 'limit': min(32, limit * 4)})
        candidates = {}
        for row in (catalog.get('result') or {}).get('songs') or []:
            identifier = row.get('id')
            if type(identifier) is not int or identifier <= 0 or not row.get('name') or identifier in candidates:
                continue
            rank = _rank(row, words, covers)
            if rank is not None:
                candidates[identifier] = (rank, row)
        if not candidates or stopped():
            return
        batch = fetch('/song/enhance/player/url', {'ids': json.dumps(list(candidates)), 'br': 320000})
        media = {item['id']: item for item in batch.get('data') or [] if item.get('id') in candidates}
        restricted = set()
        emitted = 0
        for _, row in sorted(candidates.values(), key=lambda pair: pair[0]):
            if cancelled is not None and cancelled.is_set():
                return
            item = media.get(row['id'], {})
            if item.get('freeTrialInfo') is not None or (
                    item and not item.get('url') and (item.get('fee') in (1, 4) or row.get('fee') in (1, 4))):
                restricted.add(row['id'])
                continue
            if (emitted >= limit or stopped() or item.get('code') != 200 or item.get('type') != 'mp3'):
                continue
            url = _cdn_url(item.get('url'))
            if not url or not _verified_mp3(session, url):
                continue
            if cancelled is not None and cancelled.is_set():
                return
            size = item.get('size') or 0
            yield _track(row, 'mp3', file_size_bytes=size, file_size=f'{size / 1024 ** 2:.2f} MB' if size else '',
                         download_url=url, download_url_status={'ok': True, 'ctype': 'audio/mpeg'})
            emitted += 1
        for identifier in candidates:
            if cancelled is not None and cancelled.is_set():
                return
            if identifier in restricted:
                yield _track(candidates[identifier][1], 'catalog')
                limit -= 1
                if limit <= 0:
                    return
