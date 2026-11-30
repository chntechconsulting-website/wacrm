"""Phase 2 tenancy migration tests.

Covers:
- dry-run is read-only;
- nullable tenant_id columns and CHN backfill;
- idempotent re-apply and partial-apply repair;
- zero-NULL, allowed-tenant and parent/child verification;
- schema-drift and foreign-tenant safety guards;
- non-destructive and destructive rollback;
- platform plan/subscription base tables with no fabricated pricing.

Uses a temporary SQLite file only. No live CRM database is read or written.

Run from the repository root:
    backend\\venv\\Scripts\\python.exe -m unittest ^
        backend.tests.test_phase2_tenancy_migration -v
"""

import os
import shutil
import sys
import tempfile
import unittest
import warnings

warnings.filterwarnings("ignore", category=DeprecationWarning)

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker

BACKEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

import models  # noqa: F401 - registers every model on Base.metadata
from database import Base
from migrations.phase2_tenancy import (
    CHN_TENANT_ID,
    MIGRATION_KEY,
    TENANT_COLUMN,
    TENANT_COMPOSITE_INDEXES,
    TENANT_OWNED_TABLES,
    MigrationError,
    apply_migration,
    build_plan,
    rollback_migration,
    verify_migration,
)
from models.activity import LeadActivity
from models.lead import Lead
from models.platform import (
    PlatformCompany,
    PlatformPlan,
    PlatformSubscription,
)
from models.role import Role, RolePermission
from models.user import User

META_TABLE_DDL = (
    "CREATE TABLE meta_connections ("
    "id INTEGER PRIMARY KEY, connected_by_user_id INTEGER, created_at DATETIME)",
    "CREATE TABLE meta_import_jobs ("
    "id INTEGER PRIMARY KEY, created_by INTEGER, created_at DATETIME)",
    "CREATE TABLE meta_lead_events ("
    "id INTEGER PRIMARY KEY, lead_id INTEGER, leadgen_id VARCHAR(100), "
    "status VARCHAR(30))",
    "CREATE TABLE meta_lead_forms ("
    "id INTEGER PRIMARY KEY, form_id VARCHAR(100), page_id VARCHAR(100))",
    "CREATE TABLE wacrm_schema_migrations ("
    "migration_key VARCHAR(191) NOT NULL PRIMARY KEY, "
    "applied_at DATETIME NOT NULL)",
)


