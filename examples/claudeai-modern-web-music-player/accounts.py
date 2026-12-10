"""SQLite accounts and browser sessions for the web player."""
import hashlib
import os
import secrets
import sqlite3
import time
import unicodedata
from functools import wraps
from pathlib import Path

from flask import Blueprint, current_app, g, jsonify, request
from werkzeug.security import check_password_hash, generate_password_hash


auth = Blueprint('auth', __name__, url_prefix='/api/auth')
COOKIE_NAME = 'musicdl_session'
SESSION_SECONDS = 30 * 24 * 60 * 60


def get_db():
    if 'player_db' not in g:
        db = sqlite3.connect(current_app.config['MUSICDL_DB'], timeout=10)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys = ON')
        g.player_db = db
    return g.player_db


def init_accounts(app):
    default_db = Path(__file__).resolve().parent / 'instance' / 'player.sqlite3'
    app.config.setdefault('MUSICDL_DB', os.environ.get('MUSICDL_DB') or str(default_db))
    app.config.setdefault('MUSICDL_COOKIE_SECURE', os.environ.get('MUSICDL_COOKIE_SECURE') == '1')
    Path(app.config['MUSICDL_DB']).parent.mkdir(mode=0o700, parents=True, exist_ok=True)

    @app.teardown_appcontext
    def close_db(_error):
        db = g.pop('player_db', None)
        if db is not None:
            db.close()

    with app.app_context():
        get_db().executescript("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY,
                username TEXT NOT NULL,
                username_key TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS user_sessions (
                token_hash BLOB PRIMARY KEY,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                expires_at INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS sessions_expiry ON user_sessions(expires_at);
        """)

    @app.before_request
    def check_browser_origin():
        if not request.path.startswith('/api/') or request.method in ('GET', 'HEAD', 'OPTIONS'):
            return
        # A TLS-terminating proxy should preserve the public Host header.
        origin = request.headers.get('Origin')
        allowed_origins = {f'https://{request.host}'}
        if not request.is_secure:
            allowed_origins.add(f'http://{request.host}')
        if request.headers.get('Sec-Fetch-Site') == 'cross-site' or (origin and origin not in allowed_origins):
            return jsonify(error='请从播放器页面操作'), 403

    @app.after_request
    def private_responses(response):
        if request.blueprint == auth.name or g.get('private_library'):
            response.cache_control.no_store = True
            response.vary.add('Cookie')
        return response

    app.register_blueprint(auth)


def _cookie_hash():
    raw = request.cookies.get(COOKIE_NAME, '')
    if len(raw) == 64 and raw.isascii():
        return hashlib.sha256(raw.encode('ascii')).digest()
    return None


def _current_user():
    cookie = _cookie_hash()
    if cookie is None:
        return None
    row = get_db().execute("""
        SELECT u.id, u.username FROM users u
        JOIN user_sessions s ON s.user_id = u.id
        WHERE s.token_hash = ? AND s.expires_at > ?
    """, (cookie, int(time.time()))).fetchone()
    return dict(row) if row else None


def require_user(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        g.private_library = True
        user = _current_user()
        if user is None:
            return jsonify(error='请先登录'), 401
        g.user_id = user['id']
        return view(*args, **kwargs)
    return wrapped


def _new_session(db, user_id, username):
    now = int(time.time())
    token = secrets.token_hex(32)
    db.execute('DELETE FROM user_sessions WHERE token_hash = ? OR expires_at <= ?', (_cookie_hash(), now))
    db.execute('INSERT INTO user_sessions (token_hash, user_id, expires_at) VALUES (?, ?, ?)',
               (hashlib.sha256(token.encode('ascii')).digest(), user_id, now + SESSION_SECONDS))
    response = jsonify(user={'id': user_id, 'username': username})
    response.set_cookie(COOKIE_NAME, token, max_age=SESSION_SECONDS, httponly=True, samesite='Lax',
                        secure=current_app.config['MUSICDL_COOKIE_SECURE'] or request.is_secure)
    return response


def _credentials():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return None
    username, password = data.get('username'), data.get('password')
    if not isinstance(username, str) or not isinstance(password, str):
        return None
    username = unicodedata.normalize('NFKC', username).strip()
    if not (1 <= len(username) <= 64 and username.isprintable() and 8 <= len(password) <= 128):
        return None
    try:
        password.encode('utf-8')
    except UnicodeEncodeError:
        return None
    return username, password


@auth.get('/me')
def me():
    return jsonify(user=_current_user())


@auth.post('/register')
def register():
    credentials = _credentials()
    if credentials is None:
        return jsonify(error='用户名需为 1 至 64 个可打印字符，密码需为 8 至 128 个字符'), 400
    username, password = credentials
    password_hash = generate_password_hash(password)
    db = get_db()
    with db:
        try:
            user_id = db.execute('INSERT INTO users (username, username_key, password_hash) VALUES (?, ?, ?)',
                                 (username, username.casefold(), password_hash)).lastrowid
        except sqlite3.IntegrityError:
            return jsonify(error='该用户名已注册'), 409
        return _new_session(db, user_id, username), 201


@auth.post('/login')
def login():
    credentials = _credentials()
    if credentials is None:
        return jsonify(error='用户名或密码错误'), 401
    username, password = credentials
    db = get_db()
    row = db.execute('SELECT * FROM users WHERE username_key = ?', (username.casefold(),)).fetchone()
    if row is None or not check_password_hash(row['password_hash'], password):
        return jsonify(error='用户名或密码错误'), 401
    with db:
        return _new_session(db, row['id'], row['username'])


@auth.post('/logout')
def logout():
    db = get_db()
    with db:
        db.execute('DELETE FROM user_sessions WHERE token_hash = ?', (_cookie_hash(),))
    response = jsonify(user=None)
    response.delete_cookie(COOKIE_NAME, httponly=True, samesite='Lax',
                           secure=current_app.config['MUSICDL_COOKIE_SECURE'] or request.is_secure)
    return response
