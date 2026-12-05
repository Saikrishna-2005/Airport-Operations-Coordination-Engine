"""Persistent local weighted API budgets; not provider billing balances."""
from contextlib import closing
from dataclasses import dataclass
import os
from pathlib import Path
import hashlib
import sqlite3
import time
import math
from uuid import uuid4

DB_PATH = Path(__file__).resolve().parents[2] / 'data' / 'api_quota.db'


def _configured_quota_dir():
    value = os.getenv('AOCE_QUOTA_DIR')
    return Path(value).expanduser() if value else None


def _default_db_path():
    quota_dir = _configured_quota_dir()
    return quota_dir / DB_PATH.name if quota_dir else DB_PATH


def _require_existing_ledger(path):
    if not path.is_file():
        raise FileNotFoundError(
            f'Required quota database is missing from AOCE_QUOTA_DIR: {path}'
        )
    if path.stat().st_size == 0:
        raise sqlite3.DatabaseError(f'Required quota database is empty: {path}')

    required_columns = {
        'quota': {'provider', 'category', 'used', 'cooldown_until'},
        'endpoint_usage': {'provider', 'category', 'endpoint', 'attempts'},
        'pending_request': {'provider', 'category', 'request_id'},
    }
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)) as db:
            table_columns = {
                table: {row[1] for row in db.execute(f'PRAGMA table_info({table})')}
                for table in required_columns
            }
    except sqlite3.Error as exc:
        raise sqlite3.DatabaseError(
            f'Required quota database could not be validated: {path}'
        ) from exc

    for table, columns in required_columns.items():
        missing = columns - table_columns[table]
        if missing:
            missing_columns = ', '.join(sorted(missing))
            raise sqlite3.DatabaseError(
                f'Required quota database has an incomplete {table} table '
                f'(missing: {missing_columns}): {path}'
            )


@dataclass(frozen=True)
class QuotaDecision:
    allowed: bool
    reason: str
    used: int
    remaining: int
    request_id: str | None = None

