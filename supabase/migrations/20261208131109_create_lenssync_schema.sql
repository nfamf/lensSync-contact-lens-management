-- LensSync UC-01 and UC-02 initial schema
-- Target: Supabase PostgreSQL 17.12
-- Apply once through the migration runner. Do not run directly against Supabase
-- until the schema and deployment settings are approved.
-- This migration creates schema objects only; it inserts no accounts/secrets.

CREATE TABLE public.user_accounts (
    user_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    staff_id text UNIQUE,
    login_username text UNIQUE,
    full_name text NOT NULL,
    contact_email text NOT NULL,
    role text NOT NULL,
    account_status text NOT NULL,
    must_change_password boolean NOT NULL,
    created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    archived_at timestamptz,

    CONSTRAINT user_accounts_role_ck
        CHECK (role IN ('CONTACT_LENS_USER', 'OPTICAL_SHOP_STAFF', 'OPTOMETRIST')),
    CONSTRAINT user_accounts_status_ck
        CHECK (account_status IN ('ACTIVE', 'ARCHIVED')),
    CONSTRAINT user_accounts_staff_fields_ck
        CHECK (
            (role = 'OPTICAL_SHOP_STAFF'
                AND staff_id IS NOT NULL
                AND login_username IS NOT NULL)
            OR
            (role <> 'OPTICAL_SHOP_STAFF'
                AND staff_id IS NULL
                AND login_username IS NULL)
        ),
    CONSTRAINT user_accounts_staff_id_format_ck
        CHECK (staff_id IS NULL OR staff_id ~ '^STAFF[0-9]{3,}$'),
    CONSTRAINT user_accounts_full_name_nonblank_ck
        CHECK (btrim(full_name) <> ''),
    CONSTRAINT user_accounts_login_username_nonblank_ck
        CHECK (login_username IS NULL OR btrim(login_username) <> ''),
    CONSTRAINT user_accounts_contact_email_normalized_ck
        CHECK (
            btrim(contact_email) <> ''
            AND contact_email = lower(btrim(contact_email))
        ),
    CONSTRAINT user_accounts_archive_timestamp_ck
        CHECK (
            (account_status = 'ACTIVE' AND archived_at IS NULL)
            OR
            (account_status = 'ARCHIVED' AND archived_at IS NOT NULL)
        )
);

-- Email uniqueness is role-scoped and case-insensitive. Staff contact_email
-- is intentionally excluded so shop staff may share it.
CREATE UNIQUE INDEX user_accounts_contact_user_email_uq
    ON public.user_accounts (lower(btrim(contact_email)))
    WHERE role = 'CONTACT_LENS_USER';

CREATE UNIQUE INDEX user_accounts_optometrist_email_uq
    ON public.user_accounts (lower(btrim(contact_email)))
    WHERE role = 'OPTOMETRIST';

-- Staff ID contract for Spring Boot:
--   1. Within the Staff-creation transaction, call
--      SELECT public.next_staff_id() and use its returned value as staff_id.
--   2. Do not rely on a staff_id column default and do not add an application-side
--      counter or second ID generator. This schema intentionally has no default.
--   3. Insert the account using the returned value. A failed transaction may
--      consume a sequence value; PostgreSQL sequences do not roll back or recycle.
-- A fresh database's first function call returns STAFF001. nextval is atomic.
CREATE SEQUENCE public.staff_id_seq
    AS bigint
    START WITH 1
    INCREMENT BY 1
    MINVALUE 1
    NO MAXVALUE
    NO CYCLE;

-- Return the next unused Staff identifier. Existing rows, including archived
-- accounts, are checked before returning a candidate. Sequence gaps are valid.
CREATE FUNCTION public.next_staff_id()
RETURNS text
LANGUAGE plpgsql
VOLATILE
AS $$
DECLARE
    v_number bigint;
    v_staff_id text;
BEGIN
    LOOP
        v_number := nextval('public.staff_id_seq'::regclass);
        v_staff_id := 'STAFF' ||
            CASE
                WHEN v_number < 1000 THEN lpad(v_number::text, 3, '0')
                ELSE v_number::text
            END;

        IF NOT EXISTS (
            SELECT 1
            FROM public.user_accounts AS ua
            WHERE ua.staff_id = v_staff_id
        ) THEN
            RETURN v_staff_id;
        END IF;
    END LOOP;
END;
$$;

