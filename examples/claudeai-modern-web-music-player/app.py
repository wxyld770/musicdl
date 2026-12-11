'''
Function:
    A modern web-based music search / download / player powered by musicdl.

    The hard, slow part of musicdl is search: for every track it resolves the real
    audio URL (network round-trips), which is why a naive blocking call feels frozen.
    Fast public catalogs and musicdl resolvers run in separate bounded pools.
    Each source streams results to all browsers searching the same keyword.

Author:
    Built on top of CharlesPikachu/musicdl.
'''
import os
import re
import time
import uuid
import json
import queue
import threading
from contextlib import ExitStack, closing
import requests
from flask import Flask, request, Response, jsonify, send_from_directory, stream_with_context, has_request_context

from player_sources import (EMBED_SOURCES, FAST_SEARCH_SOURCES, MAX_SEARCH_SOURCES, NOTICE_PREFIX_BYTES,
                            SEARCH_SOURCE_ORDER, SUPPORTED_SOURCES, WEB_FORMATS, PrefetchBusy,
                            fast_source_results, is_kuwo_notice, source_results)
from player_embeds import apple_song_from_metadata, search_embedded
from douyin_search import has_search_index, is_douyin_reference
from playback_registry import TrackRegistry
from search_jobs import SearchPool
from accounts import init_accounts
from discovery import FETCHERS, create_discovery
from library_store import init_library


# ---------------------------------------------------------------------------
# configuration
# ---------------------------------------------------------------------------
HERE = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(HERE, 'static')
DOWNLOAD_DIR = os.path.join(HERE, 'downloads')
os.makedirs(DOWNLOAD_DIR, exist_ok=True)

SOURCE_ORDER = list(SUPPORTED_SOURCES)
RESULT_EXT_TO_MIME = {
    'mp3': 'audio/mpeg', 'flac': 'audio/flac', 'wav': 'audio/wav',
    'm4a': 'audio/mp4', 'mp4': 'audio/mp4', 'aac': 'audio/aac', 'ape': 'audio/x-ape',
    'ogg': 'audio/ogg', 'opus': 'audio/ogg', 'webm': 'audio/webm',
}
# Gunicorn serves eight threads. Keep threads available for play, cover and library requests.
SEARCH_CONNECTIONS = threading.BoundedSemaphore(3)


# ---------------------------------------------------------------------------
# in-memory registry: token -> resolved track (so play/download need no re-search)
# ---------------------------------------------------------------------------
REGISTRY = TrackRegistry()


def _track_payload(song_info, token, source=None):
    '''Serialize a SongInfo into the minimal JSON the frontend needs.'''
    def s(v):
        return '' if v is None else str(v)
    ext = s(song_info.ext).lower().lstrip('.')
    source = source or s(song_info.source)
    payload = {
        'token': token,
        'source_id': source,
        'identifier': s(song_info.identifier),
        'source': SUPPORTED_SOURCES.get(source, {}).get('short', source),
        'source_label': SUPPORTED_SOURCES.get(source, {}).get('label', source),
        'song_name': s(song_info.song_name) or '未知曲目',
        'singers': s(song_info.singers) or '未知艺人',
        'album': s(song_info.album),
        'ext': ext,
        'file_size': s(song_info.file_size),
        'duration': s(song_info.duration),
        'cover_url': s(song_info.cover_url),
        'has_lyric': bool(getattr(song_info, 'lyric', None)),
        'lossless': ext in {'flac', 'wav', 'ape', 'alac'},
    }
    raw = song_info.raw_data or {}
    if source in EMBED_SOURCES and ext == 'embed' and raw.get('embed_url'):
        payload['embed_url'] = raw['embed_url']
    if raw.get('catalog_url'):
        payload['catalog_url'] = raw['catalog_url']
    if raw.get('preview'):
        payload['preview'] = True
        payload['preview_url'] = s(song_info.download_url)
    return payload


