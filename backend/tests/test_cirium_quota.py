"""Offline provider integration tests. No real HTTP or production DB access."""
import hashlib
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import httpx
from app.research_agent.tools import cirium_tool as tool
from app.research_agent.tools import api_quota as quota_module
from app.research_agent.tools.api_quota import ApiQuota


class CiriumQuotaTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / 'quota.db'
        self.quota = ApiQuota(self.path)
        self.config = SimpleNamespace(CIRIUM_ENABLED=True,
            CIRIUM_BASE_URL='https://api.sky.cirium.com', CIRIUM_TIMEOUT_SECONDS=30,
            CIRIUM_REQUEST_BUDGET=10, CIRIUM_INITIAL_USED=0, CIRIUM_COOLDOWN_SECONDS=300,
            CIRIUM_VERIFIED_SUBSCRIPTION_ID=None, CIRIUM_VERIFIED_INITIAL_USED=None)
        def start(target, **kwargs):
            p = patch.object(tool, target, **kwargs)
            self.addCleanup(p.stop)
            return p.start()
        start('settings', new=self.config)
        start('is_cirium_configured', return_value=True)
        start('get_cirium_headers', return_value={'Authorization':'fixture-only'})
        self.factory = start('ApiQuota', side_effect=lambda: ApiQuota(self.path))
        self.scoped_quotas = {}

        def scoped_factory(subscription_id, *, verified_initial_used):
            if type(verified_initial_used) is not int or verified_initial_used < 0:
                raise ValueError('Verified initial Cirium usage required')
            self.scoped_quotas.setdefault(
                subscription_id,
                ApiQuota(self.path, verified_subscription_id=subscription_id),
            )
            return self.scoped_quotas[subscription_id]

        scoped_factory_patch = patch.object(
            self.factory,
            'for_verified_subscription',
            side_effect=scoped_factory,
            create=True,
        )
        self.addCleanup(scoped_factory_patch.stop)
        self.scoped_factory = scoped_factory_patch.start()
        p = patch.object(tool.httpx, 'Client')
        self.addCleanup(p.stop)
        self.client = p.start()
        self.get = self.client.return_value.__enter__.return_value.get
        self.get.side_effect = lambda *a, **k: self.response(200)

    @staticmethod
    def response(status, headers=None):
        return httpx.Response(status, headers=headers, json={'flightStatuses': []},
                              request=httpx.Request('GET', 'https://example.invalid'))

    def lookup(self, mode='live'):
        return tool.get_cirium_flights('DEL', ['AI101'], [], mode=mode)

    def usage(self):
        return self.quota.usage('cirium', 'flight_status')

    def assert_code(self, result, code):
        self.assertIn(code, [error.code for error in result.errors])

    def test_01_synthetic(self):
        self.lookup('synthetic'); self.factory.assert_not_called(); self.client.assert_not_called()
        self.assertEqual(self.usage()['used'], 0)

    def test_02_disabled(self):
        self.config.CIRIUM_ENABLED = False
        self.assert_code(self.lookup(), 'CIRIUM_DISABLED'); self.client.assert_not_called()

    def test_03_zero_budget(self):
        self.config.CIRIUM_REQUEST_BUDGET = 0
        self.assert_code(self.lookup(), 'CIRIUM_BUDGET_EXHAUSTED'); self.client.assert_not_called()

    def test_04_one_credit(self):
        self.config.CIRIUM_REQUEST_BUDGET = 1
        self.assert_code(self.lookup(), 'CIRIUM_BUDGET_EXHAUSTED')
        self.assertEqual(self.get.call_count, 1); self.assertEqual(self.usage()['used'], 1)

    def test_05_two_credits(self):
        self.config.CIRIUM_REQUEST_BUDGET = 2
        self.assertFalse(self.lookup().errors); self.assertEqual(self.get.call_count, 2)
        self.assertEqual(self.usage()['used'], 2)

    def test_06_persistence(self):
        self.config.CIRIUM_REQUEST_BUDGET = 2
        self.lookup(); self.assert_code(self.lookup(), 'CIRIUM_BUDGET_EXHAUSTED')
        self.assertEqual(self.get.call_count, 2)

    def test_07_initial_usage(self):
        self.config.CIRIUM_REQUEST_BUDGET = 10; self.config.CIRIUM_INITIAL_USED = 9
        self.lookup(); self.assertEqual(self.get.call_count, 1); self.assertEqual(self.usage()['used'], 10)

    def test_08_429(self):
        self.get.side_effect = None; self.get.return_value = self.response(429)
        self.assert_code(self.lookup(), 'CIRIUM_HTTP_429'); self.assertEqual(self.get.call_count, 1)
        self.assertGreater(self.usage()['cooldown_until'], time.time()+290)

    def test_09_active_cooldown(self):
        self.quota.cooldown('cirium','flight_status',seconds=300)
        self.assert_code(self.lookup(), 'CIRIUM_COOLDOWN'); self.get.assert_not_called()

    def test_10_retry_after(self):
        self.get.side_effect = None; self.get.return_value = self.response(429, {'Retry-After':'900'})
        self.lookup(); self.assertGreater(self.usage()['cooldown_until'], time.time()+890)

    def test_11_401(self):
        self.get.side_effect = None; self.get.return_value = self.response(401)
        self.assert_code(self.lookup(), 'CIRIUM_HTTP_401'); self.assertEqual(self.get.call_count, 1)

    def test_12_403(self):
        self.get.side_effect = None; self.get.return_value = self.response(403)
        self.assert_code(self.lookup(), 'CIRIUM_HTTP_403'); self.assertEqual(self.get.call_count, 1)

    def test_13_timeout(self):
        self.config.CIRIUM_REQUEST_BUDGET = 1; self.get.side_effect = httpx.ReadTimeout('fixture')
        self.assert_code(self.lookup(), 'CIRIUM_NETWORK_ERROR'); self.assertEqual(self.usage()['used'], 1)
        self.assertEqual(self.get.call_count, 1)

    def test_14_db_failure(self):
        self.factory.side_effect = sqlite3.OperationalError('fixture')
        self.assert_code(self.lookup(), 'CIRIUM_QUOTA_UNAVAILABLE'); self.client.assert_not_called()
        self.factory.side_effect = None; self.factory.return_value = self.quota
        with patch.object(self.quota,'reserve',side_effect=sqlite3.OperationalError('fixture')):
            self.assert_code(self.lookup(), 'CIRIUM_QUOTA_UNAVAILABLE'); self.get.assert_not_called()

    def test_15_endpoints(self):
        self.lookup(); self.assertEqual(self.usage()['endpoints'], {'arrival_airport':1,'departure_airport':1})

    def test_16_verified_account_scoped_quota_and_credential_rotation(self):
        account_a = ApiQuota(self.path, verified_subscription_id='subscription-a')
        account_b = ApiQuota(self.path, verified_subscription_id='subscription-b')
        decision = account_a.reserve(
            'cirium', 'flight_status', 'arrival_airport',
            limit=10, mode='live', protected=True,
        )

        self.assertTrue(decision.allowed)
        self.assertEqual(account_a.usage('cirium', 'flight_status')['used'], 1)
        self.assertIsNotNone(account_a.pending('cirium', 'flight_status'))
        self.assertEqual(account_b.usage('cirium', 'flight_status')['used'], 0)
        self.assertIsNone(account_b.pending('cirium', 'flight_status'))
        self.assertTrue(account_b.reserve(
            'cirium', 'flight_status', 'arrival_airport',
            limit=10, mode='live', protected=True,
        ).allowed)

        # A credential rotation retains the verified subscription scope.
        same_subscription = ApiQuota(self.path, verified_subscription_id='subscription-a')
        self.assertEqual(same_subscription.usage('cirium', 'flight_status')['used'], 1)
        self.assertEqual(
            same_subscription.pending('cirium', 'flight_status'),
            account_a.pending('cirium', 'flight_status'),
        )

    def test_17_legacy_quota_blocks_until_explicit_attribution(self):
        legacy = ApiQuota(self.path)
        legacy.reserve('cirium', 'flight_status', 'arrival_airport',
                       limit=100, mode='live', cost=37)
        legacy.reserve('cirium', 'flight_status', 'departure_airport',
                       limit=100, mode='live', cost=36, protected=True)
        legacy.cooldown('cirium', 'flight_status', seconds=300)
        legacy_pending = legacy.pending('cirium', 'flight_status')
        legacy_cooldown = legacy.usage('cirium', 'flight_status')['cooldown_until']

        unverified_account = ApiQuota(self.path, verified_subscription_id='subscription-b')
        blocked = unverified_account.reserve(
            'cirium', 'flight_status', 'arrival_airport',
            limit=100, mode='live', protected=True,
        )
        self.assertFalse(blocked.allowed)
        self.assertEqual(blocked.reason, 'unattributed_legacy')
        self.assertEqual(legacy.usage('cirium', 'flight_status')['used'], 73)
        self.assertEqual(legacy.pending('cirium', 'flight_status'), legacy_pending)
        self.assertEqual(
            legacy.usage('cirium', 'flight_status')['cooldown_until'],
            legacy_cooldown,
        )
        self.assertEqual(legacy.usage('cirium', 'flight_status')['endpoints'],
                         {'arrival_airport': 1, 'departure_airport': 1})
        self.assertEqual(
            legacy.endpoint_accounting('cirium', 'flight_status')['arrival_airport']['known_credits'],
            37,
        )
        self.assertEqual(
            legacy.endpoint_accounting('cirium', 'flight_status')['departure_airport']['known_credits'],
            36,
        )

        legacy.attribute_legacy_cirium('verified-subscription-a')
        attributed_account = ApiQuota(
            self.path, verified_subscription_id='verified-subscription-a',
        )
        self.assertEqual(attributed_account.usage('cirium', 'flight_status')['used'], 73)
        self.assertEqual(
            attributed_account.usage('cirium', 'flight_status')['cooldown_until'],
            legacy_cooldown,
        )
        self.assertEqual(
            attributed_account.pending('cirium', 'flight_status'), legacy_pending,
        )
        self.assertEqual(legacy.usage('cirium', 'flight_status')['used'], 0)
        default_account = legacy.reserve(
            'cirium', 'flight_status', 'arrival_airport',
            limit=100, mode='live', protected=True,
        )
        self.assertFalse(default_account.allowed)
        self.assertEqual(default_account.reason, 'unverified_account')

        new_account = ApiQuota(self.path, verified_subscription_id='subscription-b')
        self.assertTrue(new_account.reserve(
            'cirium', 'flight_status', 'arrival_airport',
            limit=100, mode='live', protected=True,
        ).allowed)
        self.assertEqual(
            attributed_account.reserve(
                'cirium', 'flight_status', 'arrival_airport',
                limit=100, mode='live', protected=True,
            ).reason,
            'pending_request',
        )

    def test_18_failed_legacy_attribution_preserves_both_scopes(self):
        legacy = ApiQuota(self.path)
        verified = ApiQuota(
            self.path, verified_subscription_id='subscription-a',
        )
        verified.reserve(
            'cirium', 'flight_status', 'arrival_airport',
            limit=10, mode='live',
        )
        pending = 'legacy-pending-request'
        db = sqlite3.connect(self.path)
        try:
            with db:
                db.execute(
                    "INSERT INTO quota(provider, category, used) VALUES('cirium', 'flight_status', 1)",
                )
                db.execute(
                    "INSERT INTO endpoint_usage(provider, category, endpoint, attempts, credits) "
                    "VALUES('cirium', 'flight_status', 'arrival_airport', 1, 1)",
                )
                db.execute(
                    "INSERT INTO pending_request(provider, category, request_id) "
                    "VALUES('cirium', 'flight_status', ?)",
                    (pending,),
                )
        finally:
            db.close()

        with self.assertRaises(sqlite3.IntegrityError):
            legacy.attribute_legacy_cirium('subscription-a')

        self.assertEqual(legacy.usage('cirium', 'flight_status')['used'], 1)
        self.assertEqual(legacy.pending('cirium', 'flight_status'), pending)
        self.assertEqual(verified.usage('cirium', 'flight_status')['used'], 1)

    def test_19_verified_ledgers_persist_and_leave_legacy_database_unchanged(self):
        legacy = self.quota
        legacy.reserve('cirium', 'flight_status', 'arrival_airport',
                       limit=100, mode='live', cost=37)
        legacy.reserve('cirium', 'flight_status', 'departure_airport',
                       limit=100, mode='live', cost=36, protected=True)
        legacy.cooldown('cirium', 'flight_status', seconds=300)
        legacy_pending = legacy.pending('cirium', 'flight_status')
        legacy_cooldown = legacy.usage('cirium', 'flight_status')['cooldown_until']
        original_digest = hashlib.sha256(self.path.read_bytes()).hexdigest()

        with patch.object(quota_module, 'DB_PATH', self.path):
            account_a = ApiQuota.for_verified_subscription(
                'verified-subscription-a', verified_initial_used=5,
            )
            account_b = ApiQuota.for_verified_subscription(
                'verified-subscription-b', verified_initial_used=1,
            )
            self.assertNotEqual(account_a.path, account_b.path)
            self.assertTrue(account_a.path.is_file())
            self.assertTrue(account_b.path.is_file())

            first = account_a.reserve(
                'cirium', 'flight_status', 'arrival_airport',
                limit=20, mode='live', initial_used=5, protected=True,
            )
            self.assertTrue(first.allowed)
            self.assertEqual(account_a.usage('cirium', 'flight_status')['used'], 6)

            rotation = ApiQuota.for_verified_subscription(
                'verified-subscription-a', verified_initial_used=5,
            )
            self.assertEqual(rotation.path, account_a.path)
            self.assertEqual(rotation.usage('cirium', 'flight_status')['used'], 6)
            self.assertEqual(
                rotation.pending('cirium', 'flight_status'), first.request_id,
            )
            self.assertEqual(
                rotation.reserve(
                    'cirium', 'flight_status', 'arrival_airport',
                    limit=20, mode='live', initial_used=5, protected=True,
                ).reason,
                'pending_request',
            )
            rotation.finalize('cirium', 'flight_status', first.request_id)
            rotation.cooldown('cirium', 'flight_status', seconds=300)
            self.assertEqual(
                rotation.reserve(
                    'cirium', 'flight_status', 'arrival_airport',
                    limit=20, mode='live', initial_used=5,
                ).reason,
                'cooldown',
            )

            independent = account_b.reserve(
                'cirium', 'flight_status', 'arrival_airport',
                limit=20, mode='live', initial_used=1,
            )
            self.assertTrue(independent.allowed)
            self.assertEqual(account_b.usage('cirium', 'flight_status')['used'], 2)

            switched_back = ApiQuota.for_verified_subscription(
                'verified-subscription-a', verified_initial_used=5,
            )
            self.assertEqual(switched_back.usage('cirium', 'flight_status')['used'], 6)
            self.assertGreater(
                switched_back.usage('cirium', 'flight_status')['cooldown_until'],
                time.time(),
            )

        self.assertEqual(
            hashlib.sha256(self.path.read_bytes()).hexdigest(), original_digest,
        )
        self.assertEqual(legacy.usage('cirium', 'flight_status')['used'], 73)
        self.assertEqual(legacy.pending('cirium', 'flight_status'), legacy_pending)
        self.assertEqual(
            legacy.usage('cirium', 'flight_status')['cooldown_until'],
            legacy_cooldown,
        )

    def test_20_verified_ledger_requires_explicit_initial_usage(self):
        with patch.object(quota_module, 'DB_PATH', self.path):
            with self.assertRaises(ValueError):
                ApiQuota.for_verified_subscription(
                    'verified-subscription', verified_initial_used=None,
                )

    def test_21_live_tool_uses_verified_subscription_ledger(self):
        self.config.CIRIUM_VERIFIED_SUBSCRIPTION_ID = 'verified-subscription'
        self.config.CIRIUM_VERIFIED_INITIAL_USED = 3

        result = self.lookup()

        self.assertFalse(result.errors)
        self.scoped_factory.assert_called_once_with(
            'verified-subscription', verified_initial_used=3,
        )
        self.factory.assert_not_called()
        self.assertEqual(
            self.scoped_quotas['verified-subscription'].usage(
                'cirium', 'flight_status',
            )['used'],
            5,
        )
        self.assertEqual(self.quota.usage('cirium', 'flight_status')['used'], 0)

    def test_22_live_tool_blocks_verified_ledger_without_initial_usage(self):
        self.config.CIRIUM_VERIFIED_SUBSCRIPTION_ID = 'verified-subscription'
        self.config.CIRIUM_VERIFIED_INITIAL_USED = None
        self.scoped_factory.side_effect = ApiQuota.for_verified_subscription

        self.assert_code(self.lookup(), 'CIRIUM_QUOTA_UNAVAILABLE')
        self.get.assert_not_called()

if __name__ == '__main__':
    unittest.main()
