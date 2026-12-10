"""Per-account favorites and playlists for the web player."""

import json

from flask import Blueprint, abort, g, jsonify, request
from werkzeug.exceptions import HTTPException

from accounts import get_db, require_user


SCHEMA = """
CREATE TABLE IF NOT EXISTS library_tracks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    source_id TEXT NOT NULL,
    track_key TEXT NOT NULL,
    metadata TEXT NOT NULL,
    favorite_at TEXT,
    UNIQUE(user_id, source_id, track_key)
);
CREATE TABLE IF NOT EXISTS playlists (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name TEXT NOT NULL COLLATE NOCASE,
    UNIQUE(user_id, name)
);
CREATE TABLE IF NOT EXISTS playlist_tracks (
    id INTEGER PRIMARY KEY,
    playlist_id INTEGER NOT NULL REFERENCES playlists(id) ON DELETE CASCADE,
    track_id INTEGER NOT NULL REFERENCES library_tracks(id) ON DELETE CASCADE,
    UNIQUE(playlist_id, track_id)
);
CREATE INDEX IF NOT EXISTS playlist_tracks_by_track ON playlist_tracks(track_id);
"""

PLAYLIST_SELECT = """
    SELECT p.id, p.name, (SELECT COUNT(*) FROM playlist_tracks WHERE playlist_id=p.id) AS count
    FROM playlists p WHERE p.user_id=?
"""


def _playlist(playlist_id):
    row = get_db().execute(PLAYLIST_SELECT + ' AND p.id=?', (g.user_id, str(playlist_id))).fetchone()
    if row is None:
        abort(404, '歌单不存在')
    return dict(row)


def _saved_track(row):
    return {**json.loads(row['metadata']), 'id': row['id'], 'source_id': row['source_id']}


def _track(track_id):
    row = get_db().execute(
        'SELECT * FROM library_tracks WHERE user_id=? AND id=?', (g.user_id, str(track_id))
    ).fetchone()
    if row is None:
        abort(404, '曲目不存在')
    return _saved_track(row)


def _remove_unused_tracks(db):
    db.execute("""
        DELETE FROM library_tracks WHERE user_id=? AND favorite_at IS NULL
          AND NOT EXISTS (SELECT 1 FROM playlist_tracks WHERE track_id=library_tracks.id)
    """, (g.user_id,))


def _body():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        abort(400, '请提交 JSON 对象')
    return body