CREATE TABLE public.user_credentials (
    credential_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id uuid NOT NULL UNIQUE,
    password_hash text NOT NULL,
    password_changed_at timestamptz,

    CONSTRAINT user_credentials_user_id_fk
        FOREIGN KEY (user_id)
        REFERENCES public.user_accounts (user_id)
        ON DELETE RESTRICT
);

-- A normal UNIQUE FK only guarantees at most one child row. These deferred
-- constraint triggers also require exactly one credential per account at
-- transaction commit, allowing both rows to be inserted in one transaction.
CREATE FUNCTION public.assert_one_credential_for_account(p_user_id uuid)
RETURNS void
LANGUAGE plpgsql
AS $$
DECLARE
    v_locked_user_id uuid;
    v_credential_count bigint;
BEGIN
    SELECT ua.user_id
      INTO v_locked_user_id
      FROM public.user_accounts AS ua
     WHERE ua.user_id = p_user_id
       FOR UPDATE;

    IF NOT FOUND THEN
        RETURN;
    END IF;

    SELECT count(*)
      INTO v_credential_count
      FROM public.user_credentials AS uc
     WHERE uc.user_id = p_user_id;

    IF v_credential_count <> 1 THEN
        RAISE EXCEPTION 'User account % must have exactly one credential row', p_user_id
            USING ERRCODE = '23514',
                  CONSTRAINT = 'user_accounts_exactly_one_credential';
    END IF;
END;
$$;

CREATE FUNCTION public.check_account_credential_cardinality()
RETURNS trigger
LANGUAGE plpgsql
AS $$
DECLARE
    v_user_id uuid;
BEGIN
    IF TG_TABLE_NAME = 'user_accounts' THEN
        IF TG_OP = 'DELETE' THEN
            v_user_id := OLD.user_id;
        ELSE
            v_user_id := NEW.user_id;
        END IF;
    ELSE
        IF TG_OP = 'DELETE' THEN
            v_user_id := OLD.user_id;
        ELSE
            v_user_id := NEW.user_id;
        END IF;

        IF TG_OP = 'UPDATE' AND OLD.user_id IS DISTINCT FROM NEW.user_id THEN
            PERFORM public.assert_one_credential_for_account(OLD.user_id);
        END IF;
    END IF;

    PERFORM public.assert_one_credential_for_account(v_user_id);
    RETURN NULL;
END;
$$;

CREATE CONSTRAINT TRIGGER user_accounts_exactly_one_credential_ct
    AFTER INSERT OR UPDATE OR DELETE ON public.user_accounts
    DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW
    EXECUTE FUNCTION public.check_account_credential_cardinality();

CREATE CONSTRAINT TRIGGER user_credentials_exactly_one_account_ct
    AFTER INSERT OR UPDATE OR DELETE ON public.user_credentials
    DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW
    EXECUTE FUNCTION public.check_account_credential_cardinality();

CREATE TABLE public.contact_lens_records (
    lens_record_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id uuid NOT NULL,
    brand text NOT NULL,
    colour text NOT NULL,
    lens_type text NOT NULL,
    prescription_power numeric(5,2) NOT NULL,
    opening_date date NOT NULL,
    replacement_period text NOT NULL,
    custom_interval_days integer,
    replacement_date date NOT NULL,
    package_expiry_date date,
    wearing_status text NOT NULL,
    record_status text NOT NULL,

    CONSTRAINT contact_lens_records_user_id_fk
        FOREIGN KEY (user_id)
        REFERENCES public.user_accounts (user_id)
        ON DELETE RESTRICT,
    CONSTRAINT contact_lens_records_user_record_uq
        UNIQUE (user_id, lens_record_id),
    CONSTRAINT contact_lens_records_replacement_period_ck
        CHECK (
            replacement_period IN (
                'Daily',
                'Weekly',
                'Bi-weekly',
                'Monthly',
                'Every 3 Months',
                'Every 6 Months',
                'Custom'
            )
        ),
    CONSTRAINT contact_lens_records_custom_days_ck
        CHECK (
            (replacement_period = 'Custom'
                AND custom_interval_days IS NOT NULL
                AND custom_interval_days > 0)
            OR
            (replacement_period <> 'Custom'
                AND custom_interval_days IS NULL)
        ),
    CONSTRAINT contact_lens_records_package_expiry_ck
        CHECK (
            package_expiry_date IS NULL
            OR package_expiry_date > opening_date
        ),
    CONSTRAINT contact_lens_records_replacement_date_ck
        CHECK (replacement_date > opening_date),
    CONSTRAINT contact_lens_records_record_status_ck
        CHECK (record_status IN ('Active', 'Archived')),
    CONSTRAINT contact_lens_records_wearing_status_ck
        CHECK (wearing_status IN ('Currently Wearing', 'Active / Registered')),
    CONSTRAINT contact_lens_records_archived_wearing_ck
        CHECK (
            NOT (
                record_status = 'Archived'
                AND wearing_status = 'Currently Wearing'
            )
        )
);