class Phase2TenancyMigrationTests(unittest.TestCase):
    def setUp(self):
        # Existing models use datetime.utcnow(); unittest resets warning
        # filters, so silence that pre-existing Python 3.14 noise here.
        warnings.simplefilter("ignore", DeprecationWarning)
        self.temp_dir = tempfile.mkdtemp(prefix="phase2_tenancy_")
        self.db_path = os.path.join(self.temp_dir, "test.db")
        self.engine = create_engine(
            f"sqlite:///{self.db_path}",
            connect_args={"check_same_thread": False},
        )
        Base.metadata.create_all(bind=self.engine)
        with self.engine.begin() as connection:
            for statement in META_TABLE_DDL:
                connection.execute(text(statement))

        self.Session = sessionmaker(bind=self.engine, autoflush=False)
        self.company_id = None
        self.lead_id = None
        self.activity_id = None
        self._seed()
        self._emulate_legacy_schema()

    def _emulate_legacy_schema(self):
        """Remove ORM-declared tenant columns after seeding.

        The Phase 3 models now declare ``tenant_id`` through ``TenantMixin``,
        so ``create_all`` would build a post-migration schema. Phase 2 tests
        must exercise the real legacy boundary: a populated database that has
        every CRM table but no ``tenant_id`` column yet. Seeding happens
        first, then the columns/indexes are removed to recreate that state.
        """
        inspector = inspect(self.engine)
        with self.engine.begin() as connection:
            for table in TENANT_OWNED_TABLES:
                columns = [
                    column["name"]
                    for column in inspector.get_columns(table)
                ]
                if TENANT_COLUMN not in columns:
                    continue
                for index in inspector.get_indexes(table):
                    if TENANT_COLUMN in (index.get("column_names") or []):
                        connection.execute(
                            text(f'DROP INDEX IF EXISTS "{index["name"]}"')
                        )
                unique_on_tenant = any(
                    TENANT_COLUMN in (unique.get("column_names") or [])
                    for unique in inspector.get_unique_constraints(table)
                )
                if unique_on_tenant:
                    # SQLite backs a UNIQUE constraint with an implicit index
                    # that cannot be dropped, and it refuses DROP COLUMN while
                    # that constraint references the column. Rebuild the table
                    # so no constraint touches tenant_id, matching the real
                    # legacy schema where the column simply did not exist.
                    self._rebuild_without_tenant_column(
                        connection, table, columns
                    )
                else:
                    connection.execute(
                        text(
                            f'ALTER TABLE "{table}" '
                            f'DROP COLUMN "{TENANT_COLUMN}"'
                        )
                    )

    @staticmethod
    def _rebuild_without_tenant_column(connection, table, columns):
        """Recreate ``table`` without ``tenant_id`` via CREATE-TABLE-AS-SELECT.

        SQLite has no ``DROP CONSTRAINT``, so the only way to remove a UNIQUE
        constraint is to rebuild the table. This helper is used only by the
        legacy-schema emulation, where losing secondary constraints is fine.
        """
        kept = [column for column in columns if column != TENANT_COLUMN]
        column_list = ", ".join(f'"{column}"' for column in kept)
        legacy_table = f"{table}__legacy"
        connection.execute(text(f'DROP TABLE IF EXISTS "{legacy_table}"'))
        connection.execute(
            text(
                f'CREATE TABLE "{legacy_table}" AS '
                f'SELECT {column_list} FROM "{table}"'
            )
        )
        connection.execute(text(f'DROP TABLE "{table}"'))
        connection.execute(
            text(f'ALTER TABLE "{legacy_table}" RENAME TO "{table}"')
        )

    def tearDown(self):
        self.engine.dispose()
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def _seed(self):
        with self.Session() as db:
            company = PlatformCompany(
                tenant_id=CHN_TENANT_ID,
                name="CHN Consulting",
                slug="chn",
                status="ACTIVE",
                is_active=True,
            )
            role = Role(
                name="ADMIN",
                display_name="Administrator",
                is_system=True,
                is_active=True,
            )
            user = User(
                username="phase2.admin",
                hashed_password="not-a-real-hash",
                role="ADMIN",
                department="ADMINISTRATION",
                is_active=True,
            )
            lead = Lead(
                name="Phase Two Lead",
                phone="9000000001",
                source="Manual",
                status="NEW",
            )
            db.add_all([company, role, user, lead])
            db.flush()

            activity = LeadActivity(
                lead_id=lead.id,
                activity_type="CREATED",
                description="Seed activity for tenancy tests",
            )
            permission = RolePermission(
                role_id=role.id,
                module="leads",
                has_access=True,
                can_view=True,
                can_create=True,
                view_scope="company",
            )
            db.add_all([activity, permission])
            db.commit()

            self.company_id = company.id
            self.lead_id = lead.id
            self.activity_id = activity.id

    def _table_names(self):
        return set(inspect(self.engine).get_table_names())

    def _columns(self, table):
        return {
            column["name"]: column
            for column in inspect(self.engine).get_columns(table)
        }

    def _index_columns(self, table):
        return {
            index["name"]: list(index.get("column_names") or [])
            for index in inspect(self.engine).get_indexes(table)
        }

    def _scalar(self, sql, params=None):
        with self.engine.connect() as connection:
            return connection.execute(text(sql), params or {}).scalar()

    def _execute(self, sql, params=None):
        with self.engine.begin() as connection:
            connection.execute(text(sql), params or {})

    def _count_rows(self):
        total = 0
        with self.engine.connect() as connection:
            for table in TENANT_OWNED_TABLES:
                total += int(
                    connection.execute(
                        text(f'SELECT COUNT(*) FROM "{table}"')
                    ).scalar()
                    or 0
                )
        return total

    def _assert_no_tenant_columns(self):
        for table in TENANT_OWNED_TABLES:
            self.assertNotIn(
                TENANT_COLUMN,
                self._columns(table),
                f"{table} unexpectedly has tenant_id",
            )

    # ------------------------------------------------------------------
    # Dry-run
    # ------------------------------------------------------------------
    def test_plan_is_read_only_and_reports_full_work(self):
        total_rows = self._count_rows()
        plan = build_plan(self.engine)

        self.assertEqual(len(plan.target_tables), len(TENANT_OWNED_TABLES))
        self.assertEqual(plan.missing_tables, [])
        self.assertEqual(plan.unexpected_tables, [])
        self.assertEqual(plan.columns_to_add, sorted(TENANT_OWNED_TABLES))
        self.assertEqual(
            len(plan.simple_indexes_to_create), len(TENANT_OWNED_TABLES)
        )
        self.assertEqual(
            len(plan.composite_indexes_to_create),
            sum(len(items) for items in TENANT_COMPOSITE_INDEXES.values()),
        )
        self.assertEqual(plan.rows_to_backfill, total_rows)
        self.assertFalse(plan.migration_applied)
        self.assertTrue(plan.registry.ready)

        # Read-only: no tenant column, index or migration key was created.
        self._assert_no_tenant_columns()
        self.assertFalse(plan.migration_applied)
        self.assertEqual(
            self._scalar(
                "SELECT COUNT(*) FROM wacrm_schema_migrations "
                "WHERE migration_key = :key",
                {"key": MIGRATION_KEY},
            ),
            0,
        )

    def test_plan_refuses_schema_drift_and_can_report_it(self):
        self._execute("CREATE TABLE rogue_crm_table (id INTEGER PRIMARY KEY)")

        with self.assertRaises(MigrationError):
            build_plan(self.engine)

        plan = build_plan(self.engine, allow_schema_drift=True)
        self.assertIn("rogue_crm_table", plan.unexpected_tables)
        self.assertNotIn(
            TENANT_COLUMN,
            self._columns("rogue_crm_table"),
        )

    # ------------------------------------------------------------------
    # Apply
    # ------------------------------------------------------------------
    def test_apply_adds_nullable_columns_backfills_and_records_key(self):
        total_rows = self._count_rows()
        result = apply_migration(self.engine)

        self.assertEqual(result.tables_processed, len(TENANT_OWNED_TABLES))
        self.assertEqual(result.columns_added, len(TENANT_OWNED_TABLES))
        self.assertEqual(result.simple_indexes_created, len(TENANT_OWNED_TABLES))
        self.assertEqual(
            result.composite_indexes_created,
            sum(len(items) for items in TENANT_COMPOSITE_INDEXES.values()),
        )
        self.assertEqual(result.rows_backfilled, total_rows)
        self.assertEqual(result.rows_before, total_rows)
        self.assertEqual(result.rows_after, total_rows)
        self.assertFalse(result.already_applied)

        for table in TENANT_OWNED_TABLES:
            column = self._columns(table)[TENANT_COLUMN]
            self.assertTrue(column["nullable"], f"{table}.tenant_id is NOT NULL")
            self.assertIn("VARCHAR(64)", str(column["type"]).upper())
            self.assertEqual(
                int(
                    self._scalar(
                        f'SELECT COUNT(*) FROM "{table}" '
                        f'WHERE "{TENANT_COLUMN}" IS NULL'
                    )
                ),
                0,
                f"{table} has NULL tenant_id rows",
            )

        self.assertEqual(
            self._scalar(
                "SELECT COUNT(*) FROM wacrm_schema_migrations "
                "WHERE migration_key = :key",
                {"key": MIGRATION_KEY},
            ),
            1,
        )
        verification = verify_migration(self.engine)
        self.assertTrue(verification.ok, verification.errors)
        self.assertEqual(verification.null_rows, 0)
        self.assertEqual(verification.mismatches, {})

        # Global tables and the new platform base tables keep their own shape.
        # platform_companies is the tenant registry and legitimately owns
        # tenant_id; it is not a tenant-owned CRM table.
        for table in (
            "wahrms_bundles",
            "wacrm_schema_migrations",
            "platform_plans",
            "platform_subscriptions",
            "superadmins",
        ):
            self.assertNotIn(TENANT_COLUMN, self._columns(table))
        self.assertIn(TENANT_COLUMN, self._columns("platform_companies"))

    def test_apply_is_idempotent(self):
        first = apply_migration(self.engine)
        second = apply_migration(self.engine)

        self.assertGreater(first.columns_added, 0)
        self.assertEqual(second.columns_added, 0)
        self.assertEqual(second.simple_indexes_created, 0)
        self.assertEqual(second.composite_indexes_created, 0)
        self.assertEqual(second.rows_backfilled, 0)
        self.assertTrue(second.already_applied)
        self.assertEqual(second.rows_before, second.rows_after)

        indexes = self._index_columns("leads")
        tenant_indexes = [
            name for name, columns in indexes.items() if TENANT_COLUMN in columns
        ]
        self.assertEqual(len(tenant_indexes), len(set(tenant_indexes)))
        self.assertTrue(verify_migration(self.engine).ok)

    def test_apply_repairs_null_rows(self):
        apply_migration(self.engine)
        self._execute(
            'UPDATE "leads" SET "tenant_id" = NULL WHERE "id" = :lead_id',
            {"lead_id": self.lead_id},
        )

        broken = verify_migration(self.engine)
        self.assertFalse(broken.ok)
        self.assertEqual(broken.null_rows, 1)

        repaired = apply_migration(self.engine)
        self.assertEqual(repaired.rows_backfilled, 1)
        self.assertTrue(verify_migration(self.engine).ok)

    def test_apply_refuses_non_chn_tenant_values(self):
        apply_migration(self.engine)
        self._execute(
            'UPDATE "lead_activities" SET "tenant_id" = :tenant '
            'WHERE "id" = :activity_id',
            {"tenant": "tnt_other", "activity_id": self.activity_id},
        )

        with self.assertRaises(MigrationError) as context:
            apply_migration(self.engine)
        self.assertIn("non-CHN", str(context.exception))

        verification = verify_migration(self.engine)
        self.assertFalse(verification.ok)
        self.assertTrue(
            any("tnt_other" in error for error in verification.errors)
        )

    # ------------------------------------------------------------------
    # Verification
    # ------------------------------------------------------------------
    def test_verify_detects_parent_child_mismatch(self):
        apply_migration(self.engine)
        self._execute(
            'UPDATE "lead_activities" SET "tenant_id" = :tenant '
            'WHERE "id" = :activity_id',
            {"tenant": "tnt_other", "activity_id": self.activity_id},
        )

        result = verify_migration(self.engine)
        self.assertFalse(result.ok)
        self.assertIn("lead_activities.lead_id -> leads.id", result.mismatches)
        self.assertEqual(
            result.mismatches["lead_activities.lead_id -> leads.id"], 1
        )

    def test_verify_detects_missing_index_and_reapply_repairs_it(self):
        apply_migration(self.engine)
        self._execute("DROP INDEX ix_leads_tenant_status")

        broken = verify_migration(self.engine)
        self.assertFalse(broken.ok)
        self.assertTrue(
            any("ix_leads_tenant_status" in error for error in broken.errors)
        )

        repaired = apply_migration(self.engine)
        self.assertEqual(repaired.columns_added, 0)
        self.assertEqual(repaired.composite_indexes_created, 1)
        self.assertTrue(verify_migration(self.engine).ok)

    def test_verify_requires_migration_key(self):
        apply_migration(self.engine)
        self._execute(
            "DELETE FROM wacrm_schema_migrations WHERE migration_key = :key",
            {"key": MIGRATION_KEY},
        )

        result = verify_migration(self.engine)
        self.assertFalse(result.ok)
        self.assertTrue(
            any("not recorded" in error for error in result.errors)
        )

    # ------------------------------------------------------------------
    # Rollback
    # ------------------------------------------------------------------
    def test_rollback_keeps_columns_and_data(self):
        apply_migration(self.engine)
        rows_before = self._count_rows()

        result = rollback_migration(self.engine)
        self.assertEqual(result.columns_dropped, 0)
        self.assertTrue(result.columns_retained)
        self.assertEqual(result.rows_before, result.rows_after)
        self.assertEqual(result.rows_after, rows_before)
        self.assertTrue(result.migration_key_removed)
        self.assertEqual(
            result.indexes_dropped,
            len(TENANT_OWNED_TABLES)
            + sum(len(items) for items in TENANT_COMPOSITE_INDEXES.values()),
        )

        # Columns and backfilled values remain; only indexes/key were removed.
        self.assertIn(TENANT_COLUMN, self._columns("leads"))
        self.assertEqual(
            self._scalar(
                'SELECT tenant_id FROM "leads" WHERE id = :lead_id',
                {"lead_id": self.lead_id},
            ),
            CHN_TENANT_ID,
        )
        self.assertEqual(self._count_rows(), rows_before)

    def test_rollback_drop_columns_is_guarded_and_removes_columns(self):
        apply_migration(self.engine)
        rows_before = self._count_rows()

        with self.assertRaises(MigrationError):
            rollback_migration(self.engine, drop_columns=True)

        result = rollback_migration(
            self.engine,
            drop_columns=True,
            confirm_destructive=True,
        )
        self.assertEqual(result.columns_dropped, len(TENANT_OWNED_TABLES))
        self.assertFalse(result.columns_retained)
        self.assertEqual(result.rows_before, result.rows_after)
        self.assertEqual(result.rows_after, rows_before)
        self._assert_no_tenant_columns()
        self.assertEqual(self._count_rows(), rows_before)

    def test_rollback_drop_columns_refuses_foreign_tenant(self):
        apply_migration(self.engine)
        self._execute(
            'UPDATE "lead_activities" SET "tenant_id" = :tenant '
            'WHERE "id" = :activity_id',
            {"tenant": "tnt_other", "activity_id": self.activity_id},
        )

        with self.assertRaises(MigrationError) as context:
            rollback_migration(
                self.engine,
                drop_columns=True,
                confirm_destructive=True,
            )
        self.assertIn("non-CHN", str(context.exception))
        self.assertIn(TENANT_COLUMN, self._columns("lead_activities"))

    def test_reapply_after_rollback(self):
        apply_migration(self.engine)
        rollback_migration(self.engine)

        result = apply_migration(self.engine)
        self.assertEqual(result.columns_added, 0)
        self.assertEqual(result.rows_backfilled, 0)
        self.assertEqual(result.simple_indexes_created, len(TENANT_OWNED_TABLES))
        self.assertTrue(verify_migration(self.engine).ok)

    # ------------------------------------------------------------------
    # Platform plan/subscription base tables
    # ------------------------------------------------------------------
    def test_platform_plan_and_subscription_tables_are_base_only(self):
        with self.Session() as db:
            self.assertEqual(db.query(PlatformPlan).count(), 0)
            self.assertEqual(db.query(PlatformSubscription).count(), 0)

            plan = PlatformPlan(
                code="test-plan",
                name="Test Plan",
                status="ACTIVE",
                billing_cycle="MONTHLY",
                currency="INR",
            )
            db.add(plan)
            db.flush()

            subscription = PlatformSubscription(
                company_id=self.company_id,
                plan_id=plan.id,
                subscription_number="SUB-TEST-0001",
                status="TRIAL",
                billing_cycle="MONTHLY",
                currency="INR",
            )
            db.add(subscription)
            db.commit()

            # No price, trial length, amount or subscription row is invented.
            self.assertIsNone(plan.base_price)
            self.assertIsNone(plan.per_user_price)
            self.assertIsNone(plan.trial_days)
            self.assertIsNone(subscription.amount)

            company = db.query(PlatformCompany).one()
            self.assertEqual(len(company.subscriptions), 1)
            self.assertEqual(company.subscriptions[0].subscription_number, "SUB-TEST-0001")
            self.assertEqual(plan.subscriptions[0].id, subscription.id)

        self.assertNotIn("platform_plans", TENANT_OWNED_TABLES)
        self.assertNotIn("platform_subscriptions", TENANT_OWNED_TABLES)


if __name__ == "__main__":
    unittest.main(verbosity=2)
