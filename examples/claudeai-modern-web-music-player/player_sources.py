"""Keyword-search providers whose public audio can be served by the web player."""

import hashlib
import logging
import multiprocessing
import re
import threading
import time
from contextlib import ExitStack
from urllib.parse import urlsplit

import requests

from musicdl.modules.utils.data import SongInfo
from musicdl.modules.utils.misc import AudioLinkTester, usesearchheaderscookies


# Order doubles as scheduling priority when the user selects every platform.
SOURCE_NAMES = {
    'NeteaseMusicClient': ('网易云音乐', 'Netease'),
    'DouyinMusicClient': ('抖音', '抖音'),
    'QQMusicClient': ('QQ音乐', 'QQ'),
    'MiguMusicClient': ('咪咕音乐', 'Migu'),
    'KuwoMusicClient': ('酷我音乐', 'Kuwo'),
    'KugouMusicClient': ('酷狗音乐', 'Kugou'),
    'AppleMusicClient': ('Apple Music', 'Apple Music'),
    'YouTubeMusicClient': ('YouTube', 'YouTube'),
    'StreetVoiceMusicClient': ('街声', 'StreetVoice'),
    'BilibiliMusicClient': ('哔哩哔哩', 'Bilibili'),
    'QianqianMusicClient': ('千千音乐', 'Qianqian'),
    'JooxMusicClient': ('JOOX', 'JOOX'),
    'XimalayaMusicClient': ('喜马拉雅', 'Ximalaya'),
    'LizhiMusicClient': ('荔枝FM', 'Lizhi'),
    'QingtingMusicClient': ('蜻蜓FM', 'Qingting'),
    'LRTSMusicClient': ('懒人听书', 'LRTS'),
    'FiveSingMusicClient': ('5sing原创音乐', '5sing'),
    'BodianMusicClient': ('波点音乐', 'Bodian'),
    'AudiusMusicClient': ('Audius', 'Audius'),
    'CCMixterMusicClient': ('ccMixter', 'ccMixter'),
    'FMAMusicClient': ('Free Music Archive', 'FMA'),
    'JamendoMusicClient': ('Jamendo', 'Jamendo'),
    'OpenGameArtMusicClient': ('OpenGameArt', 'OpenGameArt'),
    'SunoMusicClient': ('Suno', 'Suno'),
    'WikimediaCommonsMusicClient': ('维基共享资源', 'Wikimedia'),
}
# Search order is separate from the source picker order. The first wave favors
# domestic catalogs so a search can show useful results before slower foreign
# providers finish.
DOMESTIC_SEARCH_ORDER = (
    'KuwoMusicClient', 'MiguMusicClient', 'QQMusicClient', 'NeteaseMusicClient',
    'KugouMusicClient', 'BilibiliMusicClient', 'QianqianMusicClient',
    'XimalayaMusicClient', 'LizhiMusicClient', 'QingtingMusicClient',
    'LRTSMusicClient', 'FiveSingMusicClient', 'BodianMusicClient', 'DouyinMusicClient',
)
SUPPORTED_SOURCES = {key: {'label': label, 'short': short, 'default': True}
                     for key, (label, short) in SOURCE_NAMES.items()}
SEARCH_SOURCE_ORDER = [source for source in DOMESTIC_SEARCH_ORDER if source in SUPPORTED_SOURCES]
SEARCH_SOURCE_ORDER.extend(source for source in SOURCE_NAMES if source not in SEARCH_SOURCE_ORDER)
EMBED_SOURCES = {'AppleMusicClient', 'YouTubeMusicClient', 'StreetVoiceMusicClient', 'DouyinMusicClient'}
FAST_SEARCH_SOURCES = ('NeteaseMusicClient', 'DouyinMusicClient', 'AppleMusicClient', 'StreetVoiceMusicClient')
WEB_FORMATS = {'mp3', 'mp4', 'm4a', 'aac', 'flac', 'wav', 'ogg', 'opus', 'webm'}
# Kuwo serves these two shared audio messages in place of unrelated recordings.
# Check the bytes as well as the size so genuine short tracks stay playable.
KUWO_NOTICE_SIZES = frozenset({16009, 76979})
NOTICE_PREFIX_BYTES = 1024
_KUWO_NOTICE_HASHES = {
    'de0edf89ca2fe361610c64e903f08f57bc5fc4234349769b6a09a2c843012d69',
    '175e71a38c1321d77b59b5a9dd5c2e9985abf106823837726ee8be3a4ac96cd5',
}
SEARCH_SIZE_PER_SOURCE = 8
MAX_CONCURRENT_SOURCES = 3
MAX_SEARCH_SOURCES = MAX_CONCURRENT_SOURCES - 1
PER_SOURCE_TIMEOUT = 35
_slots = threading.BoundedSemaphore(MAX_CONCURRENT_SOURCES)
_search_slots = threading.BoundedSemaphore(MAX_SEARCH_SOURCES)
_prefetch_slot = threading.BoundedSemaphore(1)


