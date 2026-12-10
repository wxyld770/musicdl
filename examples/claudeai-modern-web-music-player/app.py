'''
Function:
    A modern web-based music search / download / player powered by musicdl.

    The hard, slow part of musicdl is search: for every track it resolves the real
    audio URL (network round-trips), which is why a naive blocking call feels frozen.
    This server never blocks on that. It drives musicdl's per-result `_search` itself,
    watches the shared result list grow, and streams every track to the browser the
    instant it is resolved (Server-Sent Events). A per-source watchdog abandons any
    source that hangs, so one stuck platform can never freeze the whole UI.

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
from concurrent.futures import ThreadPoolExecutor
from collections import OrderedDict
from contextlib import closing
import requests
from flask import Flask, request, Response, jsonify, send_from_directory, stream_with_context

from player_sources import EMBED_SOURCES, MAX_SEARCH_SOURCES, SUPPORTED_SOURCES, WEB_FORMATS, source_results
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
class TrackRegistry:
    def __init__(self, limit=2048):
        self._lock = threading.Lock()
        self._tracks = OrderedDict()
        self._limit = limit

    def add(self, song_info, source):
        token = uuid.uuid4().hex[:16]
        headers = dict(song_info.default_download_headers or {})
        cookies = dict(song_info.default_download_cookies or {})
        with self._lock:
            self._tracks[token] = {
                'song_info': song_info,
                'source': source,
                'headers': headers,
                'cookies': cookies,
            }
            if len(self._tracks) > self._limit:
                self._tracks.popitem(last=False)
        return token

    def get(self, token):
        with self._lock:
            entry = self._tracks.get(token)
            if entry is not None:
                self._tracks.move_to_end(token)
            return entry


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
    if source in EMBED_SOURCES and ext == 'embed':
        payload['embed_url'] = song_info.raw_data['embed_url']
    return payload


# ---------------------------------------------------------------------------
# streaming search: drive musicdl per result, emit each track as it resolves
# ---------------------------------------------------------------------------
def search_stream(keyword, sources):
    '''Generator yielding SSE messages. Every source runs concurrently; each
    resolved track is pushed the moment musicdl appends it to its result list.'''
    out = queue.Queue()
    cancelled = threading.Event()
    active_lock = threading.Lock()
    active = {'n': 0}

    def emit(event, data):
        out.put(f'event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n')

    def run_source(source):
        seen = set()
        try:
            count = 0
            timed_out = False
            try:
                for song in source_results(source, keyword, cancelled=cancelled):
                    ident = (source, song.identifier or (song.song_name, song.singers, song.album))
                    if ident in seen:
                        continue
                    seen.add(ident)
                    token = REGISTRY.add(song, source)
                    emit('result', _track_payload(song, token, source))
                    count += 1
            except TimeoutError:
                timed_out = True
            emit('source_done', {'source': source, 'count': count, 'timed_out': timed_out})
        except Exception as err:
            emit('source_error', {'source': source, 'message': str(err)})
        finally:
            with active_lock:
                active['n'] -= 1
                if active['n'] == 0:
                    out.put(None)  # sentinel: all sources finished

    valid = [s for s in SOURCE_ORDER if s in sources]
    if not valid:
        yield 'event: done\ndata: {"count": 0}\n\n'
        return

    active['n'] = len(valid)
    executor = ThreadPoolExecutor(max_workers=min(len(valid), MAX_SEARCH_SOURCES))
    total = 0
    try:
        for source in valid:
            emit('source_start', {'source': source, 'label': SUPPORTED_SOURCES[source]['label']})
            executor.submit(run_source, source)
        while True:
            try:
                msg = out.get(timeout=2)
            except queue.Empty:
                yield ': waiting\n\n'
                continue
            if msg is None:
                break
            if msg.startswith('event: result'):
                total += 1
            yield msg
    finally:
        cancelled.set()
        executor.shutdown(wait=False, cancel_futures=True)
    yield f'event: done\ndata: {{"count": {total}}}\n\n'


def resolve_saved_track(item):
    '''Refresh expiring playback URLs without substituting another recording.'''
    keyword = f"{item['song_name']} {item['singers']}".strip()
    try:
        with closing(source_results(item['source_id'], keyword, identifier=item['identifier'], foreground=True)) as songs:
            for song in songs:
                if item['identifier']:
                    if str(song.identifier) == item['identifier']:
                        if item['source_id'] in EMBED_SOURCES:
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
    song = resolve_saved_track({**track, 'source_id': source, 'identifier': track['id']})
    if song is None:
        return None
    ext = str(song.ext).lower().lstrip('.')
    if ext not in WEB_FORMATS and not (ext == 'embed' and source in EMBED_SOURCES):
        return None
    return _track_payload(song, REGISTRY.add(song, source), source)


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
init_library(app, REGISTRY, _track_payload, SUPPORTED_SOURCES, resolve_saved_track)
requests.packages.urllib3.disable_warnings()


@app.route('/')
def index():
    return send_from_directory(STATIC_DIR, 'index.html')


@app.route('/static/<path:fname>')
def static_files(fname):
    return send_from_directory(STATIC_DIR, fname)


@app.route('/api/sources')
def api_sources():
    return jsonify([
        {'id': sid, 'label': SUPPORTED_SOURCES[sid]['label'],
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
    if not SEARCH_CONNECTIONS.acquire(blocking=False):
        return jsonify(error='搜索繁忙，请稍后重试'), 429

    @stream_with_context
    def generate():
        yield 'retry: 10000\n\n'
        for msg in search_stream(keyword, sources):
            yield msg

    response = Response(generate(), mimetype='text/event-stream',
                        headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})
    response.call_on_close(SEARCH_CONNECTIONS.release)
    return response


@app.route('/api/stream/<token>')
def api_stream(token):
    '''Proxy the upstream audio with Range support so <audio> can seek.'''
    entry = REGISTRY.get(token)
    if not entry:
        return 'expired', 404
    if entry['source'] in EMBED_SOURCES:
        return jsonify(error='请使用平台内嵌播放器'), 409
    song = entry['song_info']
    url = getattr(song, 'download_url', None)
    if not isinstance(url, str) or not url.startswith('http'):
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

    ext = (str(song.ext) or 'mp3').lstrip('.').lower()
    resp_headers = {
        'Content-Type': RESULT_EXT_TO_MIME.get(ext, 'application/octet-stream'),
        'Accept-Ranges': 'bytes',
        'Cache-Control': 'no-cache',
    }
    for h in ('Content-Length', 'Content-Range'):
        if h in up.headers:
            resp_headers[h] = up.headers[h]

    def generate():
        try:
            for chunk in up.iter_content(chunk_size=64 * 1024):
                if chunk:
                    yield chunk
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
    if entry['source'] in EMBED_SOURCES:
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
