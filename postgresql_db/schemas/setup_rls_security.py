"""
RDS PostgreSQL Role-Based Access Control & Row-Level Security (RLS) Setup for the Travel Management backend.

Implements two complementary database security controls on AWS RDS PostgreSQL:
1. Role-based access (`NOLOGIN` permission roles granted to `app_backend`):
   - `travel_reader`, `travel_writer`   (booking / navan data)
   - `flight_reader`, `flight_writer`   (flight search, saved options, booking sessions)
   - `expense_reader`, `expense_writer` (receipts, stipends)
   - `notification_reader`, `notification_writer`
2. Row-Level Security (RLS) policies driven by verified context variables set by the backend
   (`app.user_id`, `app.is_super_admin`; see `postgresql_db.database.set_rls_context`).

Policies stay permissive when no user context is present and `app.rls_strict` is not true, so
startup, migrations, background jobs (Navan sync, flight collector) and public token endpoints keep working.

Intentionally NOT covered by owner-based RLS (reference / shared data): users, roles, user_roles, navigation_items,
permission_*, mcp_tools, role_*_permissions, audit_logs, system_logs, login_activity_logs, app_settings,
workflow_assignments, travel_events, event_attendees, event_schedule_items, travel_budgets, budget_line_items,
travel_special_coverages, special_luggage_manifests, drone_combat_gear, travel_vehicles, vehicle_spec_catalog,
executive_profiles, loyalty_programs, ai_travel_conversations, ai_travel_messages, screen_scraper_logs.
"""

import asyncio
import logging
import os
from postgresql_db.database import close_pool, create_pool, get_pool

logger = logging.getLogger(__name__)


RLS_ROLES_AND_GRANTS_SQL = """
DO $$
BEGIN
    -- 1. Create database NOLOGIN permission roles
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'travel_reader') THEN
        CREATE ROLE travel_reader NOLOGIN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'travel_writer') THEN
        CREATE ROLE travel_writer NOLOGIN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'flight_reader') THEN
        CREATE ROLE flight_reader NOLOGIN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'flight_writer') THEN
        CREATE ROLE flight_writer NOLOGIN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'expense_reader') THEN
        CREATE ROLE expense_reader NOLOGIN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'expense_writer') THEN
        CREATE ROLE expense_writer NOLOGIN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'notification_reader') THEN
        CREATE ROLE notification_reader NOLOGIN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'notification_writer') THEN
        CREATE ROLE notification_writer NOLOGIN;
    END IF;
EXCEPTION
    WHEN insufficient_privilege THEN
        RAISE NOTICE 'Skipping CREATE ROLE (account lacks CREATEROLE privilege on RDS); continuing with RLS policies.';
END $$;

-- Grant schema usage and table privileges to the permission roles (single pass over a static table map)
DO $$
DECLARE
    grant_map text[][] := ARRAY[
        ['travel_bookings', 'travel_reader', 'travel_writer'],
        ['navan_bookings', 'travel_reader', 'travel_writer'],
        ['navan_expenses', 'expense_reader', 'expense_writer'],
        ['flight_searches', 'flight_reader', 'flight_writer'],
        ['saved_flight_options', 'flight_reader', 'flight_writer'],
        ['flight_booking_sessions', 'flight_reader', 'flight_writer'],
        ['flight_booking_segments', 'flight_reader', 'flight_writer'],
        ['flight_booking_audit_logs', 'flight_reader', 'flight_writer'],
        ['travel_receipts', 'expense_reader', 'expense_writer'],
        ['traveler_stipends', 'expense_reader', 'expense_writer'],
        ['notifications', 'notification_reader', 'notification_writer']
    ];
    i int;
BEGIN
    GRANT USAGE ON SCHEMA public TO
        travel_reader, travel_writer, flight_reader, flight_writer,
        expense_reader, expense_writer, notification_reader, notification_writer;

    FOR i IN 1 .. array_length(grant_map, 1) LOOP
        IF to_regclass('public.' || grant_map[i][1]) IS NOT NULL THEN
            EXECUTE format('GRANT SELECT ON public.%I TO %I', grant_map[i][1], grant_map[i][2]);
            EXECUTE format('GRANT INSERT, UPDATE, DELETE ON public.%I TO %I', grant_map[i][1], grant_map[i][3]);
        END IF;
    END LOOP;

    IF to_regclass('public.notifications_id_seq') IS NOT NULL THEN
        GRANT USAGE, SELECT ON SEQUENCE public.notifications_id_seq TO notification_writer;
    END IF;

    -- Assign permission roles to app_backend (if present) and ensure NOBYPASSRLS
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'app_backend') THEN
        GRANT travel_reader, travel_writer, flight_reader, flight_writer,
              expense_reader, expense_writer, notification_reader, notification_writer
        TO app_backend;
        BEGIN
            ALTER ROLE app_backend NOBYPASSRLS;
        EXCEPTION
            WHEN insufficient_privilege THEN
                RAISE NOTICE 'Skipping ALTER ROLE app_backend NOBYPASSRLS (requires rds_superuser).';
        END;
    END IF;
EXCEPTION
    WHEN undefined_object OR insufficient_privilege THEN
        RAISE NOTICE 'Skipping role grants due to role/privilege constraints on current connection.';
END $$;
"""