class PrefetchBusy(Exception):
    """Background work yields immediately when no search capacity is available."""


def fast_source_results(source, keyword, *, cancelled):
    if cancelled.is_set():
        return
    if source == 'NeteaseMusicClient':
        from player_netease import search_public_netease
        yield from search_public_netease(keyword, SEARCH_SIZE_PER_SOURCE, cancelled=cancelled)
        return
    from player_embeds import search_embedded
    for song in search_embedded(source, keyword, None, SEARCH_SIZE_PER_SOURCE):
        if cancelled.is_set():
            break
        yield song


def is_kuwo_notice(prefix):
    return hashlib.sha256(prefix[:NOTICE_PREFIX_BYTES]).hexdigest() in _KUWO_NOTICE_HASHES


def is_web_playable(track):
    """Accept only tracks with a usable public URL and no explicit failed probe."""
    if not isinstance(track.download_url, str) or urlsplit(track.download_url).scheme not in {'http', 'https'}:
        return False
    if str(track.ext).lower().lstrip('.') not in WEB_FORMATS:
        return False
    if track.protocol == 'HLS' or str(track.file_size).upper() == 'HLS':
        return False
    if urlsplit(track.download_url).path.lower().endswith('.m3u8'):
        return False
    status = track.download_url_status
    if not isinstance(status, dict) or not status.get('ok') or not track.with_valid_download_url:
        return False
    content_type = str(status.get('ctype') or '').partition(';')[0].strip().lower()
    if content_type in {'text/html', 'application/json', 'text/xml', 'application/xml'}:
        return False
    if track.source != 'KuwoMusicClient' or track.file_size_bytes not in KUWO_NOTICE_SIZES:
        return True
    headers = {**(track.default_download_headers or {}), 'Range': f'bytes=0-{NOTICE_PREFIX_BYTES - 1}'}
    try:
        with requests.get(track.download_url, headers=headers, cookies=track.default_download_cookies,
                          stream=True, timeout=(2, 3)) as response:
            if response.status_code not in (200, 206):
                return False
            prefix = AudioLinkTester.sampleresponsebytes(response, max_bytes=NOTICE_PREFIX_BYTES)
    except requests.RequestException:
        return False
    return len(prefix) == NOTICE_PREFIX_BYTES and not is_kuwo_notice(prefix)


_context = multiprocessing.get_context('forkserver' if 'forkserver' in multiprocessing.get_all_start_methods() else 'spawn')
if _context.get_start_method() == 'forkserver':
    # Load read-only dependencies in a clean interpreter, before starting any worker threads.
    _context.set_forkserver_preload(['musicdl.modules.sources'])


class _QuietProgress:
    def add_task(self, *args, **kwargs):
        return 0

    def __getattr__(self, name):
        return lambda *args, **kwargs: None


def _build_client(source):
    from musicdl.modules.sources import BuildMusicClient

    options = dict(type=source, disable_print=True, max_retries=1,
                   search_size_per_source=SEARCH_SIZE_PER_SOURCE, search_size_per_page=SEARCH_SIZE_PER_SOURCE)
    if source in {'XimalayaMusicClient', 'LizhiMusicClient', 'QingtingMusicClient'}:
        options['allowed_search_types'] = ['track']
    if source == 'XimalayaMusicClient':
        options['public_search_audio_only'] = True
    client = BuildMusicClient(module_cfg=options)
    if hasattr(client, '_parsewiththirdpartapis'):
        client._parsewiththirdpartapis = lambda **kwargs: SongInfo(source=source)
    if source in {'BilibiliMusicClient', 'NeteaseMusicClient'}:
        # The CLI ships account cookies. Web requests use anonymous provider access.
        client.default_cookies = {}
        client.default_search_cookies = {}
        client.default_parse_cookies = {}
        client.default_download_cookies = {}
    if source == 'JooxMusicClient':
        client.auth_info = {'wmid': '', 'session_key': ''}
    if source == 'AudiusMusicClient':
        for headers in (client.default_search_headers, client.default_parse_headers):
            headers.pop('authorization', None)
    return client


_TRACK_ID_FIELDS = {'KuwoMusicClient': 'musicrid', 'NeteaseMusicClient': 'id', 'QQMusicClient': 'mid'}