# ---------------------------------------------------------------------------
# streaming search: drive musicdl per result, emit each track as it resolves
# ---------------------------------------------------------------------------
def _search_events(source, keyword, cancelled):
    loader = fast_source_results if source in FAST_SEARCH_SOURCES else source_results
    seen = set()
    with closing(loader(source, keyword, cancelled=cancelled)) as songs:
        for song in songs:
            if cancelled.is_set():
                return
            identifier = str(song.identifier or '')
            key = identifier or (song.song_name, song.singers, song.album)
            if song.ext == 'catalog':
                if source == 'NeteaseMusicClient' and re.fullmatch(r'[0-9]{1,24}', identifier):
                    if ('catalog', key) not in seen and ('result', key) not in seen:
                        seen.add(('catalog', key))
                        yield 'catalog', {'identifier': identifier, 'source_id': source,
                                          'song_name': song.song_name, 'singers': song.singers}
            elif ('result', key) not in seen:
                seen.add(('result', key))
                token, song = REGISTRY.publish(song, source)
                yield 'result', _track_payload(song, token, source)


def _token_valid(token):
    return REGISTRY.get(token) is not None


FAST_SEARCH_POOL = SearchPool(FAST_SEARCH_SOURCES, 3, _search_events, _token_valid)
SEARCH_POOL = SearchPool(SEARCH_SOURCE_ORDER, MAX_SEARCH_SOURCES, _search_events, _token_valid)


def search_stream(keyword, sources):
    '''Stream all selected catalogs, sharing in-flight source searches across browsers.'''
    out = queue.Queue()
    valid = [s for s in dict.fromkeys((*FAST_SEARCH_SOURCES, *SEARCH_SOURCE_ORDER)) if s in sources]

    remaining = len(valid)
    total = 0
    try:
        for source in valid:
            out.put(('source_start', {'source': source, 'label': SUPPORTED_SOURCES[source]['label']}))
            pool = FAST_SEARCH_POOL if source in FAST_SEARCH_SOURCES else SEARCH_POOL
            pool.subscribe(source, keyword, out)
        while remaining:
            try:
                event, data = out.get(timeout=1)
            except queue.Empty:
                yield ': waiting\n\n'
                continue
            if event == 'result':
                total += 1
            elif event in ('source_done', 'source_error'):
                remaining -= 1
            yield f'event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n'
    finally:
        FAST_SEARCH_POOL.unsubscribe(out)
        SEARCH_POOL.unsubscribe(out)
    yield f'event: done\ndata: {{"count": {total}}}\n\n'


def resolve_saved_track(item, *, prefetch=False, trusted_metadata=True):
    '''Refresh expiring playback URLs without substituting another recording.'''
    keyword = f"{item['song_name']} {item['singers']}".strip()
    try:
        if item['source_id'] == 'AppleMusicClient' and item['identifier']:
            try:
                with closing(search_embedded('AppleMusicClient', keyword, item['identifier'], 1)) as songs:
                    preview = next((song for song in songs if str(song.identifier) == item['identifier']), None)
            except (requests.RequestException, ValueError, KeyError):
                preview = None
            if preview is None:
                # Without a live preview the catalog page can still open the full song.
                return apple_song_from_metadata(item)
            if trusted_metadata:
                for field in ('song_name', 'singers', 'album', 'duration', 'cover_url'):
                    if item.get(field):
                        setattr(preview, field, item[field])
            return preview
        priority = {'prefetch': True} if prefetch else {'foreground': True}
        if trusted_metadata and item['identifier']:
            priority['metadata'] = item
        local_embed = item['source_id'] in {'StreetVoiceMusicClient', 'YouTubeMusicClient'}
        if item['identifier'] and local_embed and trusted_metadata:
            results = search_embedded(item['source_id'], keyword, item['identifier'], 1)
        else:
            # Unknown tokens carry untrusted labels. Verify those against platform search.
            identifier = None if local_embed and not trusted_metadata else item['identifier']
            results = source_results(item['source_id'], keyword, identifier=identifier, **priority)
        with closing(results) as songs:
            for song in songs:
                if item['identifier']:
                    if str(song.identifier) == item['identifier']:
                        if item['source_id'] in EMBED_SOURCES and trusted_metadata:
                            for field in ('song_name', 'singers', 'album', 'duration', 'cover_url'):
                                if item.get(field):
                                    setattr(song, field, item[field])
                        return song
                elif all((getattr(song, field) or '') == item[field]
                         for field in ('song_name', 'singers', 'album')):
                    return song
    except (TimeoutError, RuntimeError):
        pass
    return None

def resolve_playlist_track(source, track):
    return resolve_playback({**track, 'source_id': source, 'identifier': str(track['id'])})