RLS_FUNCTIONS_SQL = """
-- Helper: safely parse current_setting('app.user_id', true) into UUID without throwing on empty/'*'
CREATE OR REPLACE FUNCTION public.current_app_user_id()
RETURNS uuid
LANGUAGE plpgsql
STABLE
PARALLEL SAFE
AS $func$
DECLARE
    raw_val text;
BEGIN
    raw_val := NULLIF(btrim(current_setting('app.user_id', true)), '');
    IF raw_val IS NULL OR raw_val = '*' THEN
        RETURN NULL;
    END IF;
    RETURN raw_val::uuid;
EXCEPTION
    WHEN invalid_text_representation THEN
        RETURN NULL;
END;
$func$;

-- Helper: lower-cased email of the verified current user (bypasses users RLS, if any, via SECURITY DEFINER)
CREATE OR REPLACE FUNCTION public.travel_rls_current_email()
RETURNS text
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = public
AS $func$
    SELECT lower(u.email) FROM public.users u WHERE u.id = public.current_app_user_id();
$func$;

-- Helper: super admin / operational travel role / background worker (no user context, non-strict mode)
CREATE OR REPLACE FUNCTION public.travel_rls_is_elevated(p_user_id uuid)
RETURNS boolean
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = public
AS $func$
DECLARE
    raw_user text;
    strict_mode boolean;
    super_ctx boolean;
    has_elevated boolean;
BEGIN
    raw_user := NULLIF(btrim(current_setting('app.user_id', true)), '');
    strict_mode := COALESCE(NULLIF(btrim(current_setting('app.rls_strict', true)), '')::boolean, false);
    super_ctx := COALESCE(NULLIF(btrim(current_setting('app.is_super_admin', true)), '')::boolean, false);

    IF super_ctx THEN
        RETURN true;
    END IF;

    -- Internal background loops/migrations/public token endpoints: no request user and strict mode off
    IF raw_user IS NULL AND NOT strict_mode THEN
        RETURN true;
    END IF;

    IF p_user_id IS NULL THEN
        RETURN false;
    END IF;

    SELECT EXISTS (
        SELECT 1 FROM public.users u
        WHERE u.id = p_user_id
          AND u.is_active = true
          AND u.deleted_at IS NULL
          AND u.is_super_admin = true
    ) INTO has_elevated;

    IF has_elevated THEN
        RETURN true;
    END IF;

    SELECT EXISTS (
        SELECT 1
        FROM public.user_roles ur
        JOIN public.roles r ON r.id = ur.role_id
        WHERE ur.user_id = p_user_id
          AND ur.is_active = true
          AND r.is_active = true
          AND r.deleted_at IS NULL
          AND r.code IN (
              'SUPER_ADMIN', 'ADMIN', 'EXECUTIVE', 'CEO', 'MANAGER',
              'TRAVEL_ADMIN', 'TRAVEL_MANAGER', 'TRAVEL_COORDINATOR',
              'EXECUTIVE_ASSISTANT', 'TREASURY', 'ACCOUNTS_PAYABLE', 'STAFF_ACCT'
          )
    ) INTO has_elevated;

    RETURN COALESCE(has_elevated, false);
END;
$func$;
"""