@usesearchheaderscookies
def _resolve_catalog_id(client, source, identifier, metadata):
    pattern = r'[a-zA-Z0-9]{1,32}' if source == 'QQMusicClient' else r'[0-9]{1,24}'
    identifier = str(identifier)
    if not re.fullmatch(pattern, identifier):
        return None

    row = {_TRACK_ID_FIELDS[source]: int(identifier) if source == 'NeteaseMusicClient' else identifier}
    if metadata and metadata.get('song_name'):
        title, artist = metadata['song_name'], metadata.get('singers') or ''
        album, cover = metadata.get('album') or '', metadata.get('cover_url') or ''
        duration = 0
        parts = str(metadata.get('duration') or '').split(':')
        if len(parts) <= 3 and all(re.fullmatch(r'[0-9]{1,4}', part) for part in parts):
            for part in parts:
                duration = duration * 60 + int(part)
        if source == 'KuwoMusicClient':
            row.update(name=title, artist=artist, album=album, pic=cover, duration=duration)
        elif source == 'NeteaseMusicClient':
            row.update(name=title, ar=[{'name': artist}], al={'name': album, 'picUrl': cover}, dt=duration * 1000)
        # QQ's official resolver looks up the media ID for this recording by song MID.
    song = client._parsewithofficialapiv1(row, request_overrides={'timeout': (3, 6)})
    return song if song.with_valid_download_url and str(song.identifier) == identifier else None


def _search_source(connection, source, keyword, identifier, metadata=None):
    """Send compact, playable tracks as upstream appends them to its result list."""
    try:
        if source in EMBED_SOURCES:
            from player_embeds import search_embedded

            for song in search_embedded(source, keyword, identifier, SEARCH_SIZE_PER_SOURCE):
                connection.send(('track', song))
            connection.send(('done', None))
            return
        client = _build_client(source)

        class Results(list):
            def append(self, song):
                for track in song.episodes or [song]:
                    if len(self) >= SEARCH_SIZE_PER_SOURCE:
                        return
                    headers = dict(client.default_download_headers or {})
                    cookies = dict(client.default_download_cookies or {})
                    headers.update(track.default_download_headers or {})
                    cookies.update(track.default_download_cookies or {})
                    track.default_download_headers, track.default_download_cookies = headers, cookies
                    if not is_web_playable(track):
                        continue
                    track.raw_data, track.downloaded_contents = {}, None
                    connection.send(('track', track))
                    super().append(track)

        results = Results()
        if identifier and source in _TRACK_ID_FIELDS:
            song = _resolve_catalog_id(client, source, identifier, metadata)
            if song is not None:
                results.append(song)
        elif source == 'MiguMusicClient' and identifier:
            song = client.resolve_track(keyword, identifier)
            if song is not None:
                results.append(song)
        else:
            urls = client._constructsearchurls(keyword=keyword, rule={}, request_overrides={})
            for url in urls:
                client._search(keyword=keyword, search_url=url, request_overrides={},
                               song_infos=results, progress=_QuietProgress())
                if len(results) >= SEARCH_SIZE_PER_SOURCE:
                    break
        connection.send(('done', None))
    except Exception:
        logging.getLogger(__name__).exception('Music source search failed: %s', source)
        connection.send(('error', '该音乐源搜索暂时不可用'))
    finally:
        connection.close()


def source_results(source, keyword, *, identifier=None, foreground=False, cancelled=None, prefetch=False, metadata=None):
    """Keep the worker slot until a slow, blocked or cancelled client has exited."""
    queued_until = time.monotonic() + PER_SOURCE_TIMEOUT
    with ExitStack() as acquired:
        slots = (_slots,) if foreground else (_search_slots, _slots)
        if prefetch:
            slots = (_prefetch_slot, _search_slots, _slots)
        for slot in slots:
            if prefetch:
                if not slot.acquire(blocking=False):
                    raise PrefetchBusy
                acquired.callback(slot.release)
                continue
            while not slot.acquire(timeout=0.2):
                if cancelled and cancelled.is_set():
                    return
                if time.monotonic() >= queued_until:
                    raise TimeoutError
            acquired.callback(slot.release)
        if prefetch:
            if not _slots.acquire(blocking=False):
                raise PrefetchBusy
            _slots.release()
        if cancelled and cancelled.is_set():
            return
        reader, writer = _context.Pipe(duplex=False)
        worker = _context.Process(target=_search_source, args=(writer, source, keyword, identifier),
                                  kwargs={'metadata': metadata} if metadata else {}, daemon=True)
        try:
            worker.start()
            writer.close()
            deadline = time.monotonic() + PER_SOURCE_TIMEOUT
            while not (cancelled and cancelled.is_set()):
                if time.monotonic() >= deadline:
                    raise TimeoutError
                if not reader.poll(0.2):
                    continue
                try:
                    event, value = reader.recv()
                except EOFError:
                    raise RuntimeError('音乐源进程意外退出') from None
                if event == 'done':
                    return
                if event == 'error':
                    raise RuntimeError(value)
                yield value
        finally:
            reader.close()
            writer.close()
            if worker.pid:
                if worker.is_alive():
                    worker.terminate()
                worker.join(timeout=1)
                if worker.is_alive():
                    worker.kill()
                    worker.join()
            worker.close()
