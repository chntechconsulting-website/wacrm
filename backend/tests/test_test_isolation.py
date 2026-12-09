"""Regression tests for disposable test-database isolation.

These guard the path that previously escaped: overview discovery imports test
modules as top-level modules, so backend/tests/__init__.py never runs. The
isolation bootstrap now lives in test_isolation.py and is loaded from config.py
before settings are read.
"""

import os
import unittest

from sqlalchemy.engine import make_url

from config import settings
from database import engine
from test_isolation import is_test_process, live_database_name


class TestDatabaseIsolation(unittest.TestCase):
    def test_test_process_is_detected(self):
        self.assertTrue(is_test_process())
        self.assertEqual(os.environ.get("WA_CRM_TESTING"), "1")

    def test_settings_and_engine_use_disposable_database(self):
        settings_db = make_url(settings.DATABASE_URL).database
        engine_db = make_url(str(engine.url)).database
        self.assertIsNotNone(settings_db)
        self.assertEqual(settings_db, engine_db)
        self.assertNotEqual(settings_db, live_database_name())
        if not os.environ.get("WA_CRM_TEST_DATABASE_URL"):
            self.assertTrue(settings_db.startswith("wa_crm_test_"), settings_db)