def resolve_playback(item, *, trusted_metadata=True):
    source = item['source_id']
    prefetch = has_request_context() and request.headers.get('X-Playback-Intent') == 'prefetch'
    body = request.get_json(silent=True) if has_request_context() else None
    failed = body.get('failed_token') if isinstance(body, dict) else None

    def load():
        song = resolve_saved_track(item, prefetch=prefetch, trusted_metadata=trusted_metadata)
        if song is not None:
            ext = str(song.ext).lower().lstrip('.')
            if ext in WEB_FORMATS or (source == 'AppleMusicClient' and ext == 'embed'):
                return song
            if ext == 'embed' and source in EMBED_SOURCES:
                return song
        return None

    result = REGISTRY.resolve(source, item['identifier'], load, failed_token=failed, prefetch=prefetch)
    return _track_payload(result[1], result[0], source) if result else None


# ---------------------------------------------------------------------------
# downloads: chunked, with live progress, using the musicdl-resolved URL
# ---------------------------------------------------------------------------
DOWNLOADS = {}
DL_LOCK = threading.Lock()


def _safe_name(name):
    name = re.sub(r'[\\/:*?"<>|]', '_', name or 'track').strip()
    return name[:120] or 'track'


def run_download(download_id, token):
    entry = REGISTRY.get(token)
    if not entry:
        _set_dl(download_id, status='error', message='曲目已过期，请重新搜索')
        return
    song = entry['song_info']
    url = getattr(song, 'download_url', None)
    if not isinstance(url, str) or not url.startswith('http'):
        _set_dl(download_id, status='error', message='该曲目没有可用的下载地址')
        return

    source = entry['source']
    sub = os.path.join(DOWNLOAD_DIR, SUPPORTED_SOURCES.get(source, {}).get('short', source))
    os.makedirs(sub, exist_ok=True)
    ext = (str(song.ext) or 'mp3').lstrip('.')
    fname = f"{_safe_name(str(song.song_name))} - {_safe_name(str(song.singers))}.{ext}"
    path = os.path.join(sub, fname)

    try:
        with requests.get(url, headers=entry['headers'], cookies=entry['cookies'],
                          stream=True, timeout=(10, 30), verify=False) as resp:
            resp.raise_for_status()
            total = int(float(resp.headers.get('Content-Length', 0) or 0))
            if total <= 0:
                total = int(getattr(song, 'file_size_bytes', 0) or 0)
            _set_dl(download_id, status='downloading', total=total, downloaded=0,
                    name=fname, path=path)
            done = 0
            last = time.time()
            last_bytes = 0
            tmp = path + '.part'
            with open(tmp, 'wb') as fp:
                for chunk in resp.iter_content(chunk_size=256 * 1024):
                    if not chunk:
                        continue
                    fp.write(chunk)
                    done += len(chunk)
                    now = time.time()
                    if now - last >= 0.25:
                        speed = (done - last_bytes) / (now - last)
                        _set_dl(download_id, downloaded=done, total=total, speed=speed)
                        last, last_bytes = now, done
            os.replace(tmp, path)
            _set_dl(download_id, status='done', downloaded=done,
                    total=total or done, speed=0, name=fname, path=path)
    except Exception as err:
        _set_dl(download_id, status='error', message=str(err))


def _set_dl(download_id, **fields):
    with DL_LOCK:
        rec = DOWNLOADS.setdefault(download_id, {})
        rec.update(fields)
        rec['updated'] = time.time()


def _get_dl(download_id):
    with DL_LOCK:
        return dict(DOWNLOADS.get(download_id, {}))


# ---------------------------------------------------------------------------
# Flask app + routes
# ---------------------------------------------------------------------------
app = Flask(__name__, static_folder=None)
app.register_blueprint(create_discovery(resolve_playlist_track))
init_accounts(app)
init_library(app, REGISTRY, _track_payload, SUPPORTED_SOURCES, resolve_playback)
requests.packages.urllib3.disable_warnings()


@app.errorhandler(PrefetchBusy)
def prefetch_busy(error):
    return jsonify(error='预加载繁忙'), 429