def init_library(app, registry, track_payload, source_labels, resolve_track):
    with app.app_context():
        get_db().executescript(SCHEMA)
    library = Blueprint('library', __name__)

    @library.errorhandler(HTTPException)
    def library_error(error):
        return jsonify(error=error.description), error.code

    def track_from_request(db):
        body = _body()
        if 'track_id' in body:
            if type(body['track_id']) is not int or body['track_id'] <= 0:
                abort(400, '曲目编号无效')
            return _track(body['track_id'])
        token = body.get('token')
        if not isinstance(token, str) or not token:
            abort(400, '请选择曲目')
        entry = registry.get(token)
        if not entry or entry['source'] not in source_labels:
            abort(404, '曲目已过期，请重新搜索')

        song = entry['song_info']
        source_id = entry['source']
        payload = track_payload(song, token)
        keys = ('song_name', 'singers', 'album', 'ext', 'duration', 'file_size', 'lossless')
        metadata = {key: payload[key] for key in keys}
        identifier = str(song.identifier) if song.identifier is not None else ''
        metadata.update(identifier=identifier, source=source_labels[source_id]['short'],
                        source_label=source_labels[source_id]['label'])
        if identifier:
            track_key = 'id:' + identifier
        else:
            fields = [metadata[key].strip().casefold() for key in ('song_name', 'singers', 'album')]
            track_key = 'meta:' + json.dumps(fields, ensure_ascii=False)
        db.execute("""
            INSERT INTO library_tracks (user_id, source_id, track_key, metadata) VALUES (?, ?, ?, ?)
            ON CONFLICT(user_id, source_id, track_key) DO UPDATE SET metadata=excluded.metadata
        """, (g.user_id, source_id, track_key, json.dumps(metadata, ensure_ascii=False)))
        row = db.execute('SELECT * FROM library_tracks WHERE user_id=? AND source_id=? AND track_key=?',
                         (g.user_id, source_id, track_key)).fetchone()
        return _saved_track(row)

    @library.get('/api/favorites')
    @require_user
    def favorites():
        rows = get_db().execute("""
            SELECT * FROM library_tracks WHERE user_id=? AND favorite_at IS NOT NULL
            ORDER BY favorite_at DESC, id DESC
        """, (g.user_id,))
        return jsonify(items=[_saved_track(row) for row in rows])

    @library.post('/api/favorites')
    @require_user
    def add_favorite():
        with get_db() as db:
            db.execute('BEGIN IMMEDIATE')
            track = track_from_request(db)
            db.execute("""
                UPDATE library_tracks SET favorite_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')
                WHERE id=? AND user_id=? AND favorite_at IS NULL
            """, (track['id'], g.user_id))
        return jsonify(item=track)

    @library.delete('/api/favorites/<int:track_id>')
    @require_user
    def remove_favorite(track_id):
        with get_db() as db:
            changed = db.execute("""
                UPDATE library_tracks SET favorite_at=NULL
                WHERE user_id=? AND id=? AND favorite_at IS NOT NULL
            """, (g.user_id, str(track_id)))
            if not changed.rowcount:
                abort(404, '收藏不存在')
            _remove_unused_tracks(db)
        return jsonify(ok=True)

    @library.get('/api/playlists')
    @require_user
    def playlists():
        rows = get_db().execute(PLAYLIST_SELECT + ' ORDER BY p.id DESC', (g.user_id,))
        return jsonify(items=[dict(row) for row in rows])

    @library.post('/api/playlists')
    @require_user
    def create_playlist():
        name = _body().get('name')
        name = name.strip() if isinstance(name, str) else ''
        if not 1 <= len(name) <= 80 or not name.isprintable():
            abort(400, '歌单名称需要 1 到 80 个可打印字符')
        with get_db() as db:
            cursor = db.execute("""
                INSERT INTO playlists(user_id, name) VALUES (?, ?)
                ON CONFLICT(user_id, name) DO NOTHING
            """, (g.user_id, name))
            if not cursor.rowcount:
                abort(409, '已有同名歌单')
            item = dict(id=cursor.lastrowid, name=name, count=0)
        return jsonify(item=item), 201

    @library.get('/api/playlists/<int:playlist_id>')
    @require_user
    def read_playlist(playlist_id):
        item = _playlist(playlist_id)
        rows = get_db().execute("""
            SELECT t.* FROM playlist_tracks pt JOIN library_tracks t ON t.id=pt.track_id
            WHERE pt.playlist_id=? AND t.user_id=? ORDER BY pt.id
        """, (item['id'], g.user_id))
        tracks = [_saved_track(row) for row in rows]
        item['count'] = len(tracks)
        return jsonify(item=item, tracks=tracks)

    @library.delete('/api/playlists/<int:playlist_id>')
    @require_user
    def delete_playlist(playlist_id):
        with get_db() as db:
            deleted = db.execute('DELETE FROM playlists WHERE id=? AND user_id=?', (str(playlist_id), g.user_id))
            if not deleted.rowcount:
                abort(404, '歌单不存在')
            _remove_unused_tracks(db)
        return jsonify(ok=True)

    @library.post('/api/playlists/<int:playlist_id>/tracks')
    @require_user
    def add_playlist_track(playlist_id):
        with get_db() as db:
            db.execute('BEGIN IMMEDIATE')
            playlist = _playlist(playlist_id)
            track = track_from_request(db)
            db.execute("""
                INSERT INTO playlist_tracks(playlist_id, track_id) VALUES (?, ?)
                ON CONFLICT(playlist_id, track_id) DO NOTHING
            """, (playlist['id'], track['id']))
        return jsonify(item=track)

    @library.delete('/api/playlists/<int:playlist_id>/tracks/<int:track_id>')
    @require_user
    def remove_playlist_track(playlist_id, track_id):
        with get_db() as db:
            deleted = db.execute("""
                DELETE FROM playlist_tracks WHERE track_id=? AND playlist_id IN
                  (SELECT id FROM playlists WHERE id=? AND user_id=?)
            """, (str(track_id), str(playlist_id), g.user_id))
            if not deleted.rowcount:
                abort(404, '歌单中没有这首歌')
            _remove_unused_tracks(db)
        return jsonify(ok=True)

    @library.post('/api/library/tracks/<int:track_id>/resolve')
    @require_user
    def resolve_saved_track(track_id):
        track = _track(track_id)
        song = resolve_track(track)
        if song is None:
            label = track.get('source_label') or '此音源'
            abort(502, f'未获取到{label}的可用播放地址，可切换音源搜索这首歌')
        token = registry.add(song, track['source_id'])
        return jsonify(track=track_payload(song, token))

    app.register_blueprint(library)