class ApiQuota:
    def __init__(self, db_path=None, *, verified_subscription_id=None):
        quota_dir = _configured_quota_dir()
        db_path = _default_db_path() if db_path is None else db_path
        self.path = Path(db_path)
        if quota_dir and self.path.parent.resolve() == quota_dir.resolve():
            _require_existing_ledger(self.path)
        else:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self._cirium_provider = (
            self._scoped_provider(verified_subscription_id)
            if verified_subscription_id is not None else 'cirium'
        )
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute('CREATE TABLE IF NOT EXISTS quota (provider TEXT, category TEXT, used INTEGER NOT NULL DEFAULT 0, cooldown_until REAL NOT NULL DEFAULT 0, PRIMARY KEY(provider, category))')
            db.execute('CREATE TABLE IF NOT EXISTS endpoint_usage (provider TEXT, category TEXT, endpoint TEXT, attempts INTEGER NOT NULL DEFAULT 0, credits INTEGER NOT NULL DEFAULT 0, legacy_attempts INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(provider, category, endpoint))')

            db.execute("CREATE TABLE IF NOT EXISTS pending_request (provider TEXT, category TEXT, request_id TEXT NOT NULL, PRIMARY KEY(provider, category))")

            columns = {row[1] for row in db.execute('PRAGMA table_info(endpoint_usage)')}
            if 'credits' not in columns and 'legacy_attempts' not in columns:
                db.execute('ALTER TABLE endpoint_usage ADD COLUMN credits INTEGER NOT NULL DEFAULT 0')
                db.execute('ALTER TABLE endpoint_usage ADD COLUMN legacy_attempts INTEGER NOT NULL DEFAULT 0')
                db.execute('UPDATE endpoint_usage SET legacy_attempts=attempts')
            elif not {'credits', 'legacy_attempts'}.issubset(columns):
                raise sqlite3.DatabaseError('Incomplete endpoint accounting schema')

    @classmethod
    def for_verified_subscription(cls, verified_subscription_id, *, verified_initial_used):
        if type(verified_initial_used) is not int or verified_initial_used < 0:
            raise ValueError('Verified initial Cirium usage required')
        provider = cls._scoped_provider(verified_subscription_id)
        digest = provider.partition(':')[2]
        db_path = _default_db_path().with_name(f'api_quota_{digest}.db')
        return cls(db_path, verified_subscription_id=verified_subscription_id)

    def _connect(self):
        return sqlite3.connect(self.path, timeout=10)

    @staticmethod
    def _scoped_provider(verified_subscription_id):
        if not isinstance(verified_subscription_id, str) or not verified_subscription_id.strip():
            raise ValueError('Verified Cirium subscription ID required')
        value = verified_subscription_id.strip()
        return f"cirium:{hashlib.sha256(value.encode('utf-8')).hexdigest()}"

    def attribute_legacy_cirium(self, verified_subscription_id):
        """Move legacy rows only after verifying they all belong to this subscription."""
        provider = self._scoped_provider(verified_subscription_id)
        with closing(self._connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            for table in ('quota', 'endpoint_usage', 'pending_request'):
                db.execute(
                    f'UPDATE {table} SET provider=? WHERE provider=?',
                    (provider, 'cirium'),
                )

    @staticmethod
    def _has_unattributed_legacy(db, category):
        return any(
            db.execute(
                f'SELECT 1 FROM {table} WHERE provider=? AND category=? LIMIT 1',
                ('cirium', category),
            ).fetchone()
            for table in ('quota', 'endpoint_usage', 'pending_request')
        )

    @staticmethod
    def _has_scoped_cirium_records(db, category):
        return any(
            db.execute(
                f"SELECT 1 FROM {table} WHERE provider LIKE 'cirium:%' "
                'AND category=? LIMIT 1',
                (category,),
            ).fetchone()
            for table in ('quota', 'endpoint_usage', 'pending_request')
        )

    @staticmethod
    def _key(value):
        if not isinstance(value, str) or not value.strip():
            raise ValueError('Nonempty quota key required')
        return value.strip().lower()

    def _provider_key(self, provider):
        provider = self._key(provider)
        return self._cirium_provider if provider == 'cirium' else provider

    def reserve(
        self,
        provider,
        category,
        endpoint,
        *,
        limit,
        mode,
        initial_used=0,
        cost=1,
        protected=False,
        on_reserved=None,
    ):
        """Reserve atomically. Every live HTTP attempt requires its own reservation.

        initial_used seeds a new category only; no automatic reset or refund.
        Database errors propagate: callers must block the external request.
        """
        provider = self._provider_key(provider)
        category, endpoint = map(self._key, (category, endpoint))
        if type(limit) is not int or limit < 0 or type(initial_used) is not int or initial_used < 0:
            raise ValueError('Invalid budget')
        if type(cost) is not int or cost <= 0:
            raise ValueError('Invalid credit cost')
        if mode == 'synthetic':
            return QuotaDecision(True, 'synthetic', 0, limit)
        if mode != 'live':
            raise ValueError('Invalid mode')
        db = self._connect()
        try:
            with db:
                db.execute('BEGIN IMMEDIATE')
                if provider.startswith('cirium:') and self._has_unattributed_legacy(db, category):
                    row = db.execute(
                        'SELECT used FROM quota WHERE provider=? AND category=?',
                        (provider, category),
                    ).fetchone()
                    used = row[0] if row else 0
                    return QuotaDecision(
                        False, 'unattributed_legacy', used, max(0, limit-used),
                    )
                if provider == 'cirium' and self._has_scoped_cirium_records(db, category):
                    row = db.execute(
                        'SELECT used FROM quota WHERE provider=? AND category=?',
                        (provider, category),
                    ).fetchone()
                    used = row[0] if row else 0
                    return QuotaDecision(
                        False, 'unverified_account', used, max(0, limit-used),
                    )
                db.execute('INSERT OR IGNORE INTO quota(provider,category,used) VALUES(?,?,?)', (provider,category,initial_used))
                used, until = db.execute('SELECT used,cooldown_until FROM quota WHERE provider=? AND category=?',(provider,category)).fetchone()
                if db.execute("SELECT 1 FROM pending_request WHERE provider=? AND category=?", (provider, category)).fetchone():
                    return QuotaDecision(False, "pending_request", used, max(0, limit-used))
                if until > time.time():
                    return QuotaDecision(False,'cooldown',used,max(0,limit-used))
                if used + cost > limit:
                    return QuotaDecision(False,'budget_exhausted',used,max(0,limit-used))
                if on_reserved is not None:
                    on_reserved()
                db.execute('UPDATE quota SET used=used+? WHERE provider=? AND category=?',(cost,provider,category))
                db.execute('INSERT INTO endpoint_usage(provider,category,endpoint,attempts,credits) VALUES(?,?,?,1,?) ON CONFLICT(provider,category,endpoint) DO UPDATE SET attempts=attempts+1,credits=credits+excluded.credits',(provider,category,endpoint,cost))
                request_id = uuid4().hex if protected else None
                if request_id:
                    db.execute("INSERT INTO pending_request VALUES (?,?,?)", (provider, category, request_id))
                return QuotaDecision(True,'reserved',used+cost,limit-used-cost,request_id)
        finally:
            db.close()

    def finalize(self, provider, category, request_id, *, cooldown_seconds=None):
        """Atomically persist outcome and clear only the matching pending marker."""
        provider = self._provider_key(provider)
        category = self._key(category)
        if not isinstance(request_id, str) or not request_id:
            raise ValueError("Missing request ID")
        if cooldown_seconds is not None and (
            isinstance(cooldown_seconds, bool) or not isinstance(cooldown_seconds, (int, float))
            or not math.isfinite(cooldown_seconds) or cooldown_seconds <= 0
            or not math.isfinite(time.time() + cooldown_seconds)
        ):
            raise ValueError("Invalid cooldown")
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT request_id FROM pending_request WHERE provider=? AND category=?", (provider, category)).fetchone()
            if row != (request_id,):
                raise ValueError("Pending request ID mismatch")
            if cooldown_seconds is not None:
                db.execute("UPDATE quota SET cooldown_until=max(cooldown_until,?) WHERE provider=? AND category=?", (time.time()+cooldown_seconds, provider, category))
            db.execute("DELETE FROM pending_request WHERE provider=? AND category=? AND request_id=?", (provider, category, request_id))

    def pending(self, provider, category):
        """Inspect unresolved request ID; never automatically clears it."""
        provider = self._provider_key(provider)
        category = self._key(category)
        with closing(self._connect()) as db:
            row = db.execute("SELECT request_id FROM pending_request WHERE provider=? AND category=?", (provider, category)).fetchone()
            return row[0] if row else None

    def cooldown(self, provider, category, *, seconds=300):
        """Apply category-wide cooldown; never shorten an existing cooldown."""
        provider, category = self._provider_key(provider), self._key(category)
        if isinstance(seconds,bool) or not isinstance(seconds,(int,float)) or not math.isfinite(seconds) or seconds <= 0:
            raise ValueError('Invalid cooldown')
        db=self._connect()
        try:
            with db:
                db.execute('INSERT INTO quota(provider,category,cooldown_until) VALUES(?,?,?) ON CONFLICT(provider,category) DO UPDATE SET cooldown_until=max(cooldown_until,excluded.cooldown_until)',(provider,category,time.time()+seconds))
        finally:
            db.close()

    def usage(self, provider, category):
        provider, category = self._provider_key(provider), self._key(category)
        db=self._connect()
        try:
            row=db.execute('SELECT used,cooldown_until FROM quota WHERE provider=? AND category=?',(provider,category)).fetchone()
            endpoints=dict(db.execute('SELECT endpoint,attempts FROM endpoint_usage WHERE provider=? AND category=?',(provider,category)))
            return {'used':row[0] if row else 0,'cooldown_until':row[1] if row else 0,'endpoints':endpoints}
        finally:
            db.close()

    def is_initialized(self, provider, category):
        provider = self._provider_key(provider)
        category = self._key(category)
        db = self._connect()
        try:
            return db.execute(
                'SELECT 1 FROM quota WHERE provider=? AND category=?',
                (provider, category),
            ).fetchone() is not None
        finally:
            db.close()

    def endpoint_accounting(self, provider, category):
        """Known credits since migration; earlier attempt costs remain unknown."""
        provider = self._provider_key(provider)
        category = self._key(category)
        with closing(self._connect()) as db:
            rows = db.execute(
                'SELECT endpoint, attempts, credits, legacy_attempts FROM endpoint_usage WHERE provider=? AND category=?',
                (provider, category),
            ).fetchall()
        return {endpoint: {'attempts': attempts, 'known_credits': credits,
                           'unknown_credit_attempts': legacy,
                           'total_credits': credits if legacy == 0 else None}
                for endpoint, attempts, credits, legacy in rows}
