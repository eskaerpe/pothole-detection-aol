"""Single-admin authentication for a same-origin FastAPI deployment."""

import hashlib
import hmac
import secrets
import sqlite3
import time
from dataclasses import dataclass

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

_ITERATIONS = 600_000
_COOKIE = 'admin_session'


def hash_password(password: str) -> str:
    if not password or len(password.encode()) > 1024:
        raise ValueError('password must contain 1 to 1024 UTF-8 bytes')
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac('sha256', password.encode(), salt, _ITERATIONS)
    return f'pbkdf2_sha256${_ITERATIONS}${salt.hex()}${digest.hex()}'


def _parse_hash(encoded):
    try:
        algorithm, iterations, salt, digest = encoded.split('$')
        iterations = int(iterations)
        salt, digest = bytes.fromhex(salt), bytes.fromhex(digest)
        if algorithm != 'pbkdf2_sha256' or not 600_000 <= iterations <= 2_000_000 or len(salt) != 16 or len(digest) != 32:
            raise ValueError
        return iterations, salt, digest
    except (ValueError, TypeError, AttributeError):
        raise ValueError('invalid password hash') from None


def _verify(password, encoded):
    iterations, salt, digest = _parse_hash(encoded)
    if len(password.encode()) > 1024:
        return False
    actual = hashlib.pbkdf2_hmac('sha256', password.encode(), salt, iterations)
    return hmac.compare_digest(actual, digest)


def _digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


@dataclass(frozen=True)
class AuthConfig:
    password_hash: str
    secure_cookie: bool = True
    session_seconds: int = 3600
    login_limit: int = 5
    login_window_seconds: int = 300

    def __post_init__(self):
        _parse_hash(self.password_hash)
        if min(self.session_seconds, self.login_limit, self.login_window_seconds) <= 0:
            raise ValueError('auth limits must be positive')


class Login(BaseModel):
    password: str = Field(max_length=1024)


class AuthManager:
    def __init__(self, path, config: AuthConfig, clock=time.time):
        self.path = str(path)
        self.config = config
        self.clock = clock
        self.router = APIRouter(prefix='/auth')
        self.router.add_api_route('/login', self.login, methods=['POST'])
        self.router.add_api_route('/logout', self.logout, methods=['POST'], status_code=204)

    def connect(self):
        return sqlite3.connect(self.path, timeout=10)

    def initialize(self):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('CREATE TABLE IF NOT EXISTS auth_sessions (token_hash TEXT PRIMARY KEY, csrf_hash TEXT NOT NULL, expires REAL NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS auth_attempts (id INTEGER PRIMARY KEY, attempted REAL NOT NULL, peer TEXT NOT NULL DEFAULT \'\')')
            if 'peer' not in {row[1] for row in db.execute('PRAGMA table_info(auth_attempts)')}:
                db.execute("ALTER TABLE auth_attempts ADD COLUMN peer TEXT NOT NULL DEFAULT ''")
            db.execute('CREATE TABLE IF NOT EXISTS auth_metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL)')
            credential = _digest(self.config.password_hash)
            row = db.execute("SELECT value FROM auth_metadata WHERE key = 'credential'").fetchone()
            if not row or not hmac.compare_digest(row[0], credential):
                db.execute('DELETE FROM auth_sessions')
                db.execute("INSERT OR REPLACE INTO auth_metadata(key, value) VALUES ('credential', ?)", (credential,))

    def require_session(self, request: Request):
        token = request.cookies.get(_COOKIE, '')
        if not token or len(token) > 256 or not token.isascii():
            raise HTTPException(401, 'Authentication required')
        with self.connect() as db:
            row = db.execute('SELECT csrf_hash FROM auth_sessions WHERE token_hash = ? AND expires > ?',
                             (_digest(token), self.clock())).fetchone()
        if not row:
            raise HTTPException(401, 'Authentication required')
        return row[0]

    def has_valid_session(self, request: Request) -> bool:
        try:
            self.require_session(request)
            return True
        except HTTPException:
            return False

    def require_csrf(self, request: Request):
        csrf_hash = self.require_session(request)
        token = request.headers.get('X-CSRF-Token', '')
        if not token or len(token) > 256 or not token.isascii() or not hmac.compare_digest(_digest(token), csrf_hash):
            raise HTTPException(403, 'Invalid CSRF token')
        return csrf_hash

    def login(self, payload: Login, request: Request, response: Response):
        if request.headers.get('X-Requested-With') != 'XMLHttpRequest':
            raise HTTPException(403, 'Invalid login request')
        now = self.clock()
        peer = request.client.host if request.client else ''
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            active = db.execute("SELECT value FROM auth_metadata WHERE key = 'credential'").fetchone()
            if not active or not hmac.compare_digest(active[0], _digest(self.config.password_hash)):
                raise HTTPException(401, 'Authentication configuration changed')
            db.execute('DELETE FROM auth_attempts WHERE attempted <= ?', (now - self.config.login_window_seconds,))
            count = db.execute('SELECT count(*) FROM auth_attempts WHERE peer = ?', (peer,)).fetchone()[0]
            if count >= self.config.login_limit:
                raise HTTPException(429, 'Too many login attempts')
            db.execute('INSERT INTO auth_attempts(attempted, peer) VALUES (?, ?)', (now, peer))
        if not _verify(payload.password, self.config.password_hash):
            raise HTTPException(401, 'Invalid credentials')
        token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        old = request.cookies.get(_COOKIE, '')
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            active = db.execute("SELECT value FROM auth_metadata WHERE key = 'credential'").fetchone()
            if not active or not hmac.compare_digest(active[0], _digest(self.config.password_hash)):
                raise HTTPException(401, 'Authentication configuration changed')
            db.execute('DELETE FROM auth_sessions WHERE expires <= ?', (now,))
            if old and len(old) <= 256 and old.isascii():
                db.execute('DELETE FROM auth_sessions WHERE token_hash = ?', (_digest(old),))
            db.execute('INSERT INTO auth_sessions VALUES (?, ?, ?)', (_digest(token), _digest(csrf), now + self.config.session_seconds))
        response.set_cookie(_COOKIE, token, max_age=self.config.session_seconds, httponly=True,
                            secure=self.config.secure_cookie, samesite='strict', path='/')
        response.headers['Cache-Control'] = 'no-store'
        return {'csrf_token': csrf}

    def logout(self, request: Request, response: Response):
        self.require_csrf(request)
        token = request.cookies.get(_COOKIE, '')
        with self.connect() as db:
            db.execute('DELETE FROM auth_sessions WHERE token_hash = ?', (_digest(token),))
        response.delete_cookie(_COOKIE, path='/', secure=self.config.secure_cookie, httponly=True, samesite='strict')
        response.headers['Cache-Control'] = 'no-store'
        response.status_code = 204