@app.post('/api/playback/resolve')
def api_recover_search_track():
    if request.content_length is not None and request.content_length > 8192:
        return jsonify(error='曲目信息过长'), 413
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(error='曲目信息无效'), 400
    token = data.get('failed_token')
    if not isinstance(token, str) or not re.fullmatch(r'[0-9a-f]{16}', token):
        return jsonify(error='播放标识无效'), 400
    entry = REGISTRY.get(token)
    if entry:
        song, source = entry['song_info'], entry['source']
        item = _track_payload(song, token, source)
    else:
        source, identifier = data.get('source_id'), data.get('identifier')
        if (not isinstance(source, str) or source not in SUPPORTED_SOURCES
                or not isinstance(identifier, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', identifier)):
            return jsonify(error='曲目标识无效，请重新搜索'), 400
        item = {'source_id': source, 'identifier': identifier}
        for field in ('song_name', 'singers', 'album'):
            value = data.get(field, '')
            if not isinstance(value, str) or len(value) > 256 or (value and not value.isprintable()):
                return jsonify(error='曲目信息无效'), 400
            item[field] = value
        if not item['song_name'].strip():
            return jsonify(error='缺少曲名'), 400
    track = resolve_playback(item, trusted_metadata=bool(entry))
    if track is None:
        return jsonify(error='该音源暂时没有可用的播放地址'), 502
    return jsonify(track=track)


@app.route('/')
def index():
    return send_from_directory(STATIC_DIR, 'index.html')


@app.route('/static/<path:fname>')
def static_files(fname):
    return send_from_directory(STATIC_DIR, fname)


@app.route('/api/sources')
def api_sources():
    return jsonify([
        {'id': sid, 'label': '抖音（已收录作品）' if sid == 'DouyinMusicClient' and not has_search_index()
         else SUPPORTED_SOURCES[sid]['label'],
         'short': SUPPORTED_SOURCES[sid]['short'], 'default': SUPPORTED_SOURCES[sid]['default'],
         'discovery': sid in FETCHERS}
        for sid in SOURCE_ORDER
    ])


@app.route('/api/search')
def api_search():
    keyword = (request.args.get('q') or '').strip()
    raw_sources = (request.args.get('sources') or '').strip()
    sources = [s for s in raw_sources.split(',') if s in SUPPORTED_SOURCES]
    if raw_sources and not sources:
        return jsonify(error='请选择有效的音乐源'), 400
    if not raw_sources:
        sources = [s for s in SOURCE_ORDER if SUPPORTED_SOURCES[s]['default']]
    if not keyword:
        return jsonify({'error': '请输入搜索关键词'}), 400
    if len(keyword) > 2048:
        return jsonify(error='搜索内容过长'), 400
    if is_douyin_reference(keyword):
        sources = [s for s in sources if s == 'DouyinMusicClient']
    if not SEARCH_CONNECTIONS.acquire(blocking=False):
        return jsonify(error='搜索繁忙，请稍后重试'), 429

    permit = ExitStack()
    permit.callback(SEARCH_CONNECTIONS.release)

    def generate():
        # Some WSGI disconnect paths finalize only the iterator.
        with permit:
            yield 'retry: 10000\n\n'
            yield from search_stream(keyword, sources)

    response = Response(generate(), mimetype='text/event-stream',
                        headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})
    response.call_on_close(permit.close)  # Also covers a response closed before iteration.
    return response


@app.route('/api/stream/<token>')
def api_stream(token):
    '''Proxy the upstream audio with Range support so <audio> can seek.'''
    entry = REGISTRY.get(token)
    if not entry:
        return 'expired', 404
    if str(entry['song_info'].ext).lower().lstrip('.') == 'embed':
        return jsonify(error='请使用平台内嵌播放器'), 409
    song = entry['song_info']
    url = getattr(song, 'download_url', None)
    if not isinstance(url, str) or not url.startswith('http'):
        REGISTRY.invalidate(token)
        return 'no audio url', 404

    upstream_headers = dict(entry['headers'])
    range_header = request.headers.get('Range')
    if range_header:
        upstream_headers['Range'] = range_header

    try:
        up = requests.get(url, headers=upstream_headers, cookies=entry['cookies'],
                          stream=True, timeout=(10, 30), verify=False)
    except Exception as err:
        return f'upstream error: {err}', 502

    if up.status_code in (401, 403, 404, 410) or up.headers.get('Content-Type', '').lower().startswith('text/html'):
        up.close()
        REGISTRY.invalidate(token)
        return jsonify(error='播放地址已失效'), 410

    ext = (str(song.ext) or 'mp3').lstrip('.').lower()
    resp_headers = {
        'Content-Type': RESULT_EXT_TO_MIME.get(ext, 'application/octet-stream'),
        'Accept-Ranges': 'bytes',
        'Cache-Control': 'no-cache',
    }
    for h in ('Content-Length', 'Content-Range'):
        if h in up.headers:
            resp_headers[h] = up.headers[h]

    chunks = up.iter_content(chunk_size=8 * 1024)
    prefix = b''
    starts_at_zero = up.status_code == 200 or up.headers.get('Content-Range', '').lower().startswith('bytes 0-')
    if entry['source'] == 'KuwoMusicClient' and starts_at_zero and request.method != 'HEAD':
        # The CDN can replace a previously validated track. Inspect the bytes we are already relaying.
        try:
            for chunk in chunks:
                prefix += chunk
                if len(prefix) >= NOTICE_PREFIX_BYTES:
                    break
        except requests.RequestException:
            up.close()
            REGISTRY.invalidate(token)
            return jsonify(error='音频读取失败'), 502
        if is_kuwo_notice(prefix):
            up.close()
            REGISTRY.invalidate(token)
            return jsonify(error='该音源暂未提供这首歌的音频'), 410

    def generate():
        try:
            if prefix:
                yield prefix
            yield from chunks
        finally:
            up.close()

    return Response(stream_with_context(generate()), status=up.status_code,
                    headers=resp_headers)


@app.route('/api/cover/<token>')
def api_cover(token):
    '''Proxy cover art (some hosts block hotlinking / need referer).'''
    entry = REGISTRY.get(token)
    if not entry:
        return '', 404
    url = getattr(entry['song_info'], 'cover_url', None)
    if not isinstance(url, str) or not url.startswith('http'):
        return '', 404
    try:
        up = requests.get(url, headers={'User-Agent': entry['headers'].get('User-Agent', 'Mozilla/5.0')},
                          timeout=(10, 20), verify=False)
        return Response(up.content, status=up.status_code,
                        headers={'Content-Type': up.headers.get('Content-Type', 'image/jpeg'),
                                 'Cache-Control': 'public, max-age=86400'})
    except Exception:
        return '', 502


@app.route('/api/lyric/<token>')
def api_lyric(token):
    entry = REGISTRY.get(token)
    if not entry:
        return jsonify({'lyric': ''})
    return jsonify({'lyric': getattr(entry['song_info'], 'lyric', '') or ''})


@app.route('/api/download', methods=['POST'])
def api_download():
    data = request.get_json(force=True, silent=True) or {}
    token = data.get('token')
    entry = REGISTRY.get(token)
    if not entry:
        return jsonify({'error': '曲目已过期，请重新搜索'}), 404
    if entry['source'] in EMBED_SOURCES and str(entry['song_info'].ext).lower().lstrip('.') == 'embed':
        return jsonify(error='请使用平台内嵌播放器'), 409
    download_id = uuid.uuid4().hex[:16]
    _set_dl(download_id, status='starting', downloaded=0, total=0,
            name=str(entry['song_info'].song_name))
    threading.Thread(target=run_download, args=(download_id, token), daemon=True).start()
    return jsonify({'download_id': download_id})


@app.route('/api/download/<download_id>/progress')
def api_download_progress(download_id):
    @stream_with_context
    def generate():
        yield 'retry: 10000\n\n'
        while True:
            rec = _get_dl(download_id)
            if not rec:
                yield 'event: error\ndata: {"message":"unknown download"}\n\n'
                return
            yield f'event: progress\ndata: {json.dumps(rec, ensure_ascii=False)}\n\n'
            if rec.get('status') in ('done', 'error'):
                return
            time.sleep(0.3)

    return Response(generate(), mimetype='text/event-stream',
                    headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})


@app.route('/api/file/<download_id>')
def api_file(download_id):
    rec = _get_dl(download_id)
    if not rec or rec.get('status') != 'done' or not rec.get('path'):
        return 'not ready', 404
    path = rec['path']
    return send_from_directory(os.path.dirname(path), os.path.basename(path), as_attachment=True)


if __name__ == '__main__':
    port = int(os.environ.get('PORT', 5000))
    print(f'\n  🎵  Music player running at  http://127.0.0.1:{port}\n')
    app.run(host='127.0.0.1', port=port, threaded=True, debug=False)
