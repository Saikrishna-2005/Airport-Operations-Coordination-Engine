"""Persistent per-user initiation limits for interactive Cirium refreshes."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import math
import os
from pathlib import Path
import sqlite3
from threading import Event, Thread
import time
from uuid import uuid4


_DEFAULT_LIMIT = 3
_DEFAULT_WINDOW_SECONDS = 600
_RESERVATION_LEASE_SECONDS = 120
_DEFAULT_REFRESH_LEASE_SECONDS = 120


class RefreshRateLimitUnavailable(OSError):
    """Raised when the persistent limiter cannot safely authorize a request."""


@dataclass(frozen=True)
class RefreshRateLimitDecision:
    allowed: bool
    request_id: str | None = None
    retry_after_seconds: int | None = None


@dataclass(frozen=True)
class AirportRefreshOwnershipDecision:
    ownership: "AirportRefreshOwnership | None"
    retry_after_seconds: int | None = None


def _subscription_key(subscription_id: str | None) -> str:
    if subscription_id is None:
        value = "default"
    elif not isinstance(subscription_id, str):
        raise RefreshRateLimitUnavailable(
            "Cirium subscription identity is invalid for refresh coordination."
        )
    elif not subscription_id.strip():
        value = "default"
    else:
        value = f"verified:{subscription_id.strip()}"
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


class AirportRefreshOwnership:
    def __init__(
        self,
        limiter: "CiriumRefreshRateLimiter",
        subscription_key: str,
        airport_code: str,
        owner_token: str,
        lease_seconds: int,
        *,
        heartbeat_interval_seconds: float,
    ):
        self._limiter = limiter
        self._subscription_key = subscription_key
        self._airport_code = airport_code
        self.owner_token = owner_token
        self._lease_seconds = lease_seconds
        self._stop_heartbeat = Event()
        self._ownership_lost = Event()
        self._heartbeat_interval_seconds = heartbeat_interval_seconds
        self._heartbeat_thread = Thread(
            target=self._heartbeat,
            name="cirium-airport-refresh-lease",
            daemon=True,
        )
        self._heartbeat_thread.start()

    def _heartbeat(self):
        while not self._stop_heartbeat.wait(self._heartbeat_interval_seconds):
            try:
                self.renew()
            except RefreshRateLimitUnavailable:
                self._ownership_lost.set()
                return

    def renew(self) -> None:
        if self._ownership_lost.is_set():
            raise RefreshRateLimitUnavailable(
                "Airport refresh ownership was lost; provider polling was blocked."
            )
        self._limiter._renew_airport_refresh(
            self._subscription_key,
            self._airport_code,
            self.owner_token,
            self._lease_seconds,
        )

    def run_while_owned(self, action):
        if self._ownership_lost.is_set():
            raise RefreshRateLimitUnavailable(
                "Airport refresh ownership was lost; snapshot persistence was blocked."
            )
        return self._limiter._run_airport_refresh_action(
            self._subscription_key,
            self._airport_code,
            self.owner_token,
            action,
        )

    def release(self) -> None:
        self._stop_heartbeat.set()
        self._heartbeat_thread.join(timeout=10)
        if self._heartbeat_thread.is_alive():
            raise RefreshRateLimitUnavailable(
                "Airport refresh lease renewal did not stop safely."
            )
        self._limiter._release_airport_refresh(
            self._subscription_key,
            self._airport_code,
            self.owner_token,
        )


def rate_limit_configuration() -> tuple[int, int]:
    try:
        limit = int(os.getenv("CIRIUM_REFRESH_USER_LIMIT", str(_DEFAULT_LIMIT)))
        window_seconds = int(
            os.getenv("CIRIUM_REFRESH_USER_WINDOW_SECONDS", str(_DEFAULT_WINDOW_SECONDS))
        )
    except ValueError as exc:
        raise RefreshRateLimitUnavailable(
            "Cirium refresh rate-limit configuration is invalid."
        ) from exc
    if limit < 1 or window_seconds < 1:
        raise RefreshRateLimitUnavailable(
            "Cirium refresh rate-limit configuration must be positive."
        )
    return limit, window_seconds


def rate_limit_database_path() -> Path:
    configured_directory = os.getenv("AOCE_QUOTA_DIR")
    if configured_directory:
        directory = Path(configured_directory).expanduser()
        if not directory.is_dir():
            raise RefreshRateLimitUnavailable(
                "The configured persistent quota directory is unavailable."
            )
    else:
        directory = Path(__file__).resolve().parents[2] / "data"
    return directory / "cirium_refresh_rate_limit.db"


class CiriumRefreshRateLimiter:
    def __init__(self, path: str | Path | None = None, *, clock=time.time):
        self.path = Path(path) if path is not None else rate_limit_database_path()
        self._clock = clock

    def _connect(self):
        try:
            connection = sqlite3.connect(self.path, timeout=10)
            connection.execute("PRAGMA busy_timeout = 10000")
            return connection
        except (sqlite3.Error, OSError) as exc:
            raise RefreshRateLimitUnavailable(
                "Persistent Cirium refresh rate limiting is unavailable."
            ) from exc

    @staticmethod
    def _initialize(connection):
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS cirium_refresh_initiations (
                request_id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                user_key TEXT NOT NULL,
                created_at REAL NOT NULL,
                initiated_at REAL,
                lease_expires_at REAL NOT NULL,
                outcome TEXT NOT NULL
            )
            """
        )
        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_cirium_refresh_user_initiated
            ON cirium_refresh_initiations (user_key, initiated_at)
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS cirium_airport_refresh_ownership (
                subscription_key TEXT NOT NULL,
                airport_code TEXT NOT NULL,
                owner_token TEXT NOT NULL,
                acquired_at REAL NOT NULL,
                lease_expires_at REAL NOT NULL,
                PRIMARY KEY (subscription_key, airport_code)
            )
            """
        )

    def acquire_airport_refresh(
        self,
        subscription_id: str | None,
        airport_code: str,
        *,
        lease_seconds: int = _DEFAULT_REFRESH_LEASE_SECONDS,
        heartbeat_interval_seconds: float | None = None,
    ) -> AirportRefreshOwnershipDecision:
        if not isinstance(airport_code, str) or not airport_code.strip():
            raise RefreshRateLimitUnavailable(
                "Airport identity is invalid for refresh coordination."
            )
        if type(lease_seconds) is not int or lease_seconds < 3:
            raise RefreshRateLimitUnavailable(
                "Airport refresh ownership lease must be at least three seconds."
            )

        subscription_key = _subscription_key(subscription_id)
        code = airport_code.strip().upper()
        now = self._clock()
        token = uuid4().hex
        connection = self._connect()
        try:
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                self._initialize(connection)
                connection.execute(
                    """
                    DELETE FROM cirium_airport_refresh_ownership
                    WHERE lease_expires_at <= ?
                    """,
                    (now,),
                )
                connection.execute(
                    """
                    INSERT OR IGNORE INTO cirium_airport_refresh_ownership (
                        subscription_key, airport_code, owner_token,
                        acquired_at, lease_expires_at
                    ) VALUES (?, ?, ?, ?, ?)
                    """,
                    (subscription_key, code, token, now, now + lease_seconds),
                )
                row = connection.execute(
                    """
                    SELECT owner_token, lease_expires_at
                    FROM cirium_airport_refresh_ownership
                    WHERE subscription_key = ? AND airport_code = ?
                    """,
                    (subscription_key, code),
                ).fetchone()
                if row is None:
                    raise RefreshRateLimitUnavailable(
                        "Airport refresh ownership could not be verified."
                    )
                if row[0] != token:
                    return AirportRefreshOwnershipDecision(
                        ownership=None,
                        retry_after_seconds=max(1, int(row[1] - now + 0.999)),
                    )
        except RefreshRateLimitUnavailable:
            raise
        except (sqlite3.Error, OSError) as exc:
            raise RefreshRateLimitUnavailable(
                "Persistent airport refresh coordination is unavailable."
            ) from exc
        finally:
            connection.close()

        interval = heartbeat_interval_seconds
        if interval is None:
            interval = max(0.5, min(10.0, lease_seconds / 3))
        if (
            isinstance(interval, bool)
            or not isinstance(interval, (int, float))
            or not math.isfinite(interval)
            or interval <= 0
        ):
            self._release_airport_refresh(subscription_key, code, token)
            raise RefreshRateLimitUnavailable(
                "Airport refresh heartbeat interval is invalid."
            )
        ownership = AirportRefreshOwnership(
            self,
            subscription_key,
            code,
            token,
            lease_seconds,
            heartbeat_interval_seconds=float(interval),
        )
        return AirportRefreshOwnershipDecision(ownership=ownership)

    def _renew_airport_refresh(
        self,
        subscription_key: str,
        airport_code: str,
        owner_token: str,
        lease_seconds: int,
    ) -> None:
        now = self._clock()
        connection = self._connect()
        try:
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                cursor = connection.execute(
                    """
                    UPDATE cirium_airport_refresh_ownership
                    SET lease_expires_at = ?
                    WHERE subscription_key = ?
                      AND airport_code = ?
                      AND owner_token = ?
                      AND lease_expires_at > ?
                    """,
                    (
                        now + lease_seconds,
                        subscription_key,
                        airport_code,
                        owner_token,
                        now,
                    ),
                )
                if cursor.rowcount != 1:
                    raise RefreshRateLimitUnavailable(
                        "Airport refresh ownership expired or was replaced."
                    )
        except RefreshRateLimitUnavailable:
            raise
        except (sqlite3.Error, OSError) as exc:
            raise RefreshRateLimitUnavailable(
                "Airport refresh ownership could not be renewed."
            ) from exc
        finally:
            connection.close()

    def _release_airport_refresh(
        self,
        subscription_key: str,
        airport_code: str,
        owner_token: str,
    ) -> None:
        connection = self._connect()
        try:
            with connection:
                connection.execute(
                    """
                    DELETE FROM cirium_airport_refresh_ownership
                    WHERE subscription_key = ?
                      AND airport_code = ?
                      AND owner_token = ?
                    """,
                    (subscription_key, airport_code, owner_token),
                )
        except (sqlite3.Error, OSError) as exc:
            raise RefreshRateLimitUnavailable(
                "Airport refresh ownership could not be released."
            ) from exc
        finally:
            connection.close()

    def _run_airport_refresh_action(
        self,
        subscription_key: str,
        airport_code: str,
        owner_token: str,
        action,
    ):
        connection = self._connect()
        try:
            try:
                connection.execute("BEGIN IMMEDIATE")
                row = connection.execute(
                    """
                    SELECT lease_expires_at
                    FROM cirium_airport_refresh_ownership
                    WHERE subscription_key = ?
                      AND airport_code = ?
                      AND owner_token = ?
                    """,
                    (subscription_key, airport_code, owner_token),
                ).fetchone()
            except (sqlite3.Error, OSError) as exc:
                raise RefreshRateLimitUnavailable(
                    "Airport refresh ownership could not be verified for snapshot persistence."
                ) from exc
            if row is None or row[0] <= self._clock():
                raise RefreshRateLimitUnavailable(
                    "Airport refresh ownership expired or was replaced; snapshot persistence was blocked."
                )
            result = action()
            try:
                connection.commit()
            except sqlite3.Error as exc:
                raise RefreshRateLimitUnavailable(
                    "Airport refresh ownership could not be committed after snapshot persistence."
                ) from exc
            return result
        finally:
            connection.close()

    def reserve(
        self,
        user_id: str,
        *,
        limit: int,
        window_seconds: int,
    ) -> RefreshRateLimitDecision:
        if not isinstance(user_id, str) or not user_id.strip():
            raise RefreshRateLimitUnavailable(
                "Authenticated user identity is unavailable for rate limiting."
            )
        if type(limit) is not int or limit < 1:
            raise RefreshRateLimitUnavailable("Invalid Cirium refresh rate limit.")
        if type(window_seconds) is not int or window_seconds < 1:
            raise RefreshRateLimitUnavailable("Invalid Cirium refresh rate window.")

        now = self._clock()
        cutoff = now - window_seconds
        user_id = user_id.strip()
        user_key = hashlib.sha256(user_id.encode("utf-8")).hexdigest()
        connection = self._connect()
        try:
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                self._initialize(connection)
                connection.execute(
                    """
                    DELETE FROM cirium_refresh_initiations
                    WHERE (initiated_at IS NOT NULL AND initiated_at <= ?)
                       OR (initiated_at IS NULL AND lease_expires_at <= ?)
                    """,
                    (cutoff, now),
                )
                recent = connection.execute(
                    """
                    SELECT initiated_at + ? AS expires_at
                    FROM cirium_refresh_initiations
                    WHERE user_key = ?
                      AND initiated_at IS NOT NULL
                      AND initiated_at > ?
                    """,
                    (window_seconds, user_key, cutoff),
                ).fetchall()
                pending = connection.execute(
                    """
                    SELECT lease_expires_at
                    FROM cirium_refresh_initiations
                    WHERE user_key = ?
                      AND initiated_at IS NULL
                      AND lease_expires_at > ?
                    """,
                    (user_key, now),
                ).fetchall()
                if len(recent) + len(pending) >= limit:
                    expiries = [row[0] for row in recent + pending]
                    retry_after = max(1, int(min(expiries) - now + 0.999))
                    return RefreshRateLimitDecision(
                        allowed=False,
                        retry_after_seconds=retry_after,
                    )

                request_id = uuid4().hex
                connection.execute(
                    """
                    INSERT INTO cirium_refresh_initiations (
                        request_id, user_id, user_key, created_at,
                        initiated_at, lease_expires_at, outcome
                    ) VALUES (?, ?, ?, ?, NULL, ?, 'reserved')
                    """,
                    (
                        request_id,
                        user_id,
                        user_key,
                        now,
                        now + _RESERVATION_LEASE_SECONDS,
                    ),
                )
                return RefreshRateLimitDecision(
                    allowed=True,
                    request_id=request_id,
                )
        except (sqlite3.Error, OSError) as exc:
            raise RefreshRateLimitUnavailable(
                "Persistent Cirium refresh rate limiting is unavailable."
            ) from exc
        finally:
            connection.close()

    def mark_initiated(self, request_id: str) -> None:
        connection = self._connect()
        try:
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                cursor = connection.execute(
                    """
                    UPDATE cirium_refresh_initiations
                    SET initiated_at = ?, outcome = 'in_progress'
                    WHERE request_id = ?
                      AND initiated_at IS NULL
                      AND lease_expires_at > ?
                    """,
                    (self._clock(), request_id, self._clock()),
                )
                if cursor.rowcount != 1:
                    raise RefreshRateLimitUnavailable(
                        "The Cirium refresh rate-limit reservation expired."
                    )
        except RefreshRateLimitUnavailable:
            raise
        except (sqlite3.Error, OSError) as exc:
            raise RefreshRateLimitUnavailable(
                "Persistent Cirium refresh rate limiting is unavailable."
            ) from exc
        finally:
            connection.close()

    def finish(self, request_id: str, outcome: str) -> None:
        if outcome not in {"success", "partial", "failed"}:
            raise ValueError("Invalid Cirium refresh outcome.")
        connection = self._connect()
        try:
            with connection:
                cursor = connection.execute(
                    """
                    UPDATE cirium_refresh_initiations
                    SET outcome = ?
                    WHERE request_id = ?
                      AND initiated_at IS NOT NULL
                    """,
                    (outcome, request_id),
                )
                if cursor.rowcount != 1:
                    raise RefreshRateLimitUnavailable(
                        "The initiated Cirium refresh record is unavailable."
                    )
        except RefreshRateLimitUnavailable:
            raise
        except (sqlite3.Error, OSError) as exc:
            raise RefreshRateLimitUnavailable(
                "Persistent Cirium refresh outcome recording is unavailable."
            ) from exc
        finally:
            connection.close()

    def release(self, request_id: str) -> None:
        connection = self._connect()
        try:
            with connection:
                connection.execute(
                    """
                    DELETE FROM cirium_refresh_initiations
                    WHERE request_id = ?
                      AND initiated_at IS NULL
                    """,
                    (request_id,),
                )
        except (sqlite3.Error, OSError) as exc:
            raise RefreshRateLimitUnavailable(
                "Persistent Cirium refresh reservation cleanup is unavailable."
            ) from exc
        finally:
            connection.close()


class CiriumRefreshReservation:
    def __init__(self, limiter: CiriumRefreshRateLimiter, request_id: str):
        self._limiter = limiter
        self.request_id = request_id
        self._initiated = False

    @property
    def initiated(self) -> bool:
        return self._initiated

    def mark_initiated(self) -> None:
        if not self._initiated:
            self._limiter.mark_initiated(self.request_id)
            self._initiated = True

    def finish(self, outcome: str) -> None:
        if self._initiated:
            self._limiter.finish(self.request_id, outcome)

    def release_if_not_initiated(self) -> None:
        if not self._initiated:
            self._limiter.release(self.request_id)