_ME = "public.current_app_user_id()"
_ELEVATED = "public.travel_rls_is_elevated(public.current_app_user_id())"
_MY_EMAIL = "public.travel_rls_current_email()"


def _table_policies_sql(table: str, prefix: str, using_expr: str, check_expr: str | None = None) -> str:
    """Build idempotent FORCE-RLS SELECT/INSERT/UPDATE/DELETE policies for one table, guarded by to_regclass."""
    check_expr = check_expr or using_expr
    return f"""
DO $$
BEGIN
    IF to_regclass('public.{table}') IS NOT NULL THEN
        ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY;
        ALTER TABLE public.{table} FORCE ROW LEVEL SECURITY;

        DROP POLICY IF EXISTS {prefix}_select ON public.{table};
        CREATE POLICY {prefix}_select ON public.{table} FOR SELECT TO PUBLIC
        USING ({using_expr});

        DROP POLICY IF EXISTS {prefix}_insert ON public.{table};
        CREATE POLICY {prefix}_insert ON public.{table} FOR INSERT TO PUBLIC
        WITH CHECK ({check_expr});

        DROP POLICY IF EXISTS {prefix}_update ON public.{table};
        CREATE POLICY {prefix}_update ON public.{table} FOR UPDATE TO PUBLIC
        USING ({using_expr})
        WITH CHECK ({check_expr});

        DROP POLICY IF EXISTS {prefix}_delete ON public.{table};
        CREATE POLICY {prefix}_delete ON public.{table} FOR DELETE TO PUBLIC
        USING ({using_expr});
    END IF;
END $$;
"""


def _parent_expr(parent: str, fk: str) -> str:
    # The parent's own RLS applies inside the subquery; parents never reference their children (no recursion).
    return f"public.travel_rls_is_elevated({_ME}) OR EXISTS (SELECT 1 FROM public.{parent} p WHERE p.id = {fk})"


_OWNER_ID = f"user_id = {_ME} OR {_ELEVATED}"

_NOTIFICATION_MATCH = """user_id = '*'
            OR user_id = NULLIF(current_setting('app.user_id', true), '')
            OR COALESCE(NULLIF(current_setting('app.is_super_admin', true), '')::boolean, false) = true
            OR (
                NULLIF(current_setting('app.user_id', true), '') IS NULL
                AND COALESCE(NULLIF(current_setting('app.rls_strict', true), '')::boolean, false) = false
            )"""

