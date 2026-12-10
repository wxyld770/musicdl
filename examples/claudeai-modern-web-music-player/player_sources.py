"""Keyword-search providers whose public audio can be served by the web player."""

import logging
import multiprocessing
import threading
import time
from contextlib import ExitStack
from urllib.parse import urlsplit

from musicdl.modules.utils.data import SongInfo


# Order doubles as scheduling priority when the user selects every platform.
SOURCE_NAMES = {
    'NeteaseMusicClient': ('网易云音乐', 'Netease'),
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
SUPPORTED_SOURCES = {key: {'label': label, 'short': short, 'default': True}
                     for key, (label, short) in SOURCE_NAMES.items()}
EMBED_SOURCES = {'AppleMusicClient', 'YouTubeMusicClient', 'StreetVoiceMusicClient'}
WEB_FORMATS = {'mp3', 'mp4', 'm4a', 'aac', 'flac', 'wav', 'ogg', 'opus', 'webm'}
SEARCH_SIZE_PER_SOURCE = 8
MAX_CONCURRENT_SOURCES = 3
MAX_SEARCH_SOURCES = MAX_CONCURRENT_SOURCES - 1
PER_SOURCE_TIMEOUT = 35
_slots = threading.BoundedSemaphore(MAX_CONCURRENT_SOURCES)
_search_slots = threading.BoundedSemaphore(MAX_SEARCH_SOURCES)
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


def _search_source(connection, source, keyword, identifier):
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
                    if (not isinstance(track.download_url, str) or urlsplit(track.download_url).scheme not in {'http', 'https'}
                            or str(track.ext).lower().lstrip('.') not in WEB_FORMATS
                            or track.protocol == 'HLS' or str(track.file_size).upper() == 'HLS'
                            or urlsplit(track.download_url).path.lower().endswith('.m3u8')):
                        continue
                    headers = dict(client.default_download_headers or {})
                    cookies = dict(client.default_download_cookies or {})
                    headers.update(track.default_download_headers or {})
                    cookies.update(track.default_download_cookies or {})
                    track.default_download_headers, track.default_download_cookies = headers, cookies
                    track.raw_data, track.downloaded_contents = {}, None
                    connection.send(('track', track))
                    super().append(track)

        results = Results()
        if source == 'MiguMusicClient' and identifier:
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


def source_results(source, keyword, *, identifier=None, foreground=False, cancelled=None):
    """Keep the worker slot until a slow, blocked or cancelled client has exited."""
    queued_until = time.monotonic() + PER_SOURCE_TIMEOUT
    with ExitStack() as acquired:
        for slot in ((_slots,) if foreground else (_search_slots, _slots)):
            while not slot.acquire(timeout=0.2):
                if cancelled and cancelled.is_set():
                    return
                if time.monotonic() >= queued_until:
                    raise TimeoutError
            acquired.callback(slot.release)
        if cancelled and cancelled.is_set():
            return
        reader, writer = _context.Pipe(duplex=False)
        worker = _context.Process(target=_search_source, args=(writer, source, keyword, identifier), daemon=True)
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