COMMENT ON COLUMN public.contact_lens_records.replacement_date IS
    'Calculated by Java Spring Boot from opening_date: Daily +1 day; Weekly +7 days; Bi-weekly +14 days; Monthly plusMonths(1); Every 3 Months plusMonths(3); Every 6 Months plusMonths(6); Custom plusDays(custom_interval_days). Java LocalDate plusMonths applies month-end adjustment to the last valid day of the target month. The database checks only that replacement_date is later than opening_date.';

CREATE UNIQUE INDEX contact_lens_one_current_wearing_per_user_uq
    ON public.contact_lens_records (user_id)
    WHERE record_status = 'Active'
      AND wearing_status = 'Currently Wearing';

CREATE TABLE public.usage_replacement_history (
    history_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    lens_record_id uuid NOT NULL,
    event_type text NOT NULL,
    event_date date NOT NULL,
    notes text,
    created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,

    CONSTRAINT usage_replacement_history_lens_record_fk
        FOREIGN KEY (lens_record_id)
        REFERENCES public.contact_lens_records (lens_record_id)
        ON DELETE RESTRICT
);

CREATE TABLE public.monthly_budgets (
    budget_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id uuid NOT NULL,
    month integer NOT NULL,
    year integer NOT NULL,
    budget_amount numeric(10,2) NOT NULL,

    CONSTRAINT monthly_budgets_user_id_fk
        FOREIGN KEY (user_id)
        REFERENCES public.user_accounts (user_id)
        ON DELETE RESTRICT,
    CONSTRAINT monthly_budgets_user_year_month_uq
        UNIQUE (user_id, year, month),
    CONSTRAINT monthly_budgets_month_ck
        CHECK (month BETWEEN 1 AND 12),
    CONSTRAINT monthly_budgets_year_ck
        CHECK (year > 0),
    CONSTRAINT monthly_budgets_amount_ck
        CHECK (budget_amount >= 0)
);

CREATE TABLE public.expense_records (
    expense_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id uuid NOT NULL,
    purchase_date date NOT NULL,
    amount numeric(10,2) NOT NULL,
    item_description text,
    category text,
    notes text,

    CONSTRAINT expense_records_user_id_fk
        FOREIGN KEY (user_id)
        REFERENCES public.user_accounts (user_id)
        ON DELETE RESTRICT,
    CONSTRAINT expense_records_amount_ck
        CHECK (amount > 0)
);

CREATE TABLE public.notifications (
    notification_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id uuid NOT NULL,
    lens_record_id uuid,
    reminder_type text NOT NULL,
    lead_days integer NOT NULL,
    channel text NOT NULL,
    message text NOT NULL,
    scheduled_at timestamptz NOT NULL,
    sent_at timestamptz,
    delivery_status text NOT NULL,
    read_at timestamptz,

    CONSTRAINT notifications_user_id_fk
        FOREIGN KEY (user_id)
        REFERENCES public.user_accounts (user_id)
        ON DELETE RESTRICT,
    CONSTRAINT notifications_owner_lens_fk
        FOREIGN KEY (user_id, lens_record_id)
        REFERENCES public.contact_lens_records (user_id, lens_record_id)
        ON DELETE SET NULL (lens_record_id),
    CONSTRAINT notifications_reminder_type_ck
        CHECK (reminder_type IN ('REPLACEMENT_DATE', 'PACKAGE_EXPIRY_DATE')),
    CONSTRAINT notifications_lead_days_ck
        CHECK (lead_days IN (1, 3)),
    CONSTRAINT notifications_channel_ck
        CHECK (channel IN ('EMAIL', 'IN_APP')),
    CONSTRAINT notifications_delivery_status_ck
        CHECK (delivery_status IN ('PENDING', 'SENT', 'FAILED', 'CANCELLED')),
    CONSTRAINT notifications_pending_lens_ck
        CHECK (delivery_status <> 'PENDING' OR lens_record_id IS NOT NULL),
    CONSTRAINT notifications_read_channel_ck
        CHECK (read_at IS NULL OR channel = 'IN_APP')
);

