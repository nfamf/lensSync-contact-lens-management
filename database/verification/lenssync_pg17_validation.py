"""Disposable PostgreSQL 17.12 integration validation for V001 and V002.

Connections are pinned to the local loopback test service. This script never
reads DATABASE_URL/SUPABASE_DB_URL or any Supabase credential.
"""

from __future__ import annotations

import concurrent.futures
import os
import re
import uuid
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Callable

import psycopg


ROOT = Path(__file__).resolve().parents[2]
V001_SOURCE = ROOT / "database" / "migrations" / "V001__create_lenssync_schema.sql"
V002_SOURCE = ROOT / "database" / "migrations" / "V002__module1_account_auth_expand.sql"
MIGRATION = ROOT / "supabase" / "migrations" / "20261208131109_create_lenssync_schema.sql"
MIGRATION_V2 = ROOT / "supabase" / "migrations" / "20261221023724_module1_account_auth_expand.sql"
COMPAT_ROLES = ROOT / "database" / "verification" / "lenssync_pg17_compat_roles.sql"
EXPECTED_DB = "lenssync_validation"
EXPECTED_HOST = "127.0.0.1"
EXPECTED_VERSION_PREFIX = "17.12"

TABLES = {
    "user_accounts",
    "user_credentials",
    "contact_lens_records",
    "usage_replacement_history",
    "monthly_budgets",
    "expense_records",
    "notifications",
}
API_ROLES = ("anon", "authenticated", "service_role", "authenticator")
FUNCTIONS = (
    "next_staff_id()",
    "assert_one_credential_for_account(uuid)",
    "check_account_credential_cardinality()",
    "cancel_pending_notifications_for_lens()",
)

CHECK_NAMES = {
    "user_accounts_role_ck",
    "user_accounts_status_ck",
    "user_accounts_staff_fields_ck",
    "user_accounts_staff_id_format_ck",
    "user_accounts_full_name_nonblank_ck",
    "user_accounts_login_username_nonblank_ck",
    "user_accounts_contact_email_normalized_ck",
    "user_accounts_archive_timestamp_ck",
    "contact_lens_records_replacement_period_ck",
    "contact_lens_records_custom_days_ck",
    "contact_lens_records_package_expiry_ck",
    "contact_lens_records_replacement_date_ck",
    "contact_lens_records_record_status_ck",
    "contact_lens_records_wearing_status_ck",
    "contact_lens_records_archived_wearing_ck",
    "monthly_budgets_month_ck",
    "monthly_budgets_year_ck",
    "monthly_budgets_amount_ck",
    "expense_records_amount_ck",
    "notifications_reminder_type_ck",
    "notifications_lead_days_ck",
    "notifications_channel_ck",
    "notifications_delivery_status_ck",
    "notifications_pending_lens_ck",
    "notifications_read_channel_ck",
}

FK_NAMES = {
    "user_credentials_user_id_fk",
    "contact_lens_records_user_id_fk",
    "usage_replacement_history_lens_record_fk",
    "monthly_budgets_user_id_fk",
    "expense_records_user_id_fk",
    "notifications_user_id_fk",
    "notifications_owner_lens_fk",
}

PK_COLUMNS = {
    "user_accounts": ("user_id",),
    "user_credentials": ("credential_id",),
    "contact_lens_records": ("lens_record_id",),
    "usage_replacement_history": ("history_id",),
    "monthly_budgets": ("budget_id",),
    "expense_records": ("expense_id",),
    "notifications": ("notification_id",),
}

UNIQUE_INDEXES = {
    "user_accounts_contact_user_email_uq",
    "user_accounts_optometrist_email_uq",
    "contact_lens_one_current_wearing_per_user_uq",
    "notifications_one_pending_reminder_uq",
}

results: list[tuple[str, str, str]] = []


def emit(status: str, label: str, detail: str = "") -> None:
    line = f"{status}: {label}"
    if detail:
        line += f" ({detail})"
    print(line, flush=True)
    results.append((status, label, detail))


def check(label: str, operation: Callable[[], None]) -> bool:
    try:
        operation()
    except Exception as exc:  # sanitized: do not print SQL or connection values
        state = getattr(exc, "sqlstate", None)
        detail = type(exc).__name__
        if state:
            detail += f", SQLSTATE {state}"
        emit("FAIL", label, detail)
        return False
    emit("PASS", label)
    return True


def expect_db_error(
    conn: psycopg.Connection,
    label: str,
    expected_state: str,
    expected_constraint: str | set[str],
    operation: Callable[[psycopg.Connection], None],
) -> None:
    actual_state = None
    actual_constraint = None
    try:
        with conn.transaction():
            operation(conn)
    except psycopg.Error as exc:
        actual_state = exc.sqlstate
        actual_constraint = getattr(getattr(exc, "diag", None), "constraint_name", None)
    expected_constraints = (
        {expected_constraint}
        if isinstance(expected_constraint, str)
        else expected_constraint
    )
    if actual_state != expected_state or actual_constraint not in expected_constraints:
        raise AssertionError(
            f"expected SQLSTATE {expected_state} / {sorted(expected_constraints)}; "
            f"got {actual_state or 'no error'} / {actual_constraint or 'no constraint'}"
        )


def run_sql_file(conn: psycopg.Connection, path: Path) -> None:
    # The migration and compatibility setup are static, reviewed project files.
    # No URL or password is passed in SQL. prepare=False allows a multi-statement
    # migration to use PostgreSQL's simple-query protocol.
    conn.execute(path.read_text(encoding="utf-8"), prepare=False)


