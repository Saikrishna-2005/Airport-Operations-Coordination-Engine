import hashlib
import os
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import airport_board
from app.core.dependencies import get_current_user
from app.research_agent.tools import cirium_tool
from app.research_agent.tools.api_quota import ApiQuota
from app.research_agent.tools.airport_lookup import Airport
from app.research_agent.tools.cirium_refresh_rate_limit import (
    CiriumRefreshRateLimiter,
    RefreshRateLimitUnavailable,
)


def _snapshot(airport, *, age_seconds=0):
    now = datetime.now(timezone.utc)
    provider_at = now - timedelta(seconds=age_seconds)
    return {
        "rows": [{
            "flight_id": f"{airport}-flight-1",
            "direction": "departure",
            "source_id": f"{airport}-source",
            "operational_data": {"flight_number": "AI101"},
        }],
        "sources": [{
            "source_id": f"{airport}-source",
            "provider": "cirium",
            "data_type": "live",
            "retrieved_at": provider_at.isoformat(),
        }],
        "provider_retrieved_at": provider_at.isoformat(),
        "cache_timestamp": provider_at.isoformat(),
        "snapshot_age_seconds": age_seconds,
        "source_metadata": {},
    }


class PersistentCiriumRefreshLimiterTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "rate-limit.db"
        self.addCleanup(self.temp.cleanup)

    def test_limit_is_atomic_across_threads_and_persists_across_instances(self):
        limiter = CiriumRefreshRateLimiter(self.path)
        barrier = threading.Barrier(8)

        def reserve(index):
            barrier.wait(timeout=5)
            decision = limiter.reserve(
                "same-user",
                limit=3,
                window_seconds=600,
            )
            if decision.allowed:
                limiter.mark_initiated(decision.request_id)
                limiter.finish(decision.request_id, "success")
            return decision

        with ThreadPoolExecutor(max_workers=8) as executor:
            results = list(executor.map(reserve, range(8)))

        self.assertEqual(sum(item.allowed for item in results), 3)
        restarted = CiriumRefreshRateLimiter(self.path).reserve(
            "same-user",
            limit=3,
            window_seconds=600,
        )
        self.assertFalse(restarted.allowed)
        self.assertGreaterEqual(restarted.retry_after_seconds, 1)

    def test_expired_records_are_cleaned_and_allow_new_initiation(self):
        now = [1000.0]
        limiter = CiriumRefreshRateLimiter(self.path, clock=lambda: now[0])
        first = limiter.reserve("same-user", limit=1, window_seconds=60)
        limiter.mark_initiated(first.request_id)
        limiter.finish(first.request_id, "failed")

        now[0] += 61
        next_request = limiter.reserve("same-user", limit=1, window_seconds=60)

        self.assertTrue(next_request.allowed)
        with closing(sqlite3.connect(self.path)) as connection:
            self.assertEqual(
                connection.execute(
                    "SELECT COUNT(*) FROM cirium_refresh_initiations"
                ).fetchone()[0],
                1,
            )

    def test_airport_ownership_is_scoped_renewed_and_token_safe_after_recovery(self):
        now = [1000.0]
        limiter = CiriumRefreshRateLimiter(self.path, clock=lambda: now[0])
        first = limiter.acquire_airport_refresh(
            "subscription-a",
            "del",
            lease_seconds=10,
            heartbeat_interval_seconds=1000,
        )
        self.assertIsNotNone(first.ownership)

        same_airport = CiriumRefreshRateLimiter(self.path, clock=lambda: now[0])
        blocked = same_airport.acquire_airport_refresh(
            "subscription-a", "DEL", lease_seconds=10,
        )
        self.assertIsNone(blocked.ownership)

        different_airport = limiter.acquire_airport_refresh(
            "subscription-a", "HYD", lease_seconds=10,
        )
        different_subscription = limiter.acquire_airport_refresh(
            "subscription-b", "DEL", lease_seconds=10,
        )
        self.assertIsNotNone(different_airport.ownership)
        self.assertIsNotNone(different_subscription.ownership)

        now[0] += 11
        recovered = limiter.acquire_airport_refresh(
            "subscription-a", "DEL", lease_seconds=10,
        )
        self.assertIsNotNone(recovered.ownership)
        first.ownership.release()
        with closing(sqlite3.connect(self.path)) as connection:
            row = connection.execute(
                """
                SELECT owner_token FROM cirium_airport_refresh_ownership
                WHERE subscription_key = ? AND airport_code = 'DEL'
                """,
                (hashlib.sha256(b"verified:subscription-a").hexdigest(),),
            ).fetchone()
        self.assertEqual(row[0], recovered.ownership.owner_token)

        recovered.ownership.release()
        different_airport.ownership.release()
        different_subscription.ownership.release()

    def test_heartbeat_keeps_active_airport_ownership_past_initial_lease(self):
        now = [1000.0]
        limiter = CiriumRefreshRateLimiter(self.path, clock=lambda: now[0])
        renewed = threading.Event()
        original_renew = limiter._renew_airport_refresh

        def observe_renew(*args):
            original_renew(*args)
            renewed.set()

        limiter._renew_airport_refresh = observe_renew
        owned = limiter.acquire_airport_refresh(
            "subscription-a",
            "DEL",
            lease_seconds=10,
            heartbeat_interval_seconds=0.01,
        )
        self.assertTrue(renewed.wait(timeout=2))
        renewed.clear()
        now[0] += 9
        self.assertTrue(renewed.wait(timeout=2))
        with closing(sqlite3.connect(self.path)) as connection:
            lease_expiry = connection.execute(
                """
                SELECT lease_expires_at FROM cirium_airport_refresh_ownership
                WHERE airport_code = 'DEL'
                """
            ).fetchone()[0]
        self.assertGreater(lease_expiry, 1010)

        other = limiter.acquire_airport_refresh(
            "subscription-a", "DEL", lease_seconds=10,
        )
        self.assertIsNone(other.ownership)
        owned.ownership.release()

    def test_unavailable_store_fails_closed(self):
        limiter = CiriumRefreshRateLimiter(
            Path(self.temp.name) / "missing" / "rate-limit.db"
        )

        with self.assertRaises(RefreshRateLimitUnavailable):
            limiter.reserve("same-user", limit=3, window_seconds=600)

    def test_rate_limit_callback_failure_rolls_back_global_quota_reservation(self):
        quota = ApiQuota(self.path.parent / "quota.db")

        def fail_reservation():
            raise RefreshRateLimitUnavailable("fixture failure")

        with self.assertRaises(RefreshRateLimitUnavailable):
            quota.reserve(
                "cirium",
                "flight_status",
                "arrival_airport",
                limit=3,
                mode="live",
                protected=True,
                on_reserved=fail_reservation,
            )

        self.assertEqual(quota.usage("cirium", "flight_status")["used"], 0)
        self.assertIsNone(quota.pending("cirium", "flight_status"))


class CiriumRefreshEndpointTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.quota_dir = Path(self.temp.name) / "quota"
        self.quota_dir.mkdir()
        self.quota_path = self.quota_dir / "api_quota.db"
        with closing(sqlite3.connect(self.quota_path)) as connection:
            connection.executescript(
                """
                CREATE TABLE quota (
                    provider TEXT,
                    category TEXT,
                    used INTEGER NOT NULL DEFAULT 0,
                    cooldown_until REAL NOT NULL DEFAULT 0,
                    PRIMARY KEY(provider, category)
                );
                CREATE TABLE endpoint_usage (
                    provider TEXT,
                    category TEXT,
                    endpoint TEXT,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    credits INTEGER NOT NULL DEFAULT 0,
                    legacy_attempts INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY(provider, category, endpoint)
                );
                CREATE TABLE pending_request (
                    provider TEXT,
                    category TEXT,
                    request_id TEXT NOT NULL,
                    PRIMARY KEY(provider, category)
                );
                """
            )

        self.environment_patch = patch.dict(
            os.environ,
            {"AOCE_QUOTA_DIR": str(self.quota_dir)},
            clear=False,
        )
        self.environment_patch.start()
        self.addCleanup(self.environment_patch.stop)
        self.addCleanup(self.temp.cleanup)

        self.settings = SimpleNamespace(
            DATA_MODE="live",
            CIRIUM_ENABLED=True,
            CIRIUM_CACHE_TTL_SECONDS=300,
            CIRIUM_REQUEST_BUDGET=50,
            CIRIUM_INITIAL_USED=0,
            CIRIUM_VERIFIED_SUBSCRIPTION_ID=None,
            CIRIUM_VERIFIED_INITIAL_USED=None,
            CIRIUM_COOLDOWN_SECONDS=300,
        )
        self.settings_patch = patch.object(airport_board, "settings", self.settings)
        self.settings_patch.start()
        self.addCleanup(self.settings_patch.stop)

        self.airports = {
            code: Airport(
                iata=code,
                icao=f"K{code}",
                name=f"{code} Airport",
                latitude=40.0,
                longitude=-70.0,
                type="large_airport",
            )
            for code in ("DEL", "HYD", "BOM", "MAA", "BLR", "JFK")
        }
        self.airport_patch = patch.object(
            airport_board,
            "get_airport",
            side_effect=lambda code: self.airports[code.upper()],
        )
        self.airport_patch.start()
        self.addCleanup(self.airport_patch.stop)
        self.timezone_patch = patch.object(
            airport_board,
            "airport_timezone",
            return_value="UTC",
        )
        self.timezone_patch.start()
        self.addCleanup(self.timezone_patch.stop)

        self.snapshots = {}
        self.provider_calls = []
        self.provider_behavior = None
        self.snapshot_patch = patch.object(
            airport_board,
            "_read_persistent_snapshot",
            side_effect=lambda code: (self.snapshots.get(code), None),
        )
        self.snapshot_patch.start()
        self.addCleanup(self.snapshot_patch.stop)
        self.save_patch = patch.object(
            airport_board,
            "save_cirium_snapshot",
            side_effect=self.save_snapshot,
        )
        self.save_patch.start()
        self.addCleanup(self.save_patch.stop)
        self.provider_patch = patch.object(
            airport_board,
            "get_airport_board",
            side_effect=self.get_provider_board,
        )
        self.provider_patch.start()
        self.addCleanup(self.provider_patch.stop)

        self.user = {"user_id": "operator-1", "role": "operator"}
        app = FastAPI()
        app.include_router(airport_board.router)
        app.dependency_overrides[get_current_user] = lambda: self.user
        self.app = app
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        airport_board._live_refreshes.clear()

    def save_snapshot(self, code, payload, **_kwargs):
        snapshot = {
            **payload,
            "snapshot_age_seconds": 0,
            "cache_timestamp": datetime.now(timezone.utc).isoformat(),
            "source_metadata": {},
        }
        self.snapshots[code] = snapshot
        return snapshot

    def get_provider_board(self, code, *, on_request_reserved=None):
        if self.provider_behavior is not None:
            return self.provider_behavior(code, on_request_reserved)

        return self.default_provider_board(
            code,
            on_request_reserved=on_request_reserved,
        )

    def default_provider_board(self, code, *, on_request_reserved=None):
        quota = ApiQuota()
        decision = quota.reserve(
            "cirium",
            "flight_status",
            "arrival_airport",
            limit=self.settings.CIRIUM_REQUEST_BUDGET,
            mode="live",
            initial_used=self.settings.CIRIUM_INITIAL_USED,
            protected=True,
            on_reserved=on_request_reserved,
        )
        if not decision.allowed:
            return {
                "rows": [],
                "sources": [],
                "errors": [{
                    "code": "CIRIUM_BUDGET_EXHAUSTED",
                    "message": "Isolated global quota blocked this fixture request.",
                }],
                "data_mode": "live",
            }

        self.provider_calls.append(code)
        quota.finalize("cirium", "flight_status", decision.request_id)
        timestamp = datetime.now(timezone.utc).isoformat()
        return {
            "rows": [{
                "flight_id": f"{code}-flight-1",
                "direction": "departure",
                "source_id": f"{code}-source",
                "operational_data": {"flight_number": "AI101"},
            }],
            "sources": [{
                "source_id": f"{code}-source",
                "provider": "cirium",
                "data_type": "live",
                "retrieved_at": timestamp,
            }],
            "errors": [],
            "data_mode": "live",
        }

    def refresh(self, airport="DEL", *, force=True):
        return self.client.post(
            f"/api/airport-board/{airport}/refresh",
            params={"force": str(force).lower()},
        )

    def rate_rows(self):
        path = self.quota_dir / "cirium_refresh_rate_limit.db"
        if not path.exists():
            return []
        with closing(sqlite3.connect(path)) as connection:
            return connection.execute(
                """
                SELECT user_id, initiated_at, outcome
                FROM cirium_refresh_initiations
                ORDER BY initiated_at
                """
            ).fetchall()

    def test_unauthenticated_refresh_is_rejected(self):
        self.app.dependency_overrides.pop(get_current_user)

        response = self.refresh()

        self.assertEqual(response.status_code, 401)
        self.assertEqual(self.provider_calls, [])

    def test_ordinary_user_refreshes_and_authenticated_admin_remains_allowed(self):
        ordinary = self.refresh()
        self.assertEqual(ordinary.status_code, 200, ordinary.text)
        self.assertEqual(ordinary.json()["refresh_outcome"], "updated")
        self.assertEqual(self.provider_calls, ["DEL"])
        self.assertEqual(self.rate_rows()[0][0], "operator-1")

        self.user = {"user_id": "admin-1", "role": "admin"}
        self.snapshots["HYD"] = _snapshot("HYD")
        admin = self.refresh("HYD", force=True)
        self.assertEqual(admin.status_code, 200, admin.text)
        self.assertEqual(admin.json()["refresh_outcome"], "updated")
        self.assertEqual(self.provider_calls, ["DEL", "HYD"])

    def test_admin_can_refresh_more_than_the_ordinary_user_limit(self):
        self.user = {"user_id": "admin-1", "role": "admin"}
        with patch.dict(os.environ, {"CIRIUM_REFRESH_USER_LIMIT": "3"}), \
             patch.object(airport_board.logger, "info") as audit_log:
            responses = [
                self.refresh(code)
                for code in ("DEL", "HYD", "BOM", "MAA")
            ]

        self.assertEqual([item.status_code for item in responses], [200] * 4)
        self.assertEqual(
            [item.json()["refresh_outcome"] for item in responses],
            ["updated"] * 4,
        )
        self.assertEqual(self.provider_calls, ["DEL", "HYD", "BOM", "MAA"])
        self.assertEqual(self.rate_rows(), [])
        self.assertTrue(any(
            call.args[:2] == ("Airport-board refresh request user_id=%s airport=%s outcome=%s", "admin-1")
            for call in audit_log.call_args_list
        ))

    def test_fresh_snapshot_force_parameter_does_not_bypass_ttl_or_use_allowance(self):
        self.snapshots["DEL"] = _snapshot("DEL")

        first = self.refresh("DEL", force=True)
        second = self.refresh("DEL", force=True)

        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(first.json()["snapshot_status"], "FRESH_CACHED")
        self.assertEqual(second.json()["refresh_outcome"], "cached_fresh")
        self.assertEqual(self.provider_calls, [])
        self.assertFalse(
            (self.quota_dir / "cirium_refresh_rate_limit.db").exists()
        )

    def test_per_user_limit_counts_actual_refreshes_and_preserves_saved_snapshot(self):
        with patch.dict(os.environ, {"CIRIUM_REFRESH_USER_LIMIT": "3"}):
            responses = []
            for airport in ("DEL", "HYD", "BOM"):
                responses.append(self.refresh(airport))

            self.snapshots.clear()
            limited = self.refresh("MAA")

        self.assertEqual([item.status_code for item in responses], [200, 200, 200])
        self.assertEqual(len(self.provider_calls), 3)
        self.assertEqual(limited.status_code, 200, limited.text)
        self.assertEqual(limited.json()["refresh_outcome"], "blocked")
        self.assertEqual(limited.json()["quota_status"], "rate_limited")
        self.assertEqual(limited.json()["errors"][0]["code"], "CIRIUM_USER_RATE_LIMITED")
        self.assertGreaterEqual(
            limited.json()["errors"][0]["retry_after_seconds"],
            1,
        )
        self.assertEqual(len(self.rate_rows()), 3)

    def test_global_quota_is_shared_across_different_users(self):
        self.settings.CIRIUM_REQUEST_BUDGET = 1
        first = self.refresh("DEL")
        self.user = {"user_id": "operator-2", "role": "operator"}
        second = self.refresh("HYD")

        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.json()["refresh_outcome"], "updated")
        self.assertEqual(second.status_code, 200)
        self.assertEqual(second.json()["quota_status"], "exhausted")
        self.assertEqual(second.json()["errors"][0]["code"], "CIRIUM_BUDGET_EXHAUSTED")
        self.assertEqual(self.provider_calls, ["DEL"])
        self.assertEqual(len(self.rate_rows()), 1)

    def test_provider_failure_keeps_stale_snapshot_and_records_failed_attempt(self):
        stale = _snapshot("DEL", age_seconds=600)
        self.snapshots["DEL"] = stale

        def failed_provider(code, on_request_reserved):
            quota = ApiQuota()
            decision = quota.reserve(
                "cirium",
                "flight_status",
                "arrival_airport",
                limit=self.settings.CIRIUM_REQUEST_BUDGET,
                mode="live",
                protected=True,
                on_reserved=on_request_reserved,
            )
            self.provider_calls.append(code)
            quota.finalize("cirium", "flight_status", decision.request_id)
            return {
                "rows": [],
                "sources": [],
                "errors": [{"code": "CIRIUM_HTTP_503", "message": "Fixture unavailable"}],
                "data_mode": "live",
            }

        self.provider_behavior = failed_provider
        response = self.refresh("DEL")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["snapshot_status"], "STALE_CACHED")
        self.assertTrue(response.json()["stale"])
        self.assertEqual(response.json()["rows"], stale["rows"])
        self.assertEqual(response.json()["errors"][0]["code"], "CIRIUM_HTTP_503")
        self.assertEqual(self.rate_rows()[0][2], "failed")

    def test_ownership_loss_blocks_subsequent_provider_request(self):
        stale = _snapshot("DEL", age_seconds=600)
        self.snapshots["DEL"] = stale
        calls = []

        def lose_owner_between_directions(code, callback):
            callback()
            calls.append("arrival")
            limiter_path = self.quota_dir / "cirium_refresh_rate_limit.db"
            with closing(sqlite3.connect(limiter_path)) as connection, connection:
                connection.execute(
                    """
                    UPDATE cirium_airport_refresh_ownership
                    SET owner_token = 'new-owner'
                    WHERE airport_code = ?
                    """,
                    (code,),
                )
            try:
                callback()
            except RefreshRateLimitUnavailable:
                return {
                    "rows": [],
                    "sources": [],
                    "errors": [{
                        "code": "CIRIUM_RATE_LIMIT_UNAVAILABLE",
                        "message": "Refresh ownership was lost.",
                    }],
                    "data_mode": "live",
                }
            calls.append("departure")
            self.fail("A lost owner initiated the departure request.")

        self.provider_behavior = lose_owner_between_directions
        response = self.refresh("DEL")

        self.assertEqual(calls, ["arrival"])
        self.assertEqual(response.json()["snapshot_status"], "STALE_CACHED")
        self.assertEqual(response.json()["rows"], stale["rows"])
        self.assertNotEqual(self.snapshots["DEL"]["rows"], [])

    def test_ownership_loss_before_snapshot_persistence_preserves_snapshot(self):
        stale = _snapshot("DEL", age_seconds=600)
        self.snapshots["DEL"] = stale

        def lose_owner_before_return(code, callback):
            callback()
            self.provider_calls.append(code)
            limiter_path = self.quota_dir / "cirium_refresh_rate_limit.db"
            with closing(sqlite3.connect(limiter_path)) as connection, connection:
                connection.execute(
                    """
                    UPDATE cirium_airport_refresh_ownership
                    SET owner_token = 'new-owner'
                    WHERE airport_code = ?
                    """,
                    (code,),
                )
            return {
                "rows": [{"flight_id": "new-result"}],
                "sources": [],
                "errors": [],
                "data_mode": "live",
            }

        self.provider_behavior = lose_owner_before_return
        response = self.refresh("DEL")

        self.assertEqual(self.provider_calls, ["DEL"])
        self.assertEqual(response.json()["snapshot_status"], "STALE_CACHED")
        self.assertEqual(
            response.json()["errors"][0]["code"],
            "CIRIUM_REFRESH_OWNERSHIP_LOST",
        )
        self.assertEqual(response.json()["rows"], stale["rows"])
        airport_board.save_cirium_snapshot.assert_not_called()

    def test_ownership_cleanup_failure_preserves_completed_refresh(self):
        with patch.object(
            CiriumRefreshRateLimiter,
            "_release_airport_refresh",
            side_effect=RefreshRateLimitUnavailable("cleanup fixture failure"),
        ):
            response = self.refresh("DEL")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["refresh_outcome"], "updated")
        self.assertEqual(self.provider_calls, ["DEL"])
        with closing(sqlite3.connect(self.quota_dir / "cirium_refresh_rate_limit.db")) as connection:
            row = connection.execute(
                """
                SELECT owner_token FROM cirium_airport_refresh_ownership
                WHERE airport_code = 'DEL'
                """
            ).fetchone()
        self.assertIsNotNone(row)

    def test_ownership_cleanup_failure_does_not_mask_provider_exception(self):
        def fail_provider(_code, _callback):
            raise RuntimeError("original provider fixture failure")

        self.provider_behavior = fail_provider
        with patch.object(
            CiriumRefreshRateLimiter,
            "_release_airport_refresh",
            side_effect=RefreshRateLimitUnavailable("cleanup fixture failure"),
        ):
            with self.assertRaisesRegex(
                RuntimeError,
                "original provider fixture failure",
            ):
                self.refresh("DEL")

    def test_concurrent_same_airport_requests_share_one_provider_initiation(self):
        entered_provider = threading.Event()
        release_provider = threading.Event()

        def delayed_provider(code, callback):
            entered_provider.set()
            if not release_provider.wait(timeout=5):
                raise TimeoutError("Mock provider was not released.")
            return self.default_provider_board(
                code,
                on_request_reserved=callback,
            )

        self.provider_behavior = delayed_provider

        with ThreadPoolExecutor(max_workers=2) as executor:
            first = executor.submit(self.refresh, "DEL")
            self.assertTrue(entered_provider.wait(timeout=3))
            second = executor.submit(self.refresh, "DEL")
            release_provider.set()
            responses = [first.result(timeout=5), second.result(timeout=5)]

        self.assertEqual([item.status_code for item in responses], [200, 200])
        self.assertEqual(self.provider_calls, ["DEL"])
        self.assertEqual(len(self.rate_rows()), 1)
        self.assertIn(
            "coalesced",
            {item.json()["refresh_outcome"] for item in responses},
        )

    def test_limiter_database_failure_preserves_snapshot_and_blocks_provider(self):
        self.snapshots["DEL"] = _snapshot("DEL", age_seconds=600)
        missing_path = self.quota_dir / "missing" / "rate-limit.db"
        with patch.object(
            airport_board,
            "CiriumRefreshRateLimiter",
            return_value=CiriumRefreshRateLimiter(missing_path),
        ):
            response = self.refresh("DEL")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["snapshot_status"], "STALE_CACHED")
        self.assertEqual(
            response.json()["errors"][0]["code"],
            "CIRIUM_REFRESH_COORDINATION_UNAVAILABLE",
        )
        self.assertEqual(self.provider_calls, [])

    def test_snapshot_is_rechecked_after_refresh_ownership_is_acquired(self):
        self.snapshots["DEL"] = _snapshot("DEL", age_seconds=600)
        limiter_class = airport_board.CiriumRefreshRateLimiter
        original_acquire = limiter_class.acquire_airport_refresh

        def acquire_then_publish_snapshot(limiter, *args, **kwargs):
            decision = original_acquire(limiter, *args, **kwargs)
            self.snapshots["DEL"] = _snapshot("DEL")
            return decision

        with patch.object(
            limiter_class,
            "acquire_airport_refresh",
            new=acquire_then_publish_snapshot,
        ):
            response = self.refresh("DEL", force=False)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["snapshot_status"], "FRESH_CACHED")
        self.assertEqual(response.json()["refresh_outcome"], "cached_fresh")
        self.assertEqual(self.provider_calls, [])
        self.assertEqual(self.rate_rows(), [])

    def test_long_running_refresh_heartbeat_prevents_lease_takeover(self):
        now = [1000.0]
        limiter_path = self.quota_dir / "cirium_refresh_rate_limit.db"
        limiter = CiriumRefreshRateLimiter(limiter_path, clock=lambda: now[0])
        renewed = threading.Event()
        original_renew = limiter._renew_airport_refresh

        def observe_renew(*args):
            original_renew(*args)
            renewed.set()

        limiter._renew_airport_refresh = observe_renew
        limiter_class = airport_board.CiriumRefreshRateLimiter
        original_acquire = limiter_class.acquire_airport_refresh

        def acquire_with_fast_test_heartbeat(owner, *args, **kwargs):
            kwargs["heartbeat_interval_seconds"] = 0.01
            return original_acquire(owner, *args, **kwargs)

        def delayed_provider(code, callback):
            callback()
            renewed.clear()
            now[0] += 100
            if not renewed.wait(timeout=2):
                raise TimeoutError("Refresh ownership heartbeat was not observed.")
            now[0] += 21
            airport_board._live_refreshes.clear()
            competing = self.refresh(code)
            self.assertEqual(
                competing.json()["refresh_outcome"],
                "refresh_in_progress",
            )
            return self.default_provider_board(
                code,
                on_request_reserved=callback,
            )

        self.provider_behavior = delayed_provider
        with patch.object(
            airport_board,
            "CiriumRefreshRateLimiter",
            return_value=limiter,
        ), patch.object(
            limiter_class,
            "acquire_airport_refresh",
            new=acquire_with_fast_test_heartbeat,
        ):
            response = self.refresh("DEL")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["refresh_outcome"], "updated")
        self.assertEqual(self.provider_calls, ["DEL"])
        self.assertEqual(len(self.rate_rows()), 1)

    def test_cross_worker_ownership_covers_arrival_departure_gap_and_admin_force(self):
        self.settings.CIRIUM_BASE_URL = "https://api.sky.cirium.com/v1"
        self.settings.CIRIUM_TIMEOUT_SECONDS = 30
        self.settings.REQUEST_TIMEOUT_SECONDS = 30
        calls = []
        nested_responses = []
        gap_entered = [False]

        class Response:
            status_code = 200
            headers = {}

            def raise_for_status(self):
                return None

            def json(self):
                return {"flightStatuses": [], "appendix": {}}

        class Client:
            def __init__(self, **_kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return None

            def get(self, url, **_kwargs):
                direction = "arrival" if "/arrival-airport/" in url else "departure"
                calls.append(direction)
                return Response()

        original_finalize = ApiQuota.finalize

        def refresh_during_gap(quota, provider, category, request_id, *, cooldown_seconds=None):
            result = original_finalize(
                quota,
                provider,
                category,
                request_id,
                cooldown_seconds=cooldown_seconds,
            )
            if calls and calls[-1] == "arrival" and not gap_entered[0]:
                gap_entered[0] = True
                airport_board._live_refreshes.clear()
                nested_responses.append(
                    airport_board.refresh_board(
                        "DEL",
                        force=True,
                        current_user={"user_id": "admin-1", "role": "admin"},
                    )
                )
            return result

        with (
            patch.object(airport_board, "get_airport_board", cirium_tool.get_airport_board),
            patch.object(cirium_tool, "settings", self.settings),
            patch.object(cirium_tool, "is_cirium_configured", return_value=True),
            patch.object(cirium_tool, "get_cirium_headers", return_value={"Authorization": "mock"}),
            patch.object(
                cirium_tool,
                "get_airport",
                side_effect=lambda code: self.airports[code.upper()],
            ),
            patch.object(cirium_tool, "airport_timezone", return_value="UTC"),
            patch.object(cirium_tool.httpx, "Client", Client),
            patch.object(ApiQuota, "finalize", refresh_during_gap),
        ):
            result = airport_board.refresh_board(
                "DEL",
                force=True,
                current_user={"user_id": "operator-1", "role": "operator"},
            )

        self.assertTrue(gap_entered[0])
        self.assertEqual(result["refresh_outcome"], "updated")
        self.assertEqual(len(nested_responses), 1)
        self.assertEqual(
            nested_responses[0]["refresh_outcome"],
            "refresh_in_progress",
        )
        self.assertEqual(
            nested_responses[0]["errors"][0]["code"],
            "CIRIUM_REFRESH_IN_PROGRESS",
        )
        self.assertEqual(calls, ["arrival", "departure"])
        self.assertEqual(len(self.rate_rows()), 1)


if __name__ == "__main__":
    unittest.main()