RLS_POLICIES_SQL = "\n".join(
    [
        # Flights: direct owner column user_id (NULL owner rows are visible to elevated/background only)
        _table_policies_sql("flight_searches", "rls_flight_searches", _OWNER_ID),
        _table_policies_sql("saved_flight_options", "rls_saved_flights", _OWNER_ID),
        _table_policies_sql("flight_booking_sessions", "rls_flight_sessions", _OWNER_ID),
        # Children derive access from flight_booking_sessions
        _table_policies_sql(
            "flight_booking_segments", "rls_flight_segments", _parent_expr("flight_booking_sessions", "session_id")
        ),
        _table_policies_sql(
            "flight_booking_audit_logs", "rls_flight_audit", _parent_expr("flight_booking_sessions", "session_id")
        ),
        # Receipts / stipends / navan: owner by user_id or by the owner's email on the record
        _table_policies_sql(
            "travel_receipts",
            "rls_travel_receipts",
            f"user_id = {_ME} OR lower(user_email) = {_MY_EMAIL} OR {_ELEVATED}",
        ),
        _table_policies_sql(
            "traveler_stipends",
            "rls_traveler_stipends",
            f"user_id = {_ME} OR lower(recipient_email) = {_MY_EMAIL} OR {_ELEVATED}",
        ),
        _table_policies_sql(
            "navan_expenses", "rls_navan_expenses", f"lower(user_email) = {_MY_EMAIL} OR {_ELEVATED}"
        ),
        _table_policies_sql(
            "navan_bookings",
            "rls_navan_bookings",
            f"lower(traveler_email) = {_MY_EMAIL} OR lower(booker_email) = {_MY_EMAIL} OR {_ELEVATED}",
        ),
        # Executive itineraries: traveler, or the executive's assigned EA (delegation via executive_profiles)
        _table_policies_sql(
            "travel_bookings",
            "rls_travel_bookings",
            f"lower(traveler_email) = {_MY_EMAIL} OR {_ELEVATED} "
            f"OR EXISTS (SELECT 1 FROM public.executive_profiles ep "
            f"WHERE lower(ep.email) = lower(travel_bookings.traveler_email) "
            f"AND lower(ep.assigned_ea_email) = {_MY_EMAIL})",
        ),
        # Notifications: same rules as the shared portal policies (user_id is a text column, '*' = broadcast)
        f"""
DO $$
BEGIN
    IF to_regclass('public.notifications') IS NOT NULL THEN
        ALTER TABLE public.notifications ENABLE ROW LEVEL SECURITY;
        ALTER TABLE public.notifications FORCE ROW LEVEL SECURITY;

        DROP POLICY IF EXISTS read_received_notifications ON public.notifications;
        CREATE POLICY read_received_notifications ON public.notifications FOR SELECT TO PUBLIC
        USING ({_NOTIFICATION_MATCH});

        DROP POLICY IF EXISTS insert_notifications ON public.notifications;
        CREATE POLICY insert_notifications ON public.notifications FOR INSERT TO PUBLIC
        WITH CHECK (user_id IS NOT NULL AND btrim(user_id) <> '');

        DROP POLICY IF EXISTS update_received_notifications ON public.notifications;
        CREATE POLICY update_received_notifications ON public.notifications FOR UPDATE TO PUBLIC
        USING ({_NOTIFICATION_MATCH})
        WITH CHECK ({_NOTIFICATION_MATCH});

        DROP POLICY IF EXISTS delete_received_notifications ON public.notifications;
        CREATE POLICY delete_received_notifications ON public.notifications FOR DELETE TO PUBLIC
        USING ({_NOTIFICATION_MATCH});
    END IF;
END $$;
""",
    ]
)

RLS_FUNCTIONS_AND_POLICIES_SQL = RLS_FUNCTIONS_SQL + "\n" + RLS_POLICIES_SQL


async def ensure_rls_security(conn=None) -> None:
    """Apply RDS PostgreSQL permission roles and Row-Level Security (RLS) policies idempotently."""
    if conn is not None:
        await conn.execute(RLS_ROLES_AND_GRANTS_SQL)
        await conn.execute(RLS_FUNCTIONS_AND_POLICIES_SQL)
        return

    pool = get_pool()
    async with pool.acquire() as acquired_conn:
        await acquired_conn.execute(RLS_ROLES_AND_GRANTS_SQL)
        await acquired_conn.execute(RLS_FUNCTIONS_AND_POLICIES_SQL)


if __name__ == "__main__":
    from dotenv import load_dotenv

    load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), ".env"))
    load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), ".env.local"), override=True)

    async def _main():
        await create_pool()
        try:
            await ensure_rls_security()
            print("RDS PostgreSQL permission roles and RLS policies applied successfully.")
        finally:
            await close_pool()

    asyncio.run(_main())
