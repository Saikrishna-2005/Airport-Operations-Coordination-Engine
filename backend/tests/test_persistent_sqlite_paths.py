import hashlib
import importlib
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing, contextmanager
from pathlib import Path
from unittest.mock import patch

from app.database import connection as connection_module
from app.database import airport_staff as staff_module
from app.research_agent.tools import api_quota as quota_module


@contextmanager
def configured_database_modules(database_path, quota_dir=None):
    previous = {
        name: os.environ.get(name)
        for name in ('AOCE_DB_PATH', 'AOCE_QUOTA_DIR')
    }
    os.environ['AOCE_DB_PATH'] = str(database_path)
    if quota_dir is None:
        os.environ.pop('AOCE_QUOTA_DIR', None)
    else:
        os.environ['AOCE_QUOTA_DIR'] = str(quota_dir)
    importlib.reload(connection_module)
    importlib.reload(staff_module)
    try:
        yield connection_module, staff_module
    finally:
        for name, value in previous.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        importlib.reload(connection_module)
        importlib.reload(staff_module)


class PersistentSQLitePathTests(unittest.TestCase):
    def test_default_quota_path_retains_local_filename_and_location(self):
        expected_default = (
            Path(quota_module.__file__).resolve().parents[2]
            / 'data' / 'api_quota.db'
        )
        self.assertEqual(quota_module.DB_PATH, expected_default)

        with tempfile.TemporaryDirectory() as temp_dir:
            local_path = Path(temp_dir) / 'data' / 'api_quota.db'
            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop('AOCE_QUOTA_DIR', None)
                with patch.object(quota_module, 'DB_PATH', local_path):
                    quota = quota_module.ApiQuota()
            self.assertEqual(quota.path, local_path)
            self.assertTrue(local_path.is_file())

    def test_configured_quota_paths_preserve_subscription_identity_and_pending(self):
        subscription_id = 'verified-subscription-fixture'
        digest = hashlib.sha256(subscription_id.encode('utf-8')).hexdigest()

        with tempfile.TemporaryDirectory() as temp_dir:
            quota_dir = Path(temp_dir).resolve()
            default_path = quota_dir / 'api_quota.db'
            subscription_path = quota_dir / f'api_quota_{digest}.db'

            default = quota_module.ApiQuota(default_path)
            default_result = default.reserve(
                'cirium', 'status', 'arrivals',
                limit=10, mode='live', protected=True,
            )
            other_id = 'another-subscription-fixture'
            other_digest = hashlib.sha256(other_id.encode('utf-8')).hexdigest()
            other_path = quota_dir / f'api_quota_{other_digest}.db'
            quota_module.ApiQuota(
                other_path, verified_subscription_id=other_id,
            )
            subscription = quota_module.ApiQuota(
                subscription_path,
                verified_subscription_id=subscription_id,
            )
            subscription_result = subscription.reserve(
                'cirium', 'status', 'departures',
                limit=10, mode='live', protected=True,
            )

            with patch.dict(os.environ, {'AOCE_QUOTA_DIR': str(quota_dir)}):
                default_after_restart = quota_module.ApiQuota()
                subscription_after_restart = (
                    quota_module.ApiQuota.for_verified_subscription(
                        subscription_id, verified_initial_used=0,
                    )
                )
                same_subscription = (
                    quota_module.ApiQuota.for_verified_subscription(
                        subscription_id, verified_initial_used=0,
                    )
                )
                other_subscription = (
                    quota_module.ApiQuota.for_verified_subscription(
                        other_id, verified_initial_used=0,
                    )
                )

            self.assertEqual(default_after_restart.path, default_path)
            self.assertEqual(subscription_after_restart.path, subscription_path)
            self.assertEqual(same_subscription.path, subscription_path)
            self.assertEqual(default_after_restart.pending('cirium', 'status'),
                             default_result.request_id)
            self.assertEqual(subscription_after_restart.pending('cirium', 'status'),
                             subscription_result.request_id)
            self.assertEqual(subscription_after_restart.usage(
                'cirium', 'status')['used'], 1)
            self.assertEqual(default_after_restart.usage(
                'cirium', 'status')['used'], 1)
            self.assertEqual(other_subscription.path, other_path)
            self.assertEqual(other_subscription.usage(
                'cirium', 'status')['used'], 0)

    def test_missing_or_incomplete_deployment_quota_ledger_fails_without_creation(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            quota_dir = Path(temp_dir) / 'persistent'
            quota_dir.mkdir()
            missing_path = quota_dir / 'api_quota.db'
            with patch.dict(os.environ, {'AOCE_QUOTA_DIR': str(quota_dir)}):
                with self.assertRaisesRegex(FileNotFoundError, 'Required quota database'):
                    quota_module.ApiQuota()
            self.assertFalse(missing_path.exists())

            incomplete_path = quota_dir / 'api_quota.db'
            with closing(sqlite3.connect(incomplete_path)) as db, db:
                db.execute(
                    'CREATE TABLE quota (provider TEXT, category TEXT, '
                    'used INTEGER NOT NULL DEFAULT 0, cooldown_until REAL NOT NULL DEFAULT 0)'
                )
            with patch.dict(os.environ, {'AOCE_QUOTA_DIR': str(quota_dir)}):
                with self.assertRaisesRegex(sqlite3.DatabaseError, 'incomplete'):
                    quota_module.ApiQuota()

    def test_absolute_operational_path_and_local_initialization_are_preserved(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            database_path = Path(temp_dir) / 'nested' / 'airport_operations.db'
            with configured_database_modules(database_path):
                self.assertEqual(connection_module.DATABASE_PATH, database_path)
                with closing(connection_module.get_db_connection()) as db, db:
                    db.execute('CREATE TABLE path_test (value TEXT)')
                    db.execute('INSERT INTO path_test VALUES (?)', ('persisted',))
            self.assertTrue(database_path.is_file())
            with closing(sqlite3.connect(database_path)) as db:
                self.assertEqual(db.execute(
                    'SELECT value FROM path_test'
                ).fetchone(), ('persisted',))

    def test_missing_persistent_operational_database_fails_before_creation(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            database_path = Path(temp_dir) / 'missing' / 'airport_operations.db'
            quota_dir = Path(temp_dir) / 'quota'
            with configured_database_modules(database_path, quota_dir):
                with self.assertRaisesRegex(
                    FileNotFoundError, 'Required operational database is missing'
                ):
                    connection_module.get_db_connection()
            self.assertFalse(database_path.exists())
            self.assertFalse(database_path.parent.exists())

    def test_staff_uses_configured_database_through_read_only_connection(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            database_path = Path(temp_dir) / 'airport_operations.db'
            with closing(sqlite3.connect(database_path)) as db, db:
                db.executescript(
                    '''
                    CREATE TABLE staff_members (
                        staff_id INTEGER, full_name TEXT, role TEXT,
                        employment_status TEXT
                    );
                    CREATE TABLE staff_airport_assignments (
                        staff_id INTEGER, airport_code TEXT, assignment_status TEXT
                    );
                    INSERT INTO staff_members VALUES (1, 'Fixture Staff', 'agent', 'active');
                    INSERT INTO staff_airport_assignments VALUES (1, 'HYD', 'active');
                    '''
                )

            with configured_database_modules(database_path):
                with patch.object(
                    staff_module.sqlite3, 'connect', wraps=sqlite3.connect
                ) as connect:
                    result = staff_module.get_airport_staff('HYD')
                self.assertEqual(result['total_staff'], 1)
                self.assertEqual(connect.call_args.args[0],
                                 database_path.as_uri() + '?mode=ro')
                self.assertTrue(connect.call_args.kwargs['uri'])

            with closing(sqlite3.connect(database_path)) as db:
                self.assertEqual(db.execute(
                    'SELECT COUNT(*) FROM staff_members'
                ).fetchone(), (1,))


if __name__ == '__main__':
    unittest.main()
