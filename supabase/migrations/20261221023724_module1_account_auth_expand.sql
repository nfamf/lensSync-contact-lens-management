-- LensSync Module 1 account/authentication schema expansion.
-- PostgreSQL 17. This is an expand migration intended to remain compatible
-- with the currently deployed backend while Phase 3 is implemented.
-- It does not delete or rewrite account rows, credentials, UUIDs, or FKs.
--
-- Before changing the database, inspect and resolve any preflight failure
-- without deleting or merging accounts. This migration must not be applied
-- until the live schema and data have been reviewed.

DO $$
BEGIN
    IF to_regclass('public.user_accounts') IS NULL
       OR to_regclass('public.user_credentials') IS NULL THEN
        RAISE EXCEPTION 'LensSync account tables are missing; refusing Module 1 migration';
    END IF;

    IF (SELECT count(*) FROM public.user_accounts
         WHERE role = 'OPTICAL_SHOP_STAFF') > 1 THEN
        RAISE EXCEPTION 'Multiple legacy Optical Shop Staff accounts exist; migration stopped without changing data';
    END IF;

    IF EXISTS (
        SELECT 1
          FROM public.user_accounts
         GROUP BY lower(btrim(contact_email))
        HAVING count(*) > 1
    ) THEN
        RAISE EXCEPTION 'Duplicate normalized emails exist across roles; migration stopped without changing data';
    END IF;

    IF EXISTS (
        SELECT 1
          FROM public.user_accounts AS ua
          LEFT JOIN public.user_credentials AS uc ON uc.user_id = ua.user_id
         GROUP BY ua.user_id
        HAVING count(uc.credential_id) <> 1
    ) OR EXISTS (
        SELECT 1
          FROM public.user_credentials AS uc
          LEFT JOIN public.user_accounts AS ua ON ua.user_id = uc.user_id
         WHERE ua.user_id IS NULL
    ) THEN
        RAISE EXCEPTION 'Account/credential cardinality is inconsistent; migration stopped without changing data';
    END IF;
END;
$$;

-- Keep both the old ARCHIVED value and the new DEACTIVATED value during the
-- backend transition. V003 (after Phase 3) contracts this to ACTIVE and
-- DEACTIVATED only. Existing archived rows and timestamps are preserved here.
ALTER TABLE public.user_accounts
    DROP CONSTRAINT user_accounts_status_ck;

ALTER TABLE public.user_accounts
    ADD CONSTRAINT user_accounts_status_ck
    CHECK (account_status IN ('ACTIVE', 'ARCHIVED', 'DEACTIVATED'));

ALTER TABLE public.user_accounts
    DROP CONSTRAINT user_accounts_archive_timestamp_ck;

ALTER TABLE public.user_accounts
    ADD CONSTRAINT user_accounts_archive_timestamp_ck
    CHECK (
        (account_status = 'ACTIVE' AND archived_at IS NULL)
        OR
        (account_status IN ('ARCHIVED', 'DEACTIVATED') AND archived_at IS NOT NULL)
    );

-- The shop has one shared Staff account. Existing Staff ID/Login ID values
-- remain intact as legacy data, but new application code may leave those
-- legacy columns NULL. They are not authentication identifiers after Phase 3.
ALTER TABLE public.user_accounts
    DROP CONSTRAINT user_accounts_staff_fields_ck;

ALTER TABLE public.user_accounts
    ADD CONSTRAINT user_accounts_staff_fields_ck
    CHECK (
        role = 'OPTICAL_SHOP_STAFF'
        OR (staff_id IS NULL AND login_username IS NULL)
    );

CREATE UNIQUE INDEX user_accounts_single_optical_shop_staff_uq
    ON public.user_accounts (role)
    WHERE role = 'OPTICAL_SHOP_STAFF';

-- All roles authenticate by email. The unique index covers Active and
-- Deactivated accounts so a retained account keeps its address and email-only
-- login always resolves to at most one account.
CREATE UNIQUE INDEX user_accounts_contact_email_global_uq
    ON public.user_accounts (lower(btrim(contact_email)));

DROP INDEX public.user_accounts_contact_user_email_uq;
DROP INDEX public.user_accounts_optometrist_email_uq;

-- Preserve compatibility with the current application while it still reads
-- this column. New code omits it and receives FALSE; V003 drops it only after
-- Phase 3 is deployed and no running backend depends on the column.
ALTER TABLE public.user_accounts
    ALTER COLUMN must_change_password SET DEFAULT FALSE;