def run_test_suite(conn: psycopg.Connection) -> None:
    server_version = conn.execute("SHOW server_version").fetchone()[0]
    if not server_version.startswith(EXPECTED_VERSION_PREFIX):
        raise RuntimeError(f"expected PostgreSQL 17.12, got {server_version.split()[0]}")
    emit("PASS", "Server is PostgreSQL 17.12", server_version.split()[0])

    # Verify all seven table names and each primary-key column.
    def tables_and_pks() -> None:
        all_tables = {
            row[0]
            for row in conn.execute(
                """
                SELECT c.relname
                FROM pg_class AS c
                JOIN pg_namespace AS n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p')
                """
            ).fetchall()
        }
        if all_tables != TABLES:
            raise AssertionError(f"public table set differs: {sorted(all_tables)}")

        rows = conn.execute(
            """
            SELECT c.relname, array_agg(a.attname ORDER BY k.ordinality)
            FROM pg_class AS c
            JOIN pg_namespace AS n ON n.oid = c.relnamespace
            JOIN pg_constraint AS con ON con.conrelid = c.oid AND con.contype = 'p'
            CROSS JOIN LATERAL unnest(con.conkey) WITH ORDINALITY AS k(attnum, ordinality)
            JOIN pg_attribute AS a ON a.attrelid = c.oid AND a.attnum = k.attnum
            WHERE n.nspname = 'public' AND c.relname::text = ANY(%s)
            GROUP BY c.relname
            """,
            (list(TABLES),),
        ).fetchall()
        found = {name: tuple(columns) for name, columns in rows}
        if set(found) != TABLES:
            raise AssertionError(f"table/PK set differs: {sorted(found)}")
        if found != PK_COLUMNS:
            raise AssertionError("primary-key columns differ from approved schema")

    check("Seven tables and exact primary-key columns", tables_and_pks)

    def foreign_keys() -> None:
        found = {
            row[0]
            for row in conn.execute(
                """
                SELECT con.conname
                FROM pg_constraint AS con
                JOIN pg_class AS c ON c.oid = con.conrelid
                JOIN pg_namespace AS n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public' AND c.relname::text = ANY(%s)
                  AND con.contype = 'f'
                """,
                (list(TABLES),),
            ).fetchall()
        }
        if found != FK_NAMES:
            raise AssertionError(f"foreign-key set differs: {sorted(found)}")

    check("All seven expected foreign keys", foreign_keys)

    def check_constraints() -> None:
        found = {
            row[0]
            for row in conn.execute(
                """
                SELECT con.conname
                FROM pg_constraint AS con
                JOIN pg_class AS c ON c.oid = con.conrelid
                JOIN pg_namespace AS n ON n.oid = c.relnamespace
            WHERE n.nspname = 'public' AND c.relname::text = ANY(%s)
                  AND con.contype = 'c'
                """,
                (list(TABLES),),
            ).fetchall()
        }
        if found != CHECK_NAMES:
            raise AssertionError(
                f"check-constraint set differs: missing={sorted(CHECK_NAMES-found)}, "
                f"extra={sorted(found-CHECK_NAMES)}"
            )

    check("All 25 expected CHECK constraints", check_constraints)

    def unique_indexes() -> None:
        found = {
            row[0]
            for row in conn.execute(
                """
                SELECT index_class.relname
                FROM pg_index AS i
                JOIN pg_class AS table_class ON table_class.oid = i.indrelid
                JOIN pg_namespace AS n ON n.oid = table_class.relnamespace
                JOIN pg_class AS index_class ON index_class.oid = i.indexrelid
                WHERE n.nspname = 'public' AND i.indisunique
                  AND index_class.relname::text = ANY(%s)
                """,
                (list(UNIQUE_INDEXES),),
            ).fetchall()
        }
        if found != UNIQUE_INDEXES:
            raise AssertionError(f"unique-index set differs: {sorted(found)}")

    check("Four approved partial unique indexes", unique_indexes)

    # Explicitly inspect the partial predicate for each partial unique index.
    def partial_predicates() -> None:
        rows = conn.execute(
            """
            SELECT index_class.relname, pg_get_expr(i.indpred, i.indrelid)
            FROM pg_index AS i
            JOIN pg_class AS index_class ON index_class.oid = i.indexrelid
            WHERE index_class.relname::text = ANY(%s)
            """,
            (list(UNIQUE_INDEXES),),
        ).fetchall()
        predicates = {name: predicate for name, predicate in rows}
        if len(predicates) != len(UNIQUE_INDEXES) or any(not p for p in predicates.values()):
            raise AssertionError("expected all named indexes to have partial predicates")

    check("Unique indexes have partial predicates", partial_predicates)

    def notification_fk_column_action() -> None:
        row = conn.execute(
            """
            SELECT pg_get_constraintdef(con.oid), con.confdeltype,
                   ARRAY(SELECT a.attname
                         FROM unnest(con.confdelsetcols) WITH ORDINALITY AS d(attnum, ord)
                         JOIN pg_attribute AS a
                           ON a.attrelid = con.conrelid AND a.attnum = d.attnum
                         ORDER BY d.ord)
            FROM pg_constraint AS con
            WHERE con.conname = 'notifications_owner_lens_fk'
            """
        ).fetchone()
        if not row or row[1] != "n" or row[2] != ["lens_record_id"]:
            raise AssertionError("composite FK must SET NULL only lens_record_id")
        if "ON DELETE SET NULL" not in row[0]:
            raise AssertionError("composite FK deletion action is not SET NULL")

    check("Notification FK nulls only lens_record_id", notification_fk_column_action)

    # Test records use random identifiers and fake credential strings only in
    # this ephemeral database. No test row or exception detail is logged.
    suffix = uuid.uuid4().hex[:12]

    def insert_account(
        c: psycopg.Connection,
        *,
        role: str = "CONTACT_LENS_USER",
        email: str | None = None,
        full_name: str = "LensSync CI Patient",
        status: str = "ACTIVE",
        archived_at: datetime | None = None,
        staff_id: str | None = None,
        login_username: str | None = None,
        credential: bool = True,
    ) -> uuid.UUID:
        user_id = uuid.uuid4()
        c.execute(
            """
            INSERT INTO public.user_accounts
                (user_id, staff_id, login_username, full_name, contact_email,
                 role, account_status, must_change_password, archived_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                user_id,
                staff_id,
                login_username,
                full_name,
                email or f"ci-{uuid.uuid4().hex}@example.invalid",
                role,
                status,
                role == "OPTICAL_SHOP_STAFF",
                archived_at,
            ),
        )
        if credential:
            c.execute(
                """
                INSERT INTO public.user_credentials (user_id, password_hash)
                VALUES (%s, %s)
                """,
                (user_id, "ci-only-fake-bcrypt-hash-not-a-password"),
            )
        return user_id

    def create_account(**kwargs: object) -> uuid.UUID:
        with conn.transaction():
            return insert_account(conn, **kwargs)

    fixture_ids: dict[str, uuid.UUID] = {}

    def create_fixtures() -> None:
        fixture_ids["patient"] = create_account(email=f"patient-{suffix}@example.invalid")
        fixture_ids["patient2"] = create_account(email=f"patient2-{suffix}@example.invalid")
        fixture_ids["optometrist"] = create_account(
            role="OPTOMETRIST", email=f"optom-{suffix}@example.invalid"
        )

    fixtures_ok = check("Create valid account/credential fixture pairs", create_fixtures)
    if not fixtures_ok or set(fixture_ids) != {"patient", "patient2", "optometrist"}:
        emit("NOT TESTED", "Data and behavioral tests", "fixture creation failed")
        return

    def account_check_case(constraint: str, **overrides: object) -> None:
        def operation(c: psycopg.Connection) -> None:
            insert_account(c, credential=False, **overrides)

        expect_db_error(conn, constraint, "23514", constraint, operation)

    account_checks = [
        ("user_accounts_role_ck", {"role": "ADMIN"}),
        ("user_accounts_staff_fields_ck", {"staff_id": "STAFF123", "login_username": "ci-name"}),
        ("user_accounts_staff_id_format_ck", {"role": "OPTICAL_SHOP_STAFF", "staff_id": "STAFF12", "login_username": f"ci-{suffix}-badstaff"}),
        ("user_accounts_full_name_nonblank_ck", {"full_name": "   "}),
        ("user_accounts_login_username_nonblank_ck", {"role": "OPTICAL_SHOP_STAFF", "staff_id": "STAFF991", "login_username": "   "}),
        ("user_accounts_contact_email_normalized_ck", {"email": f"UPPER-{suffix}@EXAMPLE.INVALID"}),
        ("user_accounts_archive_timestamp_ck", {"status": "ARCHIVED"}),
    ]
    for constraint, overrides in account_checks:
        check(
            f"Reject invalid account via {constraint}",
            lambda constraint=constraint, overrides=overrides: account_check_case(
                constraint, **overrides
            ),
        )

    def invalid_account_status() -> None:
        expect_db_error(
            conn,
            "user_accounts_status_ck",
            "23514",
            {"user_accounts_status_ck", "user_accounts_archive_timestamp_ck"},
            lambda c: insert_account(c, status="DISABLED", credential=False),
        )

    check("Reject account status outside ACTIVE/ARCHIVED", invalid_account_status)
    check(
        "Accept ARCHIVED status with archive timestamp",
        lambda: create_account(
            email=f"archived-{suffix}@example.invalid",
            status="ARCHIVED",
            archived_at=datetime(2026, 12, 8, tzinfo=timezone.utc),
        ),
    )

    def credential_missing() -> None:
        def operation(c: psycopg.Connection) -> None:
            insert_account(c, credential=False)

        expect_db_error(
            conn,
            "user_accounts_exactly_one_credential",
            "23514",
            "user_accounts_exactly_one_credential",
            operation,
        )

    check("Reject account without credential at transaction commit", credential_missing)

    def credential_delete_rejected() -> None:
        user_id = fixture_ids["patient"]

        def operation(c: psycopg.Connection) -> None:
            c.execute("DELETE FROM public.user_credentials WHERE user_id = %s", (user_id,))

        expect_db_error(
            conn,
            "credential deletion cardinality",
            "23514",
            "user_accounts_exactly_one_credential",
            operation,
        )

    check("Reject deletion that leaves account without credential", credential_delete_rejected)

    def duplicate_credential() -> None:
        user_id = fixture_ids["patient"]

        def operation(c: psycopg.Connection) -> None:
            c.execute(
                "INSERT INTO public.user_credentials(user_id,password_hash) VALUES (%s,%s)",
                (user_id, "ci-only-duplicate-fake-hash"),
            )

        expect_db_error(
            conn,
            "credential one-to-one unique FK",
            "23505",
            "user_credentials_user_id_key",
            operation,
        )

    check("Enforce one credential per account", duplicate_credential)

    def credential_account_fk_rejected() -> None:
        expect_db_error(
            conn,
            "user_credentials_user_id_fk",
            "23503",
            "user_credentials_user_id_fk",
            lambda c: c.execute(
                "INSERT INTO public.user_credentials(user_id,password_hash) VALUES (%s,%s)",
                (uuid.uuid4(), "ci-only-orphan-hash"),
            ),
        )

    check("Enforce credential-to-account foreign key", credential_account_fk_rejected)

    # Email uniqueness is role-scoped; Staff shop email may be shared.
    role_email = f"same-{suffix}@example.invalid"
    create_account(email=role_email)
    check(
        "Reject duplicate Contact Lens User email",
        lambda: expect_db_error(
            conn,
            "user_accounts_contact_user_email_uq",
            "23505",
            "user_accounts_contact_user_email_uq",
            lambda c: insert_account(c, email=role_email),
        ),
    )
    optom_email = f"same-optom-{suffix}@example.invalid"
    create_account(role="OPTOMETRIST", email=optom_email)
    check(
        "Reject duplicate Optometrist email",
        lambda: expect_db_error(
            conn,
            "user_accounts_optometrist_email_uq",
            "23505",
            "user_accounts_optometrist_email_uq",
            lambda c: insert_account(c, role="OPTOMETRIST", email=optom_email),
        ),
    )

    def staff_account(staff_id: str, username: str, email: str) -> uuid.UUID:
        return create_account(
            role="OPTICAL_SHOP_STAFF",
            staff_id=staff_id,
            login_username=username,
            email=email,
        )

    shared_shop_email = f"shop-{suffix}@example.invalid"
    def shared_staff_email_allowed() -> None:
        staff_account("STAFF9001", f"ci-staff-a-{suffix}", shared_shop_email)
        staff_account("STAFF9002", f"ci-staff-b-{suffix}", shared_shop_email)
        count = conn.execute(
            """
            SELECT count(*)
            FROM public.user_accounts
            WHERE role = 'OPTICAL_SHOP_STAFF' AND contact_email = %s
              AND staff_id IN ('STAFF9001', 'STAFF9002')
            """,
            (shared_shop_email,),
        ).fetchone()[0]
        if count != 2:
            raise AssertionError("both Staff accounts were not retained with the shared shop email")

    check("Allow multiple Staff to share shop contact email", shared_staff_email_allowed)

    duplicate_staff_id = "STAFF9003"
    staff_account(duplicate_staff_id, f"ci-staff-c-{suffix}", f"s-c-{suffix}@example.invalid")
    check(
        "Enforce unique Staff ID",
        lambda: expect_db_error(
            conn,
            "user_accounts_staff_id_key",
            "23505",
            "user_accounts_staff_id_key",
            lambda c: insert_account(
                c,
                role="OPTICAL_SHOP_STAFF",
                staff_id=duplicate_staff_id,
                login_username=f"ci-staff-d-{suffix}",
            ),
        ),
    )
    duplicate_login = f"ci-staff-login-{suffix}"
    staff_account("STAFF9004", duplicate_login, f"s-e-{suffix}@example.invalid")
    check(
        "Enforce unique Staff Login ID",
        lambda: expect_db_error(
            conn,
            "user_accounts_login_username_key",
            "23505",
            "user_accounts_login_username_key",
            lambda c: insert_account(
                c,
                role="OPTICAL_SHOP_STAFF",
                staff_id="STAFF9005",
                login_username=duplicate_login,
            ),
        ),
    )

    opening = date(2026, 1, 15)
    user_id = fixture_ids["patient"]

    def insert_lens(
        c: psycopg.Connection,
        *,
        owner_id: uuid.UUID = user_id,
        opening_date: date = opening,
        replacement_period: str = "Monthly",
        custom_days: int | None = None,
        replacement_date: date = date(2026, 2, 15),
        expiry_date: date | None = date(2026, 5, 1),
        wearing_status: str = "Active / Registered",
        record_status: str = "Active",
        prescription: str = "-2.25",
    ) -> uuid.UUID:
        lens_id = uuid.uuid4()
        c.execute(
            """
            INSERT INTO public.contact_lens_records
                (lens_record_id, user_id, brand, colour, lens_type,
                 prescription_power, opening_date, replacement_period,
                 custom_interval_days, replacement_date, package_expiry_date,
                 wearing_status, record_status)
            VALUES (%s,%s,'CI brand','Clear','Soft',%s,%s,%s,%s,%s,%s,%s,%s)
            """,
            (
                lens_id, owner_id, prescription, opening_date, replacement_period,
                custom_days, replacement_date, expiry_date, wearing_status, record_status,
            ),
        )
        return lens_id

    def lens_check_case(constraint: str, **overrides: object) -> None:
        def operation(c: psycopg.Connection) -> None:
            insert_lens(c, **overrides)

        expect_db_error(conn, constraint, "23514", constraint, operation)

    def package_expiry_optional() -> None:
        with conn.transaction():
            insert_lens(conn, expiry_date=None, prescription="2.25")

    check("Accept NULL package expiry and positive/negative NUMERIC(5,2)", package_expiry_optional)
    check(
        "Reject package expiry equal to opening date",
        lambda: lens_check_case("contact_lens_records_package_expiry_ck", expiry_date=opening),
    )
    check(
        "Reject invalid replacement period",
        lambda: lens_check_case("contact_lens_records_replacement_period_ck", replacement_period="Yearly"),
    )
    check(
        "Reject Custom interval without positive days",
        lambda: lens_check_case("contact_lens_records_custom_days_ck", replacement_period="Custom", custom_days=None),
    )
    check(
        "Reject non-Custom interval with custom days",
        lambda: lens_check_case("contact_lens_records_custom_days_ck", custom_days=10),
    )
    check(
        "Reject replacement date on opening date",
        lambda: lens_check_case("contact_lens_records_replacement_date_ck", replacement_date=opening),
    )
    check(
        "Reject invalid lens record status",
        lambda: lens_check_case("contact_lens_records_record_status_ck", record_status="DELETED"),
    )
    check(
        "Reject invalid wearing status",
        lambda: lens_check_case("contact_lens_records_wearing_status_ck", wearing_status="Unknown"),
    )
    check(
        "Reject archived currently-wearing lens",
        lambda: lens_check_case(
            "contact_lens_records_archived_wearing_ck",
            wearing_status="Currently Wearing",
            record_status="Archived",
        ),
    )

    active_lens_id: uuid.UUID | None = None

    def create_active_lens() -> None:
        nonlocal active_lens_id
        with conn.transaction():
            active_lens_id = insert_lens(
                conn, wearing_status="Currently Wearing", record_status="Active"
            )

    check("Create active currently-wearing lens", create_active_lens)
    if active_lens_id:
        check(
            "Enforce one active currently-wearing lens per user",
            lambda: expect_db_error(
                conn,
                "contact_lens_one_current_wearing_per_user_uq",
                "23505",
                "contact_lens_one_current_wearing_per_user_uq",
                lambda c: insert_lens(c, wearing_status="Currently Wearing"),
            ),
        )

    def account_fk_rejected() -> None:
        def operation(c: psycopg.Connection) -> None:
            insert_lens(c, owner_id=uuid.uuid4())

        expect_db_error(
            conn,
            "contact_lens_records_user_id_fk",
            "23503",
            "contact_lens_records_user_id_fk",
            operation,
        )

    check("Enforce contact-lens owner FK", account_fk_rejected)

    # Budget and expense value/uniqueness rules.
    def insert_budget(c: psycopg.Connection, owner: uuid.UUID, amount: str, month: int = 12, year: int = 2026) -> None:
        c.execute(
            "INSERT INTO public.monthly_budgets(user_id,month,year,budget_amount) VALUES (%s,%s,%s,%s)",
            (owner, month, year, amount),
        )

    def budget_zero() -> None:
        with conn.transaction():
            insert_budget(conn, user_id, "0.00")

    check("Accept zero monthly budget", budget_zero)
    check(
        "Reject negative monthly budget",
        lambda: expect_db_error(
            conn,
            "monthly_budgets_amount_ck",
            "23514",
            "monthly_budgets_amount_ck",
            lambda c: insert_budget(c, fixture_ids["patient2"], "-0.01"),
        ),
    )
    check(
        "Reject budget month outside 1-12",
        lambda: expect_db_error(
            conn,
            "monthly_budgets_month_ck",
            "23514",
            "monthly_budgets_month_ck",
            lambda c: insert_budget(c, fixture_ids["patient2"], "0.00", month=13),
        ),
    )

    def duplicate_budget() -> None:
        def operation(c: psycopg.Connection) -> None:
            insert_budget(c, user_id, "10.00")

        expect_db_error(
            conn,
            "monthly_budgets_user_year_month_uq",
            "23505",
            "monthly_budgets_user_year_month_uq",
            operation,
        )

    check("Enforce one budget per user/month/year", duplicate_budget)

    check(
        "Reject non-positive budget year",
        lambda: expect_db_error(
            conn,
            "monthly_budgets_year_ck",
            "23514",
            "monthly_budgets_year_ck",
            lambda c: insert_budget(c, fixture_ids["patient2"], "0.00", year=0),
        ),
    )

    check(
        "Enforce monthly-budget owner foreign key",
        lambda: expect_db_error(
            conn,
            "monthly_budgets_user_id_fk",
            "23503",
            "monthly_budgets_user_id_fk",
            lambda c: insert_budget(c, uuid.uuid4(), "0.00", month=11),
        ),
    )

    def insert_expense(c: psycopg.Connection, owner: uuid.UUID, amount: str) -> uuid.UUID:
        expense_id = uuid.uuid4()
        c.execute(
            "INSERT INTO public.expense_records(expense_id,user_id,purchase_date,amount) VALUES (%s,%s,%s,%s)",
            (expense_id, owner, date(2026, 12, 1), amount),
        )
        return expense_id

    expense_id: uuid.UUID | None = None

    def expense_crud() -> None:
        nonlocal expense_id
        with conn.transaction():
            expense_id = insert_expense(conn, user_id, "1.25")
            amount = conn.execute(
                "SELECT amount FROM public.expense_records WHERE expense_id=%s", (expense_id,)
            ).fetchone()[0]
            if amount != 1.25:
                raise AssertionError("expense view returned unexpected amount")
            conn.execute(
                "UPDATE public.expense_records SET amount=%s WHERE expense_id=%s",
                ("2.50", expense_id),
            )
            conn.execute("DELETE FROM public.expense_records WHERE expense_id=%s", (expense_id,))
            if conn.execute(
                "SELECT count(*) FROM public.expense_records WHERE expense_id=%s", (expense_id,)
            ).fetchone()[0] != 0:
                raise AssertionError("expense delete did not remove row")

    check("Expense add/view/edit/delete and positive amount", expense_crud)
    def duplicate_expense_primary_key() -> None:
        duplicate_id = uuid.uuid4()

        def operation(c: psycopg.Connection) -> None:
            for _ in range(2):
                c.execute(
                    "INSERT INTO public.expense_records(expense_id,user_id,purchase_date,amount) VALUES (%s,%s,%s,%s)",
                    (duplicate_id, user_id, date(2026, 12, 2), "1.00"),
                )

        expect_db_error(
            conn,
            "expense_records_pkey",
            "23505",
            "expense_records_pkey",
            operation,
        )

    check("Reject duplicate primary-key value", duplicate_expense_primary_key)
    check(
        "Reject zero expense",
        lambda: expect_db_error(
            conn,
            "expense_records_amount_ck",
            "23514",
            "expense_records_amount_ck",
            lambda c: insert_expense(c, user_id, "0.00"),
        ),
    )
    check(
        "Reject negative expense",
        lambda: expect_db_error(
            conn,
            "expense_records_amount_ck",
            "23514",
            "expense_records_amount_ck",
            lambda c: insert_expense(c, user_id, "-0.01"),
        ),
    )
    check(
        "Enforce expense owner foreign key",
        lambda: expect_db_error(
            conn,
            "expense_records_user_id_fk",
            "23503",
            "expense_records_user_id_fk",
            lambda c: insert_expense(c, uuid.uuid4(), "1.00"),
        ),
    )

    # Notifications: check enums/lead/status, pending index, archive cancel,
    # delete cancellation, set-null retention, and history restriction.
    def insert_notification(
        c: psycopg.Connection,
        owner: uuid.UUID,
        lens_id: uuid.UUID | None,
        *,
        status: str = "PENDING",
        reminder_type: str = "REPLACEMENT_DATE",
        lead_days: int = 1,
        channel: str = "IN_APP",
        read_at: datetime | None = None,
    ) -> uuid.UUID:
        notification_id = uuid.uuid4()
        c.execute(
            """
            INSERT INTO public.notifications
                (notification_id,user_id,lens_record_id,reminder_type,lead_days,
                 channel,message,scheduled_at,sent_at,delivery_status,read_at)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            """,
            (
                notification_id, owner, lens_id, reminder_type, lead_days, channel,
                "CI reminder", datetime(2026, 12, 1, tzinfo=timezone.utc),
                datetime(2026, 12, 1, tzinfo=timezone.utc) if status == "SENT" else None,
                status, read_at,
            ),
        )
        return notification_id

    def notification_check_case(
        constraint: str, **kwargs: object
    ) -> None:
        def operation(c: psycopg.Connection) -> None:
            overrides = dict(kwargs)
            lens_id = overrides.pop("lens_id", active_lens_id)
            insert_notification(c, user_id, lens_id, **overrides)

        expect_db_error(conn, constraint, "23514", constraint, operation)

    check(
        "Reject invalid notification type",
        lambda: notification_check_case("notifications_reminder_type_ck", reminder_type="OTHER"),
    )
    check(
        "Reject invalid notification lead days",
        lambda: notification_check_case("notifications_lead_days_ck", lead_days=2),
    )
    check(
        "Reject invalid notification channel",
        lambda: notification_check_case("notifications_channel_ck", channel="SMS"),
    )
    check(
        "Reject invalid notification delivery status",
        lambda: notification_check_case("notifications_delivery_status_ck", status="QUEUED"),
    )
    check(
        "Reject pending notification without lens",
        lambda: notification_check_case("notifications_pending_lens_ck", lens_id=None),
    )

    def valid_pending_notification() -> None:
        assert active_lens_id is not None
        with conn.transaction():
            notification_id = insert_notification(
                conn,
                user_id,
                active_lens_id,
                reminder_type="PACKAGE_EXPIRY_DATE",
                lead_days=1,
                channel="EMAIL",
            )
            row = conn.execute(
                "SELECT user_id,lens_record_id,delivery_status FROM public.notifications WHERE notification_id=%s",
                (notification_id,),
            ).fetchone()
            if row != (user_id, active_lens_id, "PENDING"):
                raise AssertionError("valid pending notification was not retained")

    check("Accept pending notification with its owner's lens", valid_pending_notification)
    check(
        "Reject read timestamp on email notification",
        lambda: notification_check_case(
            "notifications_read_channel_ck",
            channel="EMAIL",
            read_at=datetime(2026, 12, 1, tzinfo=timezone.utc),
        ),
    )

    def duplicate_pending_notification() -> None:
        assert active_lens_id is not None

        def operation(c: psycopg.Connection) -> None:
            insert_notification(c, user_id, active_lens_id)

        expect_db_error(
            conn,
            "notifications_one_pending_reminder_uq",
            "23505",
            "notifications_one_pending_reminder_uq",
            operation,
        )

    with conn.transaction():
        insert_notification(conn, user_id, active_lens_id)
    check("Enforce one pending notification per lens/event/lead/channel", duplicate_pending_notification)

    def archive_cancels_pending_and_retains_history() -> None:
        with conn.transaction():
            lens_id = insert_lens(conn)
            pending = insert_notification(conn, user_id, lens_id, status="PENDING", channel="IN_APP")
            sent = insert_notification(conn, user_id, lens_id, status="SENT", lead_days=3, channel="EMAIL")
            failed = insert_notification(conn, user_id, lens_id, status="FAILED", lead_days=3, channel="IN_APP")
            conn.execute("SET ROLE lenssync_runtime")
            try:
                conn.execute(
                    "UPDATE public.contact_lens_records SET record_status='Archived' WHERE lens_record_id=%s",
                    (lens_id,),
                )
            finally:
                conn.execute("RESET ROLE")
            rows = conn.execute(
                "SELECT notification_id,delivery_status,lens_record_id FROM public.notifications WHERE notification_id=ANY(%s)",
                ([pending, sent, failed],),
            ).fetchall()
            states = {row[0]: (row[1], row[2]) for row in rows}
            if states[pending][0] != "CANCELLED":
                raise AssertionError("pending reminder was not cancelled on archive")
            if states[sent][0] != "SENT" or states[failed][0] != "FAILED":
                raise AssertionError("sent/failed notification history changed")
            if any(value[1] != lens_id for value in states.values()):
                raise AssertionError("archived-lens notifications lost their lens reference")

    check("Archive cancels pending; sent/failed notification history remains", archive_cancels_pending_and_retains_history)

    def delete_cancels_pending_and_detaches_history() -> None:
        with conn.transaction():
            lens_id = insert_lens(conn)
            pending = insert_notification(conn, user_id, lens_id, status="PENDING", channel="IN_APP")
            sent = insert_notification(conn, user_id, lens_id, status="SENT", lead_days=3, channel="EMAIL")
            failed = insert_notification(conn, user_id, lens_id, status="FAILED", lead_days=3, channel="IN_APP")
            conn.execute("SET ROLE lenssync_runtime")
            try:
                conn.execute("DELETE FROM public.contact_lens_records WHERE lens_record_id=%s", (lens_id,))
            finally:
                conn.execute("RESET ROLE")
            rows = conn.execute(
                "SELECT notification_id,user_id,lens_record_id,delivery_status FROM public.notifications WHERE notification_id=ANY(%s)",
                ([pending, sent, failed],),
            ).fetchall()
            states = {row[0]: (row[1], row[2], row[3]) for row in rows}
            if len(states) != 3:
                raise AssertionError("notification history was deleted")
            if states[pending] != (user_id, None, "CANCELLED"):
                raise AssertionError("pending history was not cancelled/detached")
            if states[sent] != (user_id, None, "SENT"):
                raise AssertionError("sent history was not retained/detached")
            if states[failed] != (user_id, None, "FAILED"):
                raise AssertionError("failed history was not retained/detached")

    check("Lens delete cancels pending and retains sent/failed history with NULL lens reference", delete_cancels_pending_and_detaches_history)

    def history_restricts_lens_delete() -> None:
        lens_id_holder: list[uuid.UUID] = []
        with conn.transaction():
            lens_id = insert_lens(conn)
            lens_id_holder.append(lens_id)
            conn.execute(
                "INSERT INTO public.usage_replacement_history(lens_record_id,event_type,event_date) VALUES (%s,%s,%s)",
                (lens_id, "CI_EVENT", date(2026, 2, 15)),
            )

        def operation(c: psycopg.Connection) -> None:
            c.execute("DELETE FROM public.contact_lens_records WHERE lens_record_id=%s", (lens_id_holder[0],))

        expect_db_error(
            conn,
            "usage_replacement_history_lens_record_fk",
            "23503",
            "usage_replacement_history_lens_record_fk",
            operation,
        )

    check("Preserve lens referenced by usage history", history_restricts_lens_delete)

    def notification_composite_owner_fk() -> None:
        other_user = fixture_ids["patient2"]
        assert active_lens_id is not None

        def operation(c: psycopg.Connection) -> None:
            insert_notification(
                c,
                other_user,
                active_lens_id,
                reminder_type="PACKAGE_EXPIRY_DATE",
                lead_days=3,
                channel="EMAIL",
            )

        expect_db_error(
            conn,
            "notifications_owner_lens_fk",
            "23503",
            "notifications_owner_lens_fk",
            operation,
        )

    check("Enforce notification owner/lens composite FK", notification_composite_owner_fk)

    def notification_matching_owner_fk() -> None:
        assert active_lens_id is not None
        with conn.transaction():
            notification_id = insert_notification(
                conn,
                user_id,
                active_lens_id,
                status="FAILED",
                reminder_type="PACKAGE_EXPIRY_DATE",
                lead_days=3,
                channel="EMAIL",
            )
            row = conn.execute(
                "SELECT user_id,lens_record_id FROM public.notifications WHERE notification_id=%s",
                (notification_id,),
            ).fetchone()
            if row != (user_id, active_lens_id):
                raise AssertionError("matching owner/lens notification was not retained")

    check("Accept notification when owner matches lens owner", notification_matching_owner_fk)

    check(
        "Enforce notification-to-account foreign key",
        lambda: expect_db_error(
            conn,
            "notifications_user_id_fk",
            "23503",
            "notifications_user_id_fk",
            lambda c: insert_notification(
                c, uuid.uuid4(), None, status="FAILED", lead_days=3
            ),
        ),
    )

    # Staff ID sequence must be fresh: no test called the function yet.
    def staff_sequence_first_id() -> None:
        value = conn.execute("SELECT public.next_staff_id()").fetchone()[0]
        if value != "STAFF001":
            raise AssertionError(f"first sequence ID differs: {value}")
        second = conn.execute("SELECT public.next_staff_id()").fetchone()[0]
        if second != "STAFF002":
            raise AssertionError(f"second sequence ID differs: {second}")

    check("Staff sequence returns STAFF001 then STAFF002", staff_sequence_first_id)

    def staff_id_rollback_gap() -> None:
        rolled_back: list[str] = []
        try:
            with conn.transaction():
                rolled_back.append(conn.execute("SELECT public.next_staff_id()").fetchone()[0])
                raise RuntimeError("intentional CI rollback")
        except RuntimeError:
            pass
        next_value = conn.execute("SELECT public.next_staff_id()").fetchone()[0]
        if len(rolled_back) != 1:
            raise AssertionError("rollback test did not consume one sequence value")
        if int(next_value.removeprefix("STAFF")) != int(rolled_back[0].removeprefix("STAFF")) + 1:
            raise AssertionError("sequence value was reused after rollback")

    check("Staff sequence does not recycle values after transaction rollback", staff_id_rollback_gap)

    def staff_id_concurrency() -> None:
        def allocate(_: int) -> str:
            with local_connection() as worker:
                return worker.execute("SELECT public.next_staff_id()").fetchone()[0]

        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            values = list(pool.map(allocate, range(16)))
        if len(values) != len(set(values)):
            raise AssertionError("concurrent calls generated a duplicate Staff ID")
        if any(not re.fullmatch(r"STAFF\d{3,}", value) for value in values):
            raise AssertionError("generated ID format is invalid")

    check("Concurrent Staff ID generation is unique and correctly formatted", staff_id_concurrency)

    def runtime_role_attributes() -> None:
        row = conn.execute(
            """
            SELECT rolcanlogin, rolsuper, rolcreatedb, rolcreaterole,
                   rolreplication, rolbypassrls
            FROM pg_roles WHERE rolname='lenssync_runtime'
            """
        ).fetchone()
        if not row or row != (False, False, False, False, False, False):
            raise AssertionError("runtime role attributes exceed NOLOGIN least-privilege configuration")

    check("lenssync_runtime is NOLOGIN and has no elevated attributes", runtime_role_attributes)

    TABLE_GRANTS = {
        "user_accounts": {"SELECT", "INSERT", "UPDATE"},
        "user_credentials": {"SELECT", "INSERT", "UPDATE"},
        "contact_lens_records": {"SELECT", "INSERT", "UPDATE", "DELETE"},
        "usage_replacement_history": {"SELECT", "INSERT"},
        "monthly_budgets": {"SELECT", "INSERT", "UPDATE"},
        "expense_records": {"SELECT", "INSERT", "UPDATE", "DELETE"},
        "notifications": {"SELECT", "INSERT", "UPDATE"},
    }
    CHECK_PRIVILEGES = ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER", "MAINTAIN")

    def effective_table_privileges() -> None:
        for table, expected in TABLE_GRANTS.items():
            for privilege in CHECK_PRIVILEGES:
                has_priv = conn.execute(
                    "SELECT has_table_privilege('lenssync_runtime', %s, %s)",
                    (f"public.{table}", privilege),
                ).fetchone()[0]
                if has_priv != (privilege in expected):
                    raise AssertionError(f"runtime {privilege} mismatch on {table}")
        for role in API_ROLES:
            for table in TABLES:
                for privilege in CHECK_PRIVILEGES:
                    has_priv = conn.execute(
                        "SELECT has_table_privilege(%s, %s, %s)",
                        (role, f"public.{table}", privilege),
                    ).fetchone()[0]
                    if has_priv:
                        raise AssertionError(f"{role} has {privilege} on {table}")

    check("Runtime table grants exact; API roles have no table privileges", effective_table_privileges)

    def sequence_and_function_privileges() -> None:
        for role in API_ROLES:
            for privilege in ("USAGE", "SELECT", "UPDATE"):
                if conn.execute(
                    "SELECT has_sequence_privilege(%s,'public.staff_id_seq',%s)",
                    (role, privilege),
                ).fetchone()[0]:
                    raise AssertionError(f"{role} has {privilege} on Staff sequence")
            for function in FUNCTIONS:
                signature = f"public.{function}"
                if conn.execute(
                    "SELECT has_function_privilege(%s,%s,'EXECUTE')",
                    (role, signature),
                ).fetchone()[0]:
                    raise AssertionError(f"{role} can execute {function}")
        if not conn.execute(
            "SELECT has_sequence_privilege('lenssync_runtime','public.staff_id_seq','USAGE')"
        ).fetchone()[0]:
            raise AssertionError("runtime lacks sequence USAGE")
        for function in ("public.next_staff_id()", "public.assert_one_credential_for_account(uuid)"):
            if not conn.execute(
                "SELECT has_function_privilege('lenssync_runtime',%s,'EXECUTE')", (function,)
            ).fetchone()[0]:
                raise AssertionError(f"runtime lacks EXECUTE on {function}")
        for function in ("public.check_account_credential_cardinality()", "public.cancel_pending_notifications_for_lens()"):
            if conn.execute(
                "SELECT has_function_privilege('lenssync_runtime',%s,'EXECUTE')", (function,)
            ).fetchone()[0]:
                raise AssertionError(f"runtime should not receive direct EXECUTE on trigger {function}")

    check("Sequence and helper-function grants match approved runtime boundary", sequence_and_function_privileges)

    def no_public_object_acls() -> None:
        public_rows = conn.execute(
            """
            SELECT object_type, object_name, privilege_type
            FROM (
                SELECT 'TABLE'::text AS object_type, c.relname AS object_name,
                       acl.privilege_type
                FROM pg_class AS c
                JOIN pg_namespace AS n ON n.oid=c.relnamespace
                CROSS JOIN LATERAL aclexplode(COALESCE(c.relacl, acldefault('r',c.relowner))) acl
                WHERE n.nspname='public' AND c.relkind IN ('r','p')
                  AND c.relname = ANY(%s) AND acl.grantee=0
                UNION ALL
                SELECT 'SEQUENCE', c.relname, acl.privilege_type
                FROM pg_class AS c
                JOIN pg_namespace AS n ON n.oid=c.relnamespace
                CROSS JOIN LATERAL aclexplode(COALESCE(c.relacl, acldefault('S',c.relowner))) acl
                WHERE n.nspname='public' AND c.relkind='S'
                  AND c.relname='staff_id_seq' AND acl.grantee=0
                UNION ALL
                SELECT 'FUNCTION', p.proname, acl.privilege_type
                FROM pg_proc AS p
                JOIN pg_namespace AS n ON n.oid=p.pronamespace
                CROSS JOIN LATERAL aclexplode(COALESCE(p.proacl, acldefault('f',p.proowner))) acl
                WHERE n.nspname='public' AND p.proname IN (
                    'next_staff_id','assert_one_credential_for_account',
                    'check_account_credential_cardinality','cancel_pending_notifications_for_lens'
                ) AND acl.grantee=0
            ) AS acl_rows
            """,
            (list(TABLES),),
        ).fetchall()
        if public_rows:
            raise AssertionError(f"unexpected PUBLIC object ACLs: {len(public_rows)}")

    check("PUBLIC has no LensSync table, sequence, or helper-function ACLs", no_public_object_acls)

    def public_schema_has_no_create() -> None:
        public_schema_create = conn.execute(
            """
            SELECT EXISTS (
                SELECT 1
                FROM pg_namespace AS n
                CROSS JOIN LATERAL aclexplode(
                    COALESCE(n.nspacl, acldefault('n', n.nspowner))
                ) AS acl
                WHERE n.oid = 'public'::regnamespace
                  AND acl.grantee = 0 AND acl.privilege_type = 'CREATE'
            )
            """
        ).fetchone()[0]
        if public_schema_create:
            raise AssertionError("PUBLIC has CREATE on public schema")

    check("PUBLIC has no CREATE on public schema", public_schema_has_no_create)

    def api_roles_have_no_schema_create() -> None:
        for role in API_ROLES:
            if conn.execute(
                "SELECT has_schema_privilege(%s,'public','CREATE')", (role,)
            ).fetchone()[0]:
                raise AssertionError(f"{role} has CREATE on public schema")

    check("API roles have no CREATE on public schema", api_roles_have_no_schema_create)

    def no_api_path_to_runtime_or_owners() -> None:
        for role in API_ROLES:
            if conn.execute(
                "SELECT pg_has_role(%s,'lenssync_runtime','MEMBER')", (role,)
            ).fetchone()[0]:
                raise AssertionError(f"{role} is a member of lenssync_runtime")
        owned = conn.execute(
            """
            SELECT owner.rolname
            FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
            JOIN pg_roles owner ON owner.oid=c.relowner
            WHERE n.nspname='public' AND c.relname=ANY(%s)
            UNION
            SELECT owner.rolname
            FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
            JOIN pg_roles owner ON owner.oid=p.proowner
            WHERE n.nspname='public' AND p.proname IN (
                'next_staff_id','assert_one_credential_for_account',
                'check_account_credential_cardinality','cancel_pending_notifications_for_lens'
            )
            """,
            (list(TABLES),),
        ).fetchall()
        for role in API_ROLES:
            for (owner,) in owned:
                if conn.execute(
                    "SELECT pg_has_role(%s,%s,'MEMBER')", (role, owner)
                ).fetchone()[0]:
                    raise AssertionError(f"{role} can reach object owner {owner}")

    check("API roles have no runtime-group or object-owner membership path", no_api_path_to_runtime_or_owners)

    def authenticator_role_switches_only_to_api_roles() -> None:
        for role in ("anon", "authenticated", "service_role"):
            allowed = conn.execute(
                "SELECT pg_has_role('authenticator',%s,'SET')", (role,)
            ).fetchone()[0]
            if not allowed:
                raise AssertionError(f"authenticator cannot SET ROLE {role}")
        if conn.execute(
            "SELECT pg_has_role('authenticator','lenssync_runtime','SET')"
        ).fetchone()[0]:
            raise AssertionError("authenticator can SET ROLE lenssync_runtime")

    check("Authenticator can switch only to compatibility API roles", authenticator_role_switches_only_to_api_roles)

    def runtime_can_use_staff_function() -> None:
        conn.execute("SET ROLE lenssync_runtime")
        try:
            value = conn.execute("SELECT public.next_staff_id()").fetchone()[0]
            if not re.fullmatch(r"STAFF\d{3,}", value):
                raise AssertionError("runtime function call returned invalid Staff ID")
            # Verify expected reads work, but do not print any account/credential data.
            conn.execute("SELECT count(*) FROM public.user_accounts").fetchone()
            conn.execute("SELECT count(*) FROM public.user_credentials").fetchone()
        finally:
            conn.execute("RESET ROLE")

    check("Runtime role can use approved Staff helper and authentication reads", runtime_can_use_staff_function)

    # Application-level Java LocalDate rules, Spring Security ownership
    # enforcement, hosted Supabase ACLs, and reminder worker delivery are not
    # implemented or reachable through this database-only migration test.
    emit("NOT TESTED", "Java LocalDate month-end replacement calculation", "Spring Boot code is outside V001")
    emit("NOT TESTED", "Spring Security per-user ownership/authorization", "application source is not exercised")
    emit("NOT TESTED", "Email delivery and reminder worker scheduling", "application worker is outside V001")
    emit("NOT TESTED", "Hosted Supabase effective privileges/owner", "workflow connects only to local service container")
    emit("NOT TESTED", "Hosted deployment or Supabase CLI dry run", "explicitly out of scope")


def run_v002_test_suite(conn: psycopg.Connection) -> None:
    """Check V002 after V001 in a clean disposable PostgreSQL 17.12 database."""
    def base_schema_is_preserved() -> None:
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT tablename FROM pg_tables WHERE schemaname='public'"
            ).fetchall()
        }
        if tables != TABLES:
            raise AssertionError(f"expected exactly the seven LensSync tables, found {sorted(tables)}")

        primary_keys = {
            row[0]: tuple(row[1])
            for row in conn.execute(
                "SELECT c.relname,array_agg(a.attname ORDER BY k.ordinality) "
                "FROM pg_constraint con "
                "JOIN pg_class c ON c.oid=con.conrelid "
                "CROSS JOIN LATERAL unnest(con.conkey) WITH ORDINALITY AS k(attnum,ordinality) "
                "JOIN pg_attribute a ON a.attrelid=c.oid AND a.attnum=k.attnum "
                "WHERE con.connamespace='public'::regnamespace AND con.contype='p' "
                "GROUP BY c.relname"
            ).fetchall()
        }
        if primary_keys != PK_COLUMNS:
            raise AssertionError("V002 changed the approved primary-key columns")

        foreign_keys = {
            row[0]
            for row in conn.execute(
                "SELECT conname FROM pg_constraint WHERE connamespace='public'::regnamespace AND contype='f'"
            ).fetchall()
        }
        if foreign_keys != FK_NAMES:
            raise AssertionError("V002 changed the approved foreign-key set")

        checks = {
            row[0]
            for row in conn.execute(
                "SELECT conname FROM pg_constraint WHERE connamespace='public'::regnamespace AND contype='c'"
            ).fetchall()
        }
        if checks != CHECK_NAMES:
            raise AssertionError("V002 changed the approved CHECK-constraint set")

    check("V001 seven tables, primary keys, foreign keys, and CHECK constraints remain after V002", base_schema_is_preserved)

    def status_check_includes_deactivated() -> None:
        definition = conn.execute(
            "SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname='user_accounts_status_ck'"
        ).fetchone()
        if not definition or "DEACTIVATED" not in definition[0] or "ARCHIVED" not in definition[0]:
            raise AssertionError("transition status check does not retain ARCHIVED and allow DEACTIVATED")

    check("V002 permits DEACTIVATED while preserving transitional ARCHIVED status", status_check_includes_deactivated)

    def index_contract() -> None:
        indexes = {
            row[0]: row[1]
            for row in conn.execute(
                "SELECT indexname,indexdef FROM pg_indexes WHERE schemaname='public'"
            ).fetchall()
        }
        email = indexes.get("user_accounts_contact_email_global_uq", "")
        staff = indexes.get("user_accounts_single_optical_shop_staff_uq", "")
        if "UNIQUE INDEX" not in email or "WHERE" in email.upper():
            raise AssertionError("global email index is missing or partial")
        normalized_email = re.sub(r"[\s()\"]", "", email).lower()
        if not all(part in normalized_email for part in ("lower", "btrim", "contact_email")):
            raise AssertionError("global email index is not based on lower(btrim(contact_email))")
        predicate = conn.execute(
            "SELECT pg_get_expr(i.indpred,i.indrelid) FROM pg_index i "
            "JOIN pg_class c ON c.oid=i.indexrelid "
            "WHERE c.relname='user_accounts_single_optical_shop_staff_uq'"
        ).fetchone()
        normalized_predicate = re.sub(r"[\s()\"]", "", predicate[0]).lower() if predicate else ""
        if "UNIQUE INDEX" not in staff or "role" not in normalized_predicate or "optical_shop_staff" not in normalized_predicate:
            raise AssertionError("single shared Staff account index is missing or has the wrong predicate")
        if "user_accounts_contact_user_email_uq" in indexes or "user_accounts_optometrist_email_uq" in indexes:
            raise AssertionError("obsolete role-scoped email indexes remain")
        expected_unique_indexes = {
            "contact_lens_one_current_wearing_per_user_uq",
            "notifications_one_pending_reminder_uq",
            "user_accounts_contact_email_global_uq",
            "user_accounts_single_optical_shop_staff_uq",
        }
        actual_project_indexes = {
            name
            for name in indexes
            if name in expected_unique_indexes
            or name in {"user_accounts_contact_user_email_uq", "user_accounts_optometrist_email_uq"}
        }
        if actual_project_indexes != expected_unique_indexes:
            raise AssertionError("V002 changed the approved unique-index set")

    check("V002 global email and single Staff unique indexes", index_contract)

    def compatibility_columns_and_constraint() -> None:
        columns = {
            row[0]: row[1]
            for row in conn.execute(
                "SELECT column_name,column_default FROM information_schema.columns "
                "WHERE table_schema='public' AND table_name='user_accounts'"
            ).fetchall()
        }
        if "must_change_password" not in columns or "false" not in (columns["must_change_password"] or "").lower():
            raise AssertionError("legacy password flag is not retained with FALSE default")
        definition = conn.execute(
            "SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname='user_accounts_staff_fields_ck'"
        ).fetchone()
        if not definition:
            raise AssertionError("Staff legacy-field check is missing")

    check("V002 retains the legacy password field and allows nullable legacy Staff identifiers", compatibility_columns_and_constraint)

    def insert_account(role: str, email: str, status: str) -> None:
        user_id = uuid.uuid4()
        archived_at = datetime.now(timezone.utc) if status in {"ARCHIVED", "DEACTIVATED"} else None
        conn.execute(
            """
            INSERT INTO public.user_accounts
                (user_id, full_name, contact_email, role, account_status, archived_at)
            VALUES (%s,%s,%s,%s,%s,%s)
            """,
            (user_id, "LensSync V002 CI account", email, role, status, archived_at),
        )
        conn.execute(
            "INSERT INTO public.user_credentials(user_id,password_hash) VALUES (%s,%s)",
            (user_id, "ci-only-fake-bcrypt-hash-not-a-password"),
        )

    email = f"v002-{uuid.uuid4().hex}@example.invalid"

    def deactivated_row_accepts_email_and_enforces_global_unique_email() -> None:
        with conn.transaction():
            insert_account("CONTACT_LENS_USER", email, "DEACTIVATED")
            expect_db_error(
                conn,
                "user_accounts_contact_email_normalized_ck",
                "23514",
                "user_accounts_contact_email_normalized_ck",
                lambda c: c.execute(
                    "INSERT INTO public.user_accounts(full_name,contact_email,role,account_status) "
                    "VALUES (%s,%s,'OPTOMETRIST','ACTIVE')",
                    ("LensSync V002 duplicate", email.swapcase()),
                ),
            )
            expect_db_error(
                conn,
                "user_accounts_contact_email_global_uq",
                "23505",
                "user_accounts_contact_email_global_uq",
                lambda c: c.execute(
                    "INSERT INTO public.user_accounts(full_name,contact_email,role,account_status) "
                    "VALUES (%s,%s,'OPTOMETRIST','ACTIVE')",
                    ("LensSync V002 duplicate", email),
                ),
            )

    check("V002 accepts DEACTIVATED accounts and keeps their email globally unique", deactivated_row_accepts_email_and_enforces_global_unique_email)

    staff_email = f"v002-staff-{uuid.uuid4().hex}@example.invalid"

    def single_shared_staff_account_can_have_no_new_legacy_ids() -> None:
        with conn.transaction():
            insert_account("OPTICAL_SHOP_STAFF", staff_email, "DEACTIVATED")
            expect_db_error(
                conn,
                "user_accounts_single_optical_shop_staff_uq",
                "23505",
                "user_accounts_single_optical_shop_staff_uq",
                lambda c: c.execute(
                    "INSERT INTO public.user_accounts(full_name,contact_email,role,account_status) "
                    "VALUES (%s,%s,'OPTICAL_SHOP_STAFF','ACTIVE')",
                    ("LensSync V002 second Staff", f"second-{uuid.uuid4().hex}@example.invalid"),
                ),
            )

    check("V002 permits null legacy Staff IDs and rejects a second shared Staff account", single_shared_staff_account_can_have_no_new_legacy_ids)

    def credential_cardinality_still_exists() -> None:
        triggers = conn.execute(
            "SELECT count(*) FROM pg_trigger WHERE tgrelid IN "
            "('public.user_accounts'::regclass,'public.user_credentials'::regclass) "
            "AND NOT tgisinternal AND tgname IN "
            "('user_accounts_exactly_one_credential_ct','user_credentials_exactly_one_account_ct')"
        ).fetchone()[0]
        if triggers != 2:
            raise AssertionError("V001 deferred account/credential triggers were not preserved")

    check("V002 preserves V001 one-to-one credential triggers", credential_cardinality_still_exists)


def local_connection() -> psycopg.Connection:
    host = os.environ.get("LENSYNC_TEST_PGHOST", "")
    database = os.environ.get("LENSYNC_TEST_PGDATABASE", "")
    if host != EXPECTED_HOST or database != EXPECTED_DB:
        raise RuntimeError("refusing non-local or non-disposable database target")
    connection_options = dict(
        host=host,
        port=int(os.environ.get("LENSYNC_TEST_PGPORT", "5432")),
        dbname=database,
        user="postgres",
        connect_timeout=5,
        sslmode="disable",
        autocommit=True,
    )
    password = os.environ.get("LENSYNC_TEST_PGPASSWORD")
    if password:
        connection_options["password"] = password
    return psycopg.connect(**connection_options)


def write_github_summary() -> None:
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not summary_path:
        return
    lines = ["## LensSync PostgreSQL 17.12 isolated validation", "", "| Result | Check | Detail |", "|---|---|---|"]
    for status, label, detail in results:
        safe_detail = detail.replace("|", "\\|")
        lines.append(f"| {status} | {label} | {safe_detail} |")
    lines.append("")
    Path(summary_path).write_text("\n".join(lines), encoding="utf-8")


def main() -> int:
    include_v002 = os.environ.get("LENSYNC_TEST_INCLUDE_V002") == "1"
    required_migrations = [MIGRATION, MIGRATION_V2] if include_v002 else [MIGRATION]
    required_sources = [V001_SOURCE, V002_SOURCE] if include_v002 else [V001_SOURCE]
    if any(not path.is_file() for path in [*required_migrations, *required_sources, COMPAT_ROLES]):
        emit("FAIL", "Validation inputs available", "migration or compatibility-role script missing")
        write_github_summary()
        return 1

    try:
        for source, deployed in zip(required_sources, required_migrations, strict=True):
            if source.read_bytes() != deployed.read_bytes():
                raise AssertionError(f"source and timestamped migration differ for {deployed.name}")
        emit("PASS", "Timestamped Supabase migration copies match reviewed source files")
    except Exception as exc:
        emit("FAIL", "Timestamped Supabase migration copies match reviewed source files", type(exc).__name__)
        write_github_summary()
        return 1

    try:
        conn = local_connection()
    except Exception as exc:
        emit("FAIL", "Connect to loopback PostgreSQL test service", type(exc).__name__)
        emit("NOT TESTED", "Compatibility-role provisioning", "test service unavailable")
        emit("NOT TESTED", "Execute V001", "test service unavailable")
        emit("NOT TESTED", "Schema, constraints, behavior, and privilege tests", "test service unavailable")
        write_github_summary()
        return 1

    with conn:
        try:
            version = conn.execute("SHOW server_version").fetchone()[0]
            if not version.startswith(EXPECTED_VERSION_PREFIX):
                raise RuntimeError(f"unexpected version {version.split()[0]}")
            emit("PASS", "Connected only to loopback PostgreSQL 17.12", version.split()[0])
        except Exception as exc:
            emit("FAIL", "PostgreSQL 17.12 service check", type(exc).__name__)
            emit("NOT TESTED", "Compatibility-role provisioning", "wrong/unavailable server version")
            emit("NOT TESTED", "Execute V001", "wrong/unavailable server version")
            emit("NOT TESTED", "Schema, constraints, behavior, and privilege tests", "wrong/unavailable server version")
            write_github_summary()
            return 1

        try:
            with conn.transaction():
                run_sql_file(conn, COMPAT_ROLES)
            emit("PASS", "Provision disposable Supabase compatibility roles")
        except Exception as exc:
            state = getattr(exc, "sqlstate", None)
            emit("FAIL", "Provision disposable Supabase compatibility roles", f"{type(exc).__name__}, SQLSTATE {state or 'n/a'}")
            emit("NOT TESTED", "Execute V001", "compatibility-role setup failed")
            emit("NOT TESTED", "Schema, constraints, behavior, and privilege tests", "compatibility-role setup failed")
            write_github_summary()
            return 1

        try:
            with conn.transaction():
                run_sql_file(conn, MIGRATION)
            emit("PASS", "Execute actual V001 in disposable database")
        except Exception as exc:
            state = getattr(exc, "sqlstate", None)
            emit("FAIL", "Execute actual V001 in disposable database", f"{type(exc).__name__}, SQLSTATE {state or 'n/a'}")
            emit("NOT TESTED", "Schema, constraints, behavior, and privilege tests", "migration failed")
            write_github_summary()
            return 1

        if include_v002:
            try:
                with conn.transaction():
                    run_sql_file(conn, MIGRATION_V2)
                emit("PASS", "Execute actual V002 after V001 in disposable database")
            except Exception as exc:
                state = getattr(exc, "sqlstate", None)
                emit("FAIL", "Execute actual V002 after V001", f"{type(exc).__name__}, SQLSTATE {state or 'n/a'}")
                emit("NOT TESTED", "V002 schema and account-rule checks", "V002 execution failed")
                write_github_summary()
                return 1

            try:
                run_v002_test_suite(conn)
            except Exception as exc:
                state = getattr(exc, "sqlstate", None)
                emit("FAIL", "V002 validation test harness completed", f"{type(exc).__name__}, SQLSTATE {state or 'n/a'}")
        else:
            try:
                run_test_suite(conn)
            except Exception as exc:
                state = getattr(exc, "sqlstate", None)
                emit(
                    "FAIL",
                    "Validation test harness completed",
                    f"{type(exc).__name__}, SQLSTATE {state or 'n/a'}",
                )

    write_github_summary()
    failure_count = sum(1 for status, _, _ in results if status == "FAIL")
    print(f"SUMMARY: {sum(1 for s,_,_ in results if s=='PASS')} PASS; {failure_count} FAIL; "
          f"{sum(1 for s,_,_ in results if s=='NOT TESTED')} NOT TESTED", flush=True)
    return 1 if failure_count else 0


if __name__ == "__main__":
    raise SystemExit(main())
