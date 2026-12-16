"""Durable site-wide Checko budget and cache. No dependencies or network calls here."""
import argparse
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import time

DAILY_LIMIT = 15
CACHE_SECONDS = 86400
NEGATIVE_SECONDS = 3600
ERROR_SECONDS = 60
MOSCOW = timezone(timedelta(hours=3), 'Europe/Moscow')


class LimitReached(Exception):
    def __init__(self, now):
        local = datetime.fromtimestamp(now, MOSCOW)
        reset = datetime.combine(local.date() + timedelta(days=1), datetime.min.time(), MOSCOW)
        self.reset_at = reset.isoformat()
        self.retry_after = max(1, int(reset.timestamp() - now) + 1)


class StorageUnavailable(Exception):
    pass


class LookupBusy(Exception):
    pass


class ProviderUnavailable(Exception):
    pass


def day_at(now):
    return datetime.fromtimestamp(now, MOSCOW).date().isoformat()


def initialize(directory, *, initial_day, initial_used):
    """Explicit first deployment only. Never reset an existing ledger on startup."""
    if not 0 <= initial_used <= DAILY_LIMIT:
        raise ValueError('invalid initial count')
    datetime.strptime(initial_day, '%Y-%m-%d')
    root = Path(directory)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = root / 'checko.sqlite3'
    # O_EXCL refuses an accidental redeploy/reset of the existing quota.
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(fd)
    db = sqlite3.connect(path)
    try:
        db.execute('PRAGMA journal_mode=WAL')
        db.execute('PRAGMA synchronous=FULL')
        db.executescript('''
            CREATE TABLE metadata(version INTEGER NOT NULL CHECK(version=1));
            INSERT INTO metadata VALUES(1);
            CREATE TABLE usage(day TEXT PRIMARY KEY, used INTEGER NOT NULL CHECK(used BETWEEN 0 AND 15));
            CREATE TABLE cache(key TEXT PRIMARY KEY, expires REAL NOT NULL, payload TEXT, failed INTEGER NOT NULL);
        ''')
        db.execute('INSERT INTO usage VALUES(?, ?)', (initial_day, initial_used))
        db.commit()
        (root / 'locks').mkdir(mode=0o700, exist_ok=True)
    finally:
        db.close()


class CheckoGate:
    def __init__(self, directory, clock=time.time, lock_wait=8):
        self.root = Path(directory)
        self.clock = clock
        self.lock_wait = lock_wait

    @contextmanager
    def connection(self):
        db = None
        try:
            # mode=rw: a missing/corrupt DB never becomes a new zero counter.
            db = sqlite3.connect((self.root / 'checko.sqlite3').resolve().as_uri() + '?mode=rw',
                                 uri=True, timeout=5, isolation_level=None)
            db.execute('PRAGMA synchronous=FULL')
            db.execute('PRAGMA busy_timeout=5000')
            if db.execute('SELECT version FROM metadata').fetchall() != [(1,)]:
                raise StorageUnavailable()
            yield db
        except sqlite3.Error:
            raise StorageUnavailable() from None
        finally:
            if db is not None:
                db.close()

    def status(self):
        now = self.clock()
        with self.connection() as db:
            row = db.execute('SELECT used FROM usage WHERE day=?', (day_at(now),)).fetchone()
            used = row[0] if row else 0
        if not 0 <= used <= DAILY_LIMIT:
            raise StorageUnavailable()
        return {'limit': DAILY_LIMIT, 'used': used, 'remaining': DAILY_LIMIT-used,
                'timezone': 'Europe/Moscow', 'day': day_at(now), 'cacheTTLSeconds': CACHE_SECONDS}

    def _cached(self, key):
        with self.connection() as db:
            row = db.execute('SELECT payload, failed FROM cache WHERE key=? AND expires>?',
                             (key, self.clock())).fetchone()
        if row is None:
            return None
        if row[1]:
            raise ProviderUnavailable()
        try:
            return json.loads(row[0])
        except (ValueError, TypeError):
            raise StorageUnavailable() from None

    @contextmanager
    def _singleflight(self, key):
        # 64 fixed stripes: hostile random INNs cannot create unlimited lock files.
        stripe = int(hashlib.sha256(key.encode()).hexdigest()[:8], 16) % 64
        try:
            fd = os.open(self.root / 'locks' / str(stripe), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        except OSError:
            raise StorageUnavailable() from None
        try:
            deadline = time.monotonic() + self.lock_wait
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise LookupBusy()
                    time.sleep(0.025)
            yield
        finally:
            os.close(fd)

    def lookup(self, inn, entity_type, fetch):
        key = entity_type + ':' + inn
        cached = self._cached(key)
        if cached is not None:
            return cached
        with self._singleflight(key):
            cached = self._cached(key)  # Another worker may just have populated it.
            if cached is not None:
                return cached
            with self.connection() as db:
                db.execute('BEGIN IMMEDIATE')
                now = self.clock()
                day = day_at(now)
                db.execute('INSERT OR IGNORE INTO usage VALUES(?, 0)', (day,))
                used = db.execute('SELECT used FROM usage WHERE day=?', (day,)).fetchone()[0]
                if used >= DAILY_LIMIT:
                    db.rollback()
                    raise LimitReached(now)
                db.execute('UPDATE usage SET used=used+1 WHERE day=?', (day,))
                db.execute('DELETE FROM cache WHERE expires<=?', (now,))
                db.commit()  # Durable BEFORE network; never refund an uncertain request.
            failed = False
            try:
                payload = fetch(inn, entity_type)
                if not isinstance(payload, dict):
                    raise ProviderUnavailable()
                data = payload.get('data') or {}
                positive = ((payload.get('meta') or {}).get('status') != 'error' and
                            isinstance(data, dict) and str(data.get('ИНН', '')) == inn)
                ttl = (CACHE_SECONDS if positive else ERROR_SECONDS
                       if (payload.get('meta') or {}).get('status') == 'error' else NEGATIVE_SECONDS)
                serialized = json.dumps(payload, ensure_ascii=False)
            except Exception:
                # Short error cache suppresses repeated charged attempts during outages.
                failed, serialized, ttl = True, None, ERROR_SECONDS
            with self.connection() as db:
                db.execute('INSERT OR REPLACE INTO cache VALUES(?, ?, ?, ?)',
                           (key, self.clock()+ttl, serialized, int(failed)))
            if failed:
                raise ProviderUnavailable()
            return payload


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--init', required=True, metavar='STATE_DIRECTORY')
    parser.add_argument('--day', required=True)
    parser.add_argument('--used', required=True, type=int)
    args = parser.parse_args()
    os.umask(0o077)
    initialize(args.init, initial_day=args.day, initial_used=args.used)