CREATE UNIQUE INDEX notifications_one_pending_reminder_uq
    ON public.notifications (lens_record_id, reminder_type, lead_days, channel)
    WHERE delivery_status = 'PENDING';

-- Cancel pending reminders when a lens is archived or permanently deleted.
-- The composite FK then detaches only lens_record_id on deletion, retaining
-- notification rows and recipient/event/delivery history.
CREATE FUNCTION public.cancel_pending_notifications_for_lens()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    UPDATE public.notifications AS n
       SET delivery_status = 'CANCELLED'
     WHERE n.lens_record_id = OLD.lens_record_id
       AND n.delivery_status = 'PENDING';

    IF TG_OP = 'DELETE' THEN
        RETURN OLD;
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER contact_lens_archive_cancel_notifications_trg
    BEFORE UPDATE OF record_status ON public.contact_lens_records
    FOR EACH ROW
    WHEN (
        OLD.record_status IS DISTINCT FROM NEW.record_status
        AND NEW.record_status = 'Archived'
    )
    EXECUTE FUNCTION public.cancel_pending_notifications_for_lens();

CREATE TRIGGER contact_lens_delete_cancel_notifications_trg
    BEFORE DELETE ON public.contact_lens_records
    FOR EACH ROW
    EXECUTE FUNCTION public.cancel_pending_notifications_for_lens();

-- Backend-only database access. The API-facing roles must not access LensSync
-- records or execute helper functions through the exposed public Data API.
-- The runtime role is a NOLOGIN privilege group; provision a separate LOGIN
-- role securely and grant it membership outside this migration.
CREATE ROLE lenssync_runtime
    NOLOGIN
    INHERIT
    NOSUPERUSER
    NOCREATEDB
    NOCREATEROLE
    NOREPLICATION
    NOBYPASSRLS;

DO $lenssync_runtime_connect$
BEGIN
    EXECUTE format(
        'GRANT CONNECT ON DATABASE %I TO lenssync_runtime',
        current_database()
    );
END;
$lenssync_runtime_connect$;

REVOKE CREATE ON SCHEMA public
FROM PUBLIC, anon, authenticated, service_role;

GRANT USAGE ON SCHEMA public TO lenssync_runtime;

REVOKE ALL PRIVILEGES ON TABLE
    public.user_accounts,
    public.user_credentials,
    public.contact_lens_records,
    public.usage_replacement_history,
    public.monthly_budgets,
    public.expense_records,
    public.notifications
FROM PUBLIC, anon, authenticated, service_role;

REVOKE ALL PRIVILEGES ON SEQUENCE public.staff_id_seq
FROM PUBLIC, anon, authenticated, service_role;

REVOKE ALL PRIVILEGES ON FUNCTION public.next_staff_id()
FROM PUBLIC, anon, authenticated, service_role;
REVOKE ALL PRIVILEGES ON FUNCTION public.assert_one_credential_for_account(uuid)
FROM PUBLIC, anon, authenticated, service_role;
REVOKE ALL PRIVILEGES ON FUNCTION public.check_account_credential_cardinality()
FROM PUBLIC, anon, authenticated, service_role;
REVOKE ALL PRIVILEGES ON FUNCTION public.cancel_pending_notifications_for_lens()
FROM PUBLIC, anon, authenticated, service_role;

GRANT SELECT, INSERT, UPDATE ON TABLE public.user_accounts
TO lenssync_runtime;
GRANT SELECT, INSERT, UPDATE ON TABLE public.user_credentials
TO lenssync_runtime;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.contact_lens_records
TO lenssync_runtime;
GRANT SELECT, INSERT ON TABLE public.usage_replacement_history
TO lenssync_runtime;
GRANT SELECT, INSERT, UPDATE ON TABLE public.monthly_budgets
TO lenssync_runtime;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.expense_records
TO lenssync_runtime;
GRANT SELECT, INSERT, UPDATE ON TABLE public.notifications
TO lenssync_runtime;

GRANT USAGE ON SEQUENCE public.staff_id_seq TO lenssync_runtime;

GRANT EXECUTE ON FUNCTION public.next_staff_id()
TO lenssync_runtime;
-- The deferred trigger function calls this ordinary helper as the invoker.
GRANT EXECUTE ON FUNCTION public.assert_one_credential_for_account(uuid)
TO lenssync_runtime;

