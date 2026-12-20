# LensSync PostgreSQL Migration Report

**Target database:** Supabase PostgreSQL 17.12 (verified by the project owner).  
**Migration:** `database/migrations/V001__create_lenssync_schema.sql`  
**Execution status:** No SQL was executed against hosted Supabase. The owner previously reported a successful migration list and dry run before the security changes. Post-change CLI checks could not connect from this sandbox (`EACCES`); see validation below. Package expiry remains nullable as approved. **Not ready for deployment** until post-change remote preflight and role checks are completed. An isolated PostgreSQL 17 runtime test was unavailable.

## Final database security implementation

Both migration files now include the security configuration and remain byte-for-byte identical. They retain exactly the seven approved tables, all existing keys/constraints/indexes/triggers, and the confirmed business rules. `package_expiry_date` remains nullable; when present, its CHECK requires it to be later than `opening_date`.

A `NOLOGIN` `lenssync_runtime` group role is created with no superuser, database/role creation, replication, or RLS bypass attributes. It receives CONNECT and public-schema USAGE, but no schema CREATE, table ownership, TRUNCATE, or sequence alteration privileges. The migration also revokes `CREATE` on `public` from `PUBLIC`, `anon`, `authenticated`, and `service_role`. The migration owner remains the owner of schema objects.

The migration revokes all privileges on all seven application tables and `staff_id_seq` from `PUBLIC`, `anon`, `authenticated`, and `service_role`. It also revokes EXECUTE on all four LensSync helper/trigger functions from those principals. This removes PUBLIC's default function execution for sensitive helpers and does not depend on RLS. The backend group receives operation-specific table DML, sequence USAGE, and EXECUTE only on `next_staff_id()` and `assert_one_credential_for_account(uuid)`, which is called by the deferred credential trigger. Trigger functions have no runtime EXECUTE grant; their internal reads/updates are covered by runtime table privileges. `user_credentials` and `password_hash` are inaccessible to Data API roles; they remain readable only to the trusted backend role for BCrypt authentication. The Spring API must still omit hashes from all response DTOs.

### Role and privilege matrix

| Object | `lenssync_runtime` | Data API roles and `PUBLIC` |
|---|---|---|
| Database | CONNECT | No LensSync-specific grant |
| `public` schema | USAGE; no CREATE | CREATE revoked; no LensSync object access granted |
| `user_accounts` | SELECT, INSERT, UPDATE | REVOKE ALL |
| `user_credentials` | SELECT, INSERT, UPDATE for server-side authentication and credential lifecycle | REVOKE ALL |
| `contact_lens_records` | SELECT, INSERT, UPDATE, DELETE | REVOKE ALL |
| `usage_replacement_history` | SELECT, INSERT | REVOKE ALL |
| `monthly_budgets` | SELECT, INSERT, UPDATE | REVOKE ALL |
| `expense_records` | SELECT, INSERT, UPDATE, DELETE | REVOKE ALL |
| `notifications` | SELECT, INSERT, UPDATE (including trigger cancellation); no DELETE | REVOKE ALL |
| `staff_id_seq` | USAGE for `nextval` | REVOKE ALL |
| `next_staff_id()` | EXECUTE; reads `user_accounts.staff_id` and calls `nextval` as invoker | REVOKE EXECUTE |
| `assert_one_credential_for_account(uuid)` | EXECUTE; called by deferred trigger helper; table reads/row locks are covered by table DML | REVOKE EXECUTE |
| Credential-cardinality and notification trigger functions | No direct execute grant to runtime; trigger effects use runtime table privileges | REVOKE EXECUTE |

The privilege choices cover the migration's dependencies: `next_staff_id()` reads Staff IDs and calls `nextval`; the deferred credential trigger calls the ordinary `assert_one_credential_for_account(uuid)` helper, so runtime receives EXECUTE on that helper; credential-cardinality triggers lock/read account and credential rows; lens archive/delete triggers update pending notifications; foreign keys are enforced by PostgreSQL without granting the application REFERENCES or object ownership. Runtime DML permits invoker-rights triggers to read/lock affected rows and update notifications. PostgreSQL requires EXECUTE when a trigger is created, which the migration owner has; runtime does not receive direct EXECUTE on trigger functions. [PostgreSQL 17 CREATE TRIGGER](https://www.postgresql.org/docs/17/sql-createtrigger.html) Runtime cannot delete accounts/credentials/history/notifications, change schema objects, or reset the Staff sequence.

### Login-role provisioning plan

The migration deliberately creates no LOGIN role and contains no password. After deployment, a privileged operator should provision a separate `lenssync_backend_login` role with LOGIN and INHERIT, no elevated attributes, and a password sourced/set through the approved secret-management workflow. Then grant membership in `lenssync_runtime`. Store its connection details only in the deployment secret store; keep the migration connection identity separate from the application identity. The deployment identity executing `CREATE ROLE` needs PostgreSQL CREATEROLE or superuser authority; do not grant CREATEROLE to the runtime role. The role name must not already exist with conflicting attributes.

### RLS and Data API boundary

React communicates only with Spring Boot; Spring Security derives the owner from the authenticated principal and scopes reads/writes. RLS is not required for this direct-JDBC app path because browser/API roles have no table/function privileges. Do not grant Data API roles access to these objects. If Data API access is later approved, design RLS policies for its identity model first; the custom Spring Security principal is not automatically mapped to `auth.uid()`. [Supabase API security](https://supabase.com/docs/guides/api/securing-your-api)

### Validation status

Static review covers PostgreSQL 17 syntax and privilege dependencies, including NOLOGIN role attributes, database/schema/object grants, deferred constraint triggers, and column-specific `ON DELETE SET NULL`. The local runtime has no `psql`, `postgres`/`initdb`, or Docker executable, so an isolated PostgreSQL 17 execution test is unavailable. The owner previously reported a successful dry run before these privilege changes. Post-change `supabase migration list` and `supabase db push --dry-run` were attempted with the configured Session Pooler URL, but this sandbox denied outbound access (`EACCES`); neither connected nor executed SQL. Rerun them from a network-enabled owner environment before deployment.
## Supabase migration preparation review

- Updated both migration files with backend-only privileges. They are byte-for-byte identical. SHA-256 for both: `53EC092A13F7F55F58F16DBBB3AA02913F1A147F2914FE8A9CDE52F22837DE6F`. The original path remains intact.
- The requested `supabase/config.json` is absent; `supabase/config.jsonc` is present and supported by the installed project-local Supabase CLI 3.5.0. Version was confirmed from `node_modules/supabase/package.json` and `package-lock.json`. The CLI's `--version` command did not complete because its telemetry write under `C:\Users\USER\.supabase` was denied by the workspace sandbox. The owner had previously completed migration-list and dry-run checks; the post-change rechecks from this turn were blocked before connecting as described above. Supabase documents JSONC support starting in CLI 3.4.0. [Supabase config formats](https://supabase.com/docs/guides/local-development/cli/config-formats)
- `config.jsonc` specifies `db.major_version: 17`, migrations enabled, API enabled, and `public` in `api.schemas`, consistent with PostgreSQL 17.12. `auto_expose_new_tables` is commented out. Effective privileges can also be inherited through role memberships and must be confirmed in the hosted project; the migration explicitly revokes direct ACL grants from the named Data API roles and `PUBLIC` on its objects. [Supabase API security](https://supabase.com/docs/guides/api/securing-your-api)
- Authentication and seed settings: `auth.enabled` and `auth.enable_signup` are true for the local stack started from this config. They do not change hosted settings merely because the file exists or because a database migration is pushed. In CLI v3, `supabase config push` applies declared project settings remotely; do not run it without separate approval because it can change hosted Auth/Data API settings. `seed.enabled` and `./seed.sql` apply to local reset; `db push` does not include seed unless `--include-seed` is passed. The referenced `supabase/seed.sql` is missing. No seed file was deleted or created and no reset was run. [Supabase config as code](https://supabase.com/docs/guides/local-development/config-as-code) [Supabase db push](https://supabase.com/docs/reference/cli/supabase-db-push)
- Static review confirms that the migration uses PostgreSQL 17-compatible constructs: `gen_random_uuid()`, partial unique indexes, PL/pgSQL functions, deferred constraint triggers, trigger `WHEN` conditions, database/schema/object GRANT and REVOKE statements, and the column-specific `ON DELETE SET NULL (lens_record_id)` action. Object creation order satisfies declared dependencies; the composite notification FK has a matching unique key. SQL was not parsed by execution. CLI list/dry-run checks were attempted post-change but blocked before connection by sandbox network policy (`EACCES`).
- The migration defines exactly seven tables: `user_accounts`, `user_credentials`, `contact_lens_records`, `usage_replacement_history`, `monthly_budgets`, `expense_records`, and `notifications`. Keys, FKs, unique indexes/constraints, checks, staff sequence/function, credential-cardinality triggers, and notification cancellation triggers are summarized below.

### Remaining deployment blockers

1. **Post-change remote preflight:** rerun `supabase migration list` and `supabase db push --dry-run` with the confirmed LensSync Session Pooler URL from a network-enabled owner environment. Confirm the target project and pending migration list before deployment. The post-change checks did not connect from this sandbox.
2. **Hosted role and effective privilege check:** confirm `lenssync_runtime` does not already exist with conflicting attributes, verify the migration identity has `CREATEROLE` (or equivalent approved authority), and review effective privileges including inherited memberships. Provision a separate LOGIN role securely and grant it membership in `lenssync_runtime`; do not use `postgres` as the application account.
3. **PostgreSQL 17 execution validation:** an isolated server/runtime was unavailable here. Static review is not a substitute for executing the migration against an isolated PostgreSQL 17.12 instance.

Package expiry is resolved by the latest decision and matches the optional (`0..1`) Class Diagram. The database design report was updated; the SRS and diagram files were not changed. Supabase Auth signup and missing seed are follow-ups, not blockers to this schema migration itself: keep Supabase Auth unused for LensSync and do not push config until hosted settings are reviewed. A local reset workflow needs the configured seed file or an approved seed-config change.

## Design review

I reread `docs/LensSync_Final_Database_Design.md` and checked the migration against its seven tables, keys, ownership relationships, constraints, indexes, Staff ID generator, and notification lifecycle. The migration creates no user accounts and contains no bootstrap or temporary plain-text password. Package expiry is nullable and, when supplied, must be later than `opening_date`, matching the confirmed optional (`0..1`) decision. The source migration and timestamped copy both implement this unchanged.

PostgreSQL 17.12 supports a column-specific `ON DELETE SET NULL` action on a composite foreign key. The migration uses this to null only `notifications.lens_record_id`, retaining `notifications.user_id` and the notification history. [PostgreSQL 17 constraint actions](https://www.postgresql.org/docs/17/ddl-constraints.html)

The report records the verified PostgreSQL 17.12 target. The database design report was updated to reflect optional expiry; the SRS and diagrams remain unchanged.

## Tables and primary keys

| Table | Primary key |
|---|---|
| `user_accounts` | `user_id` |
| `user_credentials` | `credential_id` |
| `contact_lens_records` | `lens_record_id` |
| `usage_replacement_history` | `history_id` |
| `monthly_budgets` | `budget_id` |
| `expense_records` | `expense_id` |
| `notifications` | `notification_id` |

UUID primary keys default to PostgreSQL `gen_random_uuid()`. Timestamp fields and defaults are limited to those in the design: account/history creation timestamps use `CURRENT_TIMESTAMP`; archive, password-change, schedule, sent, and read timestamps are retained as specified. No unapproved `updated_at`, currency, summary, or audit tables were added.

## Foreign-key relationships

- `user_credentials.user_id` → `user_accounts.user_id`, unique and restrictive on account deletion.
- `contact_lens_records.user_id` → `user_accounts.user_id`, restrictive.
- `usage_replacement_history.lens_record_id` → `contact_lens_records.lens_record_id`, restrictive to preserve lens history.
- `monthly_budgets.user_id` → `user_accounts.user_id`, restrictive.
- `expense_records.user_id` → `user_accounts.user_id`, restrictive.
- `notifications.user_id` → `user_accounts.user_id`, restrictive.
- `notifications.(user_id, lens_record_id)` → `contact_lens_records.(user_id, lens_record_id)`. When a lens is deleted, only `lens_record_id` is set to NULL; recipient and notification details remain.

The composite notification FK is supported by the unique parent key `(user_id, lens_record_id)`. On a lens archive or delete, a database trigger changes pending notifications to `CANCELLED`. The deletion FK then detaches all retained notifications from the deleted lens. `SENT`, `FAILED`, and `CANCELLED` rows are not deleted.

## Constraints and indexes

- Account role CHECK permits only `CONTACT_LENS_USER`, `OPTICAL_SHOP_STAFF`, and `OPTOMETRIST`; account status is `ACTIVE` or `ARCHIVED`. Staff-only IDs are required only for Staff rows. Archived timestamp consistency, normalized lowercase email, Staff ID format, and the design's nonblank identity checks are enforced.
- Unique constraints cover `staff_id`, `login_username`, one credential per account, `(user_id, lens_record_id)`, and `(user_id, year, month)` for budgets.
- Two partial unique indexes enforce case-insensitive email uniqueness independently for Contact Lens Users and Optometrists. Staff `contact_email` is excluded and may be shared.
- Lens checks cover supported replacement-period values, Custom-only positive days, package expiry after opening when supplied (package expiry is nullable), replacement date after opening, lifecycle/wearing values, and no Archived/Currently Wearing combination. The partial unique index permits only one Active/Currently Wearing record per user.
- `budget_amount` is `NUMERIC(10,2)` in MYR and must be at least zero. Expense `amount` is `NUMERIC(10,2)` in MYR and must be greater than zero.
- `prescription_power` is `NUMERIC(5,2)` with no clinical CHECK or invented range. Java validation uses Optometrist-approved rules.
- Notification checks constrain event, lead time, channel, and `PENDING`/`SENT`/`FAILED`/`CANCELLED` status. A pending row must still reference a lens. The partial unique index permits one pending reminder per lens/event/lead/channel.
- UUID primary keys also create their standard primary-key indexes. No unrelated performance indexes were added beyond indexes described by the design and constraints.

An initially deferred constraint-trigger pair enforces exactly one `user_credentials` row for every account at transaction commit. The Spring service must create the account and its BCrypt credential in the same transaction and return success only after commit. Password changes update the existing hash; there is no password-history storage.

## Staff ID generation

`staff_id_seq` starts at 1, increments by 1, and does not cycle. `next_staff_id()` formats values as `STAFF001`, `STAFF002`, and so on, increasing the digit count after 999 rather than truncating. It checks existing account rows, including archived rows, before returning a candidate. PostgreSQL `nextval` is atomic; values consumed by a failed transaction remain consumed, so gaps are expected and IDs are not recycled. A UNIQUE constraint on `user_accounts.staff_id` remains the final guard.

For a fresh database the first returned ID is `STAFF001`. Spring Boot must explicitly call `SELECT public.next_staff_id()` inside the Staff-creation transaction and insert the returned value into `user_accounts.staff_id`. There is deliberately no column default and no application-side counter. If existing Staff rows are imported before account creation, the function advances through already-used IDs. The migration does not reset the sequence during account archival. An insert failure may consume a number; sequence gaps are expected and do not permit ID reuse.

## Authentication and application behavior

The migration stores only `password_hash`; it does not store or emit temporary passwords, bootstrap secrets, or password history. BCrypt verification, active-account checks, forced first-login password change, role restrictions, owner scoping for expenses, sessions, and the one-time Staff password response remain Spring Boot/Spring Security responsibilities. The first Optometrist is created by the private bootstrap process described in the design, not by this migration.

Java Spring Boot is responsible for calculating `replacement_date` with `LocalDate`, applying the approved rules: Daily `openingDate.plusDays(1)`; Weekly `plusDays(7)`; Bi-weekly `plusDays(14)`; Monthly `plusMonths(1)`; Every 3 Months `plusMonths(3)`; Every 6 Months `plusMonths(6)`; Custom `plusDays(custom_interval_days)`. `LocalDate.plusMonths` adjusts an invalid target month-end to that month's last valid date (for example, a day 31 landing in February). Custom intervals remain positive whole days as constrained by the schema. The migration only checks that the stored replacement date is after opening date; it does not duplicate the business calculation in a trigger. Reminder creation/rescheduling and monthly summary calculation are service/worker behaviors; no stored summary table or extra application table was added.

## Recommended database access and security

The migration creates a dedicated non-owner `lenssync_runtime` NOLOGIN group and applies the least-privilege grants in the matrix above. Provision a separate LOGIN identity outside the migration, keep it non-owner and without elevated attributes, then grant it membership in `lenssync_runtime`. Runtime needs EXECUTE on `public.next_staff_id()` and the ordinary credential-cardinality helper called by the deferred trigger, plus sequence USAGE and table privileges for the functions' SECURITY INVOKER behavior. It receives no direct EXECUTE on trigger functions; trigger execution is established by the migration owner. Do not grant database/schema creation, table ownership, sequence alteration/restart, or superuser privileges to runtime identities.

Do not connect as Supabase's privileged `postgres` account: it has broad project database privileges, so a backend compromise would have a larger impact and could bypass ordinary least-privilege boundaries. Store the connection URL and password in a deployment secret manager or equivalent protected secret injection facility; never commit credentials, put them in React/browser configuration, or print them to logs. Rotate them through deployment configuration. Use TLS and validate the server certificate where the deployment supports it. Supabase recommends a direct connection for persistent backends where network connectivity supports it; otherwise select the appropriate pooler mode for the runtime. [Supabase connection guidance](https://supabase.com/docs/guides/database/connecting-to-postgres) Spring Boot supports externalized configuration, including secret-store integrations such as Vault. [Spring Boot external configuration](https://docs.spring.io/spring-boot/reference/features/external-config.html)

For the chosen architecture—React calls the Spring Boot API, and only the backend connects directly to PostgreSQL—RLS is not required for Spring Security's user/role/ownership enforcement. The backend must scope each read/write by authenticated `user_id` and apply role checks; a shared database role does not identify the end user. Keep PostgreSQL credentials server-side and do not expose these tables through Supabase Data API to browser clients. Never grant `user_credentials` or its `password_hash` column to Data API client roles. Restrict helper-function execution, including `next_staff_id()`, to the backend role. If Data API roles are granted access to any application tables, establish RLS and least-privilege grants first; Supabase documents grants as object-level access control and RLS as row-level access control. [Supabase Data API security](https://supabase.com/docs/guides/api/securing-your-api)

## Recommended deployment commands

These commands use the installed Supabase CLI 3.5.0 `--db-url` option and the confirmed LensSync Session Pooler URL. The migration-list and dry-run commands should be rerun after the SQL changes; they were attempted here but blocked before connecting. The final command applies the migration and must be run only after blockers are resolved and the owner explicitly approves. [Supabase CLI v3 migration guide](https://supabase.com/docs/guides/local-development/cli/migrating-to-v3) [Supabase db push](https://supabase.com/docs/reference/cli/supabase-db-push)

```powershell
# Inject LENSYNC_DATABASE_URL through a protected environment/secret workflow.
# Keep the literal URL out of shell history, logs, source files, and screenshots.
npx supabase migration list --db-url "$env:LENSYNC_DATABASE_URL"
npx supabase db push --dry-run --db-url "$env:LENSYNC_DATABASE_URL"
# Run only after blockers are cleared and the owner explicitly approves:
npx supabase db push --db-url "$env:LENSYNC_DATABASE_URL"
```

Do not run `supabase config push` as part of this migration deployment: it changes hosted settings, including Auth and Data API settings, and has not been approved. Do not pass `--include-seed` to `db push`; no seed data is approved or present. Review the remote target and migration list before applying. Do not use `--yes`; CLI v3 prompts before applying a remote migration by default.

## Remaining issues

### Deployment blockers

- Confirm the target project's migration history and current schema with the read-only `migration list` and dry-run steps above. If these tables already exist outside migration history, do not apply this initial `CREATE TABLE` migration blindly.
- The migration revokes direct ACL access for the named Data API roles and `PUBLIC`; verify effective privileges after deployment, including inherited memberships and object ownership not controlled by this migration.
- Provision the separate Spring Boot LOGIN role and membership securely before application connectivity. The migration creates only the NOLOGIN group and contains no credentials.

### Configuration and implementation follow-ups

- Supabase Auth is not LensSync authentication. Keep React routed only to Spring Boot and do not run `config push` without approval. `auth.enable_signup: true` affects local Auth when the local stack uses this file; hosted Auth settings change only through a deliberate remote config push. The Spring backend must remain the only LensSync authentication entry point.
- `supabase/seed.sql` is absent while local seed loading is enabled. A local `db reset` uses the configured seed path; create a seed file or change the seed setting only through an approved local-development decision. Remote `db push` does not include seed unless `--include-seed` is explicitly supplied.
- Other implementation choices remain as listed above: role-qualified email login, Login ID normalization, initial Optometrist password rotation, one-time password response-loss handling, non-Staff `must_change_password`, BCrypt work factor, account reactivation, session storage, prescription validation, archive behavior for a currently worn lens, reminder timezone/past-due/retry behavior, history event values, and nullable expense description/category/notes.
- Apply the SRS updates listed in the database design report through their own approved change process. SRS and diagrams were not modified. The SRS should reflect optional package expiry and expiry reminders only where a package expiry date exists.

## Files and execution

- Updated: `database/migrations/V001__create_lenssync_schema.sql` and `supabase/migrations/20261208131109_create_lenssync_schema.sql` with matching backend-only grants and revocations; both remain byte-for-byte identical.
- Updated: `docs/LensSync_Final_Database_Design.md` to reflect the confirmed nullable package expiry decision and conditional expiry reminders.
- Updated: `docs/LensSync_SQL_Migration_Report.md` with the decision review, security/configuration analysis, CLI 3.5.0 findings, recommended commands, and remaining blockers.
- SQL was not executed against a database. No live `db push`, reset, deploy, config push, or source/SRS/diagram change was made; only the requested dry-run/list preflight was attempted, and it failed before connection.
- **Deployment readiness: not ready for deployment.** The migrations now contain explicit table, sequence, and helper-function restrictions plus the `lenssync_runtime` grants. Post-change remote migration-list/dry-run checks could not connect from this sandbox, a PostgreSQL 17 execution test was unavailable, and hosted role/effective-privilege checks remain outstanding. No remote migration was executed. Obtain owner approval only after these checks pass.

## Spring Boot runtime role provisioning review

### Runtime permission review

The `lenssync_runtime` grants in V001 cover the approved Spring Boot database operations without granting object ownership or DDL:

| Object | Approved operation permissions | Runtime grant |
|---|---|---|
| `user_accounts` | Account create, view, update/archive | SELECT, INSERT, UPDATE |
| `user_credentials` | Create credential with account, verify BCrypt hash, replace hash | SELECT, INSERT, UPDATE |
| `contact_lens_records` | Add, view, update/archive, delete | SELECT, INSERT, UPDATE, DELETE |
| `usage_replacement_history` | Add/view lifecycle history | SELECT, INSERT |
| `monthly_budgets` | Add, view, edit a user's month budget | SELECT, INSERT, UPDATE |
| `expense_records` | Add, view, edit, delete | SELECT, INSERT, UPDATE, DELETE |
| `notifications` | Create, view, update delivery/read state; trigger cancellation | SELECT, INSERT, UPDATE |
| `staff_id_seq` | Generate a non-recycling Staff ID via `next_staff_id()` | USAGE |
| `next_staff_id()` | Backend Staff ID generation | EXECUTE |
| `assert_one_credential_for_account(uuid)` | Called by the deferred credential trigger | EXECUTE |

The runtime role has no DELETE on accounts, credentials, history, or notifications, and no TRUNCATE, REFERENCES, TRIGGER, MAINTAIN, schema CREATE, sequence alteration, or ownership. The account/credential trigger reads and row locks are covered by SELECT/UPDATE, and notification cancellation is covered by notification UPDATE. The three trigger-returning functions remain non-executable to API-facing roles and are not directly granted to runtime; trigger installation is performed by the migration identity. Foreign-key enforcement itself does not require runtime REFERENCES privileges.

This matrix reflects the existing seven-table V001 schema and does not add application tables or change any confirmed data rules.

### Separate login provisioning script

Prepared `database/provisioning/lenssync_backend_login.sql`. It creates `lenssync_backend_login` as LOGIN/INHERIT with no elevated role attributes, explicitly with `PASSWORD NULL`, then grants membership in `lenssync_runtime` with `INHERIT TRUE`, `SET FALSE`, and `ADMIN FALSE`. This lets Spring Boot inherit the approved runtime privileges without granting it permission to switch into or administer the group role. PostgreSQL documents these membership options and their effects. [PostgreSQL 17 role membership](https://www.postgresql.org/docs/17/role-membership.html) The script was not executed.

The role starts without a password and cannot use password authentication until one is set. Provision the password only after role creation, using psql's interactive `\password lenssync_backend_login` prompt or an approved secret-management workflow that does not put the cleartext value in SQL files, shell arguments/history, source control, logs, or screenshots. Store the resulting connection secret only in the backend deployment secret manager and inject it into Spring Boot server-side. Do not use the database owner credential for application connections. PostgreSQL documents that a password omitted or set to NULL prevents password authentication and recommends psql's `\password` command for safely changing it. [PostgreSQL 17 CREATE ROLE](https://www.postgresql.org/docs/17/sql-createrole.html)

### Migration-owner capability and inherited access review

PostgreSQL 17 requires CREATEROLE or superuser authority to create a role. A non-superuser CREATEROLE role receives ADMIN OPTION on roles it creates; granting `lenssync_runtime` membership to the login role therefore also requires the migration/provisioning identity to retain ADMIN OPTION on `lenssync_runtime` (or be a superuser). Supabase documents its project `postgres` role as an admin role, so execution as that role should have the needed authority. [PostgreSQL 17 role attributes](https://www.postgresql.org/docs/17/role-attributes.html) [Supabase Postgres roles](https://supabase.com/docs/guides/database/postgres/roles)

The configured hosted migration identity and its current role attributes/memberships have not been inspected. The earlier successful CLI dry run does not prove that live `CREATE ROLE`/`GRANT` operations will be authorized. Confirm the actual executor is `postgres`/superuser or has CREATEROLE and ADMIN OPTION before applying V001. Do not grant CREATEROLE to the Spring Boot login or runtime group.

Within the ACLs introduced by V001, `PUBLIC`, `anon`, `authenticated`, and `service_role` receive no privileges on the seven tables, sequence, or four functions; schema CREATE is also revoked. V001 grants runtime privileges only to `lenssync_runtime`, and the separate provisioning script makes only `lenssync_backend_login` a member. Thus the migration's own membership/grant graph does not give API roles an indirect route through the backend group. The read-only script also checks Supabase's `authenticator` role, which V001 does not explicitly name in its revokes; any effective access for that role is a blocker requiring review. PostgreSQL combines direct, inherited membership, and PUBLIC privileges, however; because no hosted catalog inspection was performed, pre-existing inherited memberships, ownership, or grants outside V001 cannot be conclusively ruled out here. Verify effective privileges for API roles and `authenticator` on the hosted project before deployment. [PostgreSQL 17 GRANT](https://www.postgresql.org/docs/17/sql-grant.html) [Supabase Postgres roles](https://supabase.com/docs/guides/database/postgres/roles)

### Remaining deployment requirements and readiness

1. Rerun `supabase migration list` and `supabase db push --dry-run` after these changes from the owner's network-enabled environment, targeting the existing LensSync project via its Session Pooler URL.
2. Before applying V001, confirm the hosted migration executor has the required role-creation authority and confirm `lenssync_runtime` does not already exist with conflicting attributes.
3. After V001 is approved and applied, run the separate provisioning script with an authorized administrator, set the password interactively/through the secret manager, and configure the backend secret store. Do not execute the provisioning script as part of this review.
4. Verify hosted effective grants and role membership paths for `anon`, `authenticated`, `service_role`, `authenticator`, and `PUBLIC`, including inheritance and object ownership.
5. Run an isolated PostgreSQL 17.12 execution test when a local/test instance is available; this environment has no `psql`, `postgres`/`initdb`, or Docker executable.

**Current status: NOT READY FOR DEPLOYMENT.** No SQL was executed and no hosted database was changed. The seven-table V001 migration and the new login provisioning script are prepared locally only. Wait for owner approval after the remaining preflight and validation requirements are addressed.

## Final pre-deployment verification preparation

### Materials prepared

- `database/verification/lenssync_security_preflight_readonly.sql`: read-only catalog and effective-privilege checks. It uses an explicit `READ ONLY` transaction and inspects only role, ownership, ACL, schema, table, column, sequence, function, and default-privilege metadata. It does not query application rows or password/hash fields. It was not executed.
- `database/verification/LensSync_PostgreSQL_17_Validation_Checklist.md`: isolated PostgreSQL 17.12 execution, role/grant, integrity, notification-retention, and Supabase CLI preflight checklist.
- `database/provisioning/lenssync_backend_login.sql`: previously prepared, password-free role and group-membership provisioning. It was not executed.

The verification script checks the current/effective migration identity for `CREATEROLE`/superuser status, the identity's ADMIN OPTION for `lenssync_runtime`, both expected role names and attributes, the Spring login's membership options, direct and recursive API-role memberships, effective database/schema/table/column/sequence/function privileges, PUBLIC ACL entries, all object ACLs and grant options, object ownership paths, function security-definer flags, and applicable default ACLs. Expected API role access is false for application objects. Expected runtime rights are the table matrix above, sequence USAGE, and EXECUTE only on `next_staff_id()` plus `assert_one_credential_for_account(uuid)`.

### Findings and limits

Static review of the current V001 and provisioning script confirms the intended seven-table scope and that V001's own grants do not grant the API roles membership in `lenssync_runtime`. The provisioning script grants that group only to `lenssync_backend_login`, with inheritance enabled and SET/ADMIN disabled. Its password is explicitly NULL until provisioned separately. The migration's named-role revokes and PUBLIC revokes prevent direct access under the ACLs defined by these files.

PostgreSQL 17 requires CREATEROLE or superuser authority for role creation. PostgreSQL also requires appropriate ADMIN OPTION or superuser authority for membership grants; a CREATEROLE user automatically receives ADMIN OPTION on roles it creates. [PostgreSQL 17 role attributes](https://www.postgresql.org/docs/17/role-attributes.html) Supabase documents its project `postgres` role as an admin role. [Supabase Postgres roles](https://supabase.com/docs/guides/database/postgres/roles) Therefore, the configured migration identity should be able to create `lenssync_runtime` and grant its membership if it runs as project `postgres`/superuser, or if it otherwise has CREATEROLE and ADMIN OPTION. The actual hosted migration identity and current role catalog have not been inspected; a prior CLI dry run does not establish live role-creation authority.

The prepared checks can establish effective privileges and inherited membership on the target, but they have not been run. They also include Supabase's `authenticator` connection role because it participates in Data API role switching. The migration files themselves cannot prove that pre-existing hosted role memberships, object ownership, or non-V001 grants do not create an indirect access path. Check `anon`, `authenticated`, `service_role`, `authenticator`, and PUBLIC for inherited privilege paths and owner-role reachability. PostgreSQL privilege checks combine direct, inherited, and PUBLIC grants. [PostgreSQL 17 GRANT](https://www.postgresql.org/docs/17/sql-grant.html) [Supabase Postgres roles](https://supabase.com/docs/guides/database/postgres/roles)

The verifier received static syntax review only. `psql`, `postgres`, Docker, and PostgreSQL-aware SQL parser/formatter tools are unavailable in this environment, and the user explicitly prohibited SQL execution. Therefore its PostgreSQL 17 parsing and returned catalog results remain unverified.

The table grants authorize operations for the backend database role, not an individual LensSync user. Spring Security must still enforce user ownership and role checks in application queries; the database role check does not validate expense or lens ownership. This report and the read-only SQL cannot verify those application-layer checks.

### Outstanding blockers

1. The read-only verification script has not been executed. Run it against the intended LensSync project only when authorized, using an appropriate admin/migration identity; do not save or share connection credentials or sensitive output. Include `authenticator` in the access review; V001 does not explicitly revoke that role.
2. Confirm the hosted migration executor has CREATEROLE/superuser authority and ADMIN OPTION on `lenssync_runtime`, and review any role-name conflicts and inherited/API-role paths.
3. The post-change Supabase migration list and dry-run could not connect from this sandbox; rerun them from the owner's network-enabled environment.
4. The isolated PostgreSQL 17.12 runtime execution test remains outstanding because PostgreSQL/Docker tools are unavailable here.
5. The provisioning script remains unexecuted. After deployment approval, provision the login with an authorized operator, set its password securely, and place the credential in the backend secret manager only.
6. Confirm Spring Boot enforces owner scoping and role authorization; this database-only review does not inspect application source.

**Verification preparation status: complete; hosted verification and deployment remain blocked.** No SQL, Supabase CLI migration, role change, or remote database operation was performed for this preparation task. Wait for explicit owner approval before running the verification script or taking any deployment action.

## PostgreSQL 17.12 validation attempt

**Scope:** Local availability and static source inspection only. No SQL was executed. No hosted Supabase connection, `db push`, reset, or database modification was made.

### Environment availability

| Check | Result | Finding |
|---|---|---|
| Docker CLI | PASS (availability check) | Not installed/on PATH; standard Docker Desktop executable path not found. |
| Podman CLI | PASS (availability check) | Not installed/on PATH; standard Podman executable path not found. |
| PostgreSQL client/server (`psql`, `postgres`, `initdb`, `pg_ctl`) | PASS (availability check) | Not installed/on PATH; PostgreSQL 17 standard install path not found. |
| Disposable PostgreSQL 17.12 instance | NOT TESTED | Cannot create an isolated server with available tools. |

### Results

| Requested validation | Result | Evidence/limitation |
|---|---|---|
| Provision Supabase compatibility roles (`anon`, `authenticated`, `service_role`, `authenticator`) | NOT TESTED | Requires a disposable PostgreSQL server; none is available. |
| Execute V001 against isolated PostgreSQL 17.12 | NOT TESTED | No PostgreSQL server or container runtime is available. |
| Seven table declarations | PASS (static inspection only) | V001 declares exactly the approved seven tables; the timestamped Supabase migration has the same SHA-256. This does not prove successful creation. |
| PK, FK, constraints, indexes, sequences, functions, trigger execution | NOT TESTED at runtime | Definitions were inspected, but catalog state and execution behavior were not tested. |
| Budget/expense/package-expiry acceptance and rejection cases | NOT TESTED at runtime | Static inspection confirms NUMERIC(10,2), budget `>= 0`, expense `> 0`, and nullable package expiry with the conditional later-than-opening check. No inserts/updates were run. |
| Credential cardinality and Staff ID generation/concurrency/rollback gaps | NOT TESTED at runtime | Static inspection confirms the unique credential FK/deferred triggers and a sequence starting at 1 with NO CYCLE. No transactions or concurrent calls were run. |
| Runtime grants and API-role/PUBLIC restrictions | NOT TESTED against PostgreSQL | Static inspection confirms explicit ACL revokes and the `lenssync_runtime` grant statements. Effective inheritance, role ownership, and resulting privileges require catalog execution in a disposable instance or later authorized read-only hosted inspection. |
| SQL syntax/PG17 compatibility execution | NOT TESTED | No PostgreSQL parser/server was available. Static review is not a server parse or execution result. |

**FAIL results:** None observed; runtime tests could not be started. This is not a clean test result. All behavioral and server-validation checks above remain NOT TESTED.

### Safest alternative

Run the checklist in a disposable local VM or isolated CI job with PostgreSQL 17.12, or in a local container using a verified official PostgreSQL 17.12 image once Docker/Podman is available. Keep the environment disconnected from Supabase, provision only the four compatibility roles locally, use a disposable database and non-production credentials, and execute only the local V001 copy there. Then run the checklist cases and the read-only verifier against that disposable instance. Do not use the hosted Session Pooler URL for these tests. If a generic PostgreSQL container cannot reproduce Supabase's platform roles/settings, record those platform-specific checks as NOT TESTED rather than extrapolating.

**Deployment status remains NOT READY.** Local test infrastructure is unavailable, and no runtime test passed. Post-change remote dry-run and authorized hosted privilege inspection also remain outstanding from the prior review. No approval or deployment action was taken.

## Isolated GitHub Actions PostgreSQL 17.12 validation preparation — initial snapshot

### Prepared files

- `.github/workflows/lenssync-postgres-validation.yml` starts an ephemeral `postgres:17.12` service on a GitHub-hosted runner. It has only `contents: read` permission and runs for relevant pull requests or a manual `workflow_dispatch`.
- `database/verification/lenssync_pg17_compat_roles.sql` provisions local-only Supabase compatibility roles (`anon`, `authenticated`, `service_role`, and `authenticator`) in the disposable service database.
- `database/verification/lenssync_pg17_validation.py` connects only to loopback host `127.0.0.1` and the fixed disposable database name `lenssync_validation`, provisions the compatibility roles, executes the actual `database/migrations/V001__create_lenssync_schema.sql`, then emits individual `PASS`, `FAIL`, and `NOT TESTED` results and a GitHub Actions job summary.
- `database/verification/requirements-pg17.txt` pins the test-only Psycopg driver.

The workflow uses only a fixed, disposable CI service password. It contains no Supabase URL, project secret, production credential, or application secret; it does not invoke Supabase CLI, `db push`, reset, or deployment commands. The validation program rejects any host other than loopback and any database name other than `lenssync_validation`, disables SSL for that local-only connection, and does not print connection parameters, SQL exception text, fixture hashes, or row contents. Do not reuse the CI password outside this disposable service.

### Validation coverage encoded in the test harness

The harness checks the PostgreSQL server version, seven expected tables and primary-key columns, named foreign keys and checks, approved partial unique indexes and their predicates, and the notification foreign key's column-specific `ON DELETE SET NULL`. It attempts real constraint cases for account/credential cardinality, role-scoped email uniqueness, shared Staff shop email, duplicate primary keys, Staff ID/login uniqueness, lens checks and ownership, budget/expense values and ownership, notification checks/uniqueness/ownership, and usage-history delete restriction.

It also checks nullable package expiry and conditional validation; zero budgets and positive-only expenses; the first Staff IDs, sequence non-reuse after rollback, and concurrent generation; notification cancellation on archive and deletion while retaining sent/failed history; and deletion detaching only the notification lens reference. Archive and delete behavior is exercised under `lenssync_runtime`. The privilege checks compare the runtime table matrix, sequence/function rights, API-role effective table/sequence/function privileges, PUBLIC ACLs/schema CREATE, role memberships, object ownership paths, and `authenticator` role switching.

Java `LocalDate` month-end behavior, Spring Security authorization and user ownership, application-level email/reminder delivery, live Supabase owner/grants, and hosted deployment are deliberately reported as `NOT TESTED`: the harness only executes V001 in a local disposable PostgreSQL service and does not claim to validate application or hosted behavior.

### Inspection result and limitations

Static inspection confirms that the workflow invokes the supplied V001 path and has no hosted connection inputs or deployment steps. The compatibility role script and harness reference only the disposable CI service. The migration was not edited as part of preparing this workflow. The original V001 remains the test input.

At the time this initial preparation snapshot was written, Python, Docker/Podman, `psql`, and a PostgreSQL server were unavailable locally, and the GitHub workflow had not yet been committed or run. The YAML and Python harness therefore had not been checked by local syntax validators, and no PostgreSQL 17.12 runtime test had passed at that point. The later owner-reported CI run and investigation are recorded below.

| Review item | Result | Notes |
|---|---|---|
| Workflow isolation and no hosted/production credentials or deployment commands | PASS (static review) | Loopback-only disposable database; no Supabase URL, CLI, or production secret is configured. |
| Test inputs target the actual V001 migration | PASS (static review) | Harness reads `database/migrations/V001__create_lenssync_schema.sql` directly. |
| YAML syntax validation (initial prep) | NOT TESTED | No `actionlint` or YAML parser was installed in this environment. |
| Python syntax validation (initial prep) | NOT TESTED | Python was unavailable in this environment. |
| Initial isolated PostgreSQL 17.12 run (at prep time) | NOT TESTED | No local PostgreSQL/container runtime; workflow had not yet run. |
| Initial PK/FK/UNIQUE/CHECK, data rules, Staff sequence, triggers, and grants (at prep time) | NOT TESTED | The test cases had been prepared but had not yet executed. |
| Hosted Supabase connection or migration | NOT TESTED / NOT ATTEMPTED | Explicitly excluded from this workflow and this task. |

**Initial preparation status:** READY FOR OWNER REVIEW; validation had not yet run. That time-bounded status is superseded by the first run and subsequent investigation below. No hosted database, Supabase settings, application source, SRS, or diagrams were modified by the preparation work.

## PostgreSQL 17.12 GitHub Actions failure investigation

### First run results

The repository owner reported that the first isolated workflow run executed V001 successfully on PostgreSQL 17.12 and ended with **24 PASS, 3 FAIL, 0 NOT TESTED**. The reported structural checks passed: seven tables, seven foreign keys, 25 CHECK constraints, and four partial unique indexes.

The full Actions logs were not available to this workspace during the investigation: the connected GitHub Actions API returned 404 for the private repository, and the installed GitHub CLI had no authenticated GitHub session. The diagnosis below therefore matches the supplied failure summary against the exact committed SQL and Python test code; it is not represented as a direct log review.

### Root causes

1. **`Reject invalid account via user_accounts_status_ck` — incorrect test expectation.** V001 permits only `ACTIVE` and `ARCHIVED`. For an invalid status such as `DISABLED`, both `user_accounts_status_ck` and `user_accounts_archive_timestamp_ck` reject the row: the latter permits only an ACTIVE/null-archive pair or an ARCHIVED/non-null-archive pair. The test helper required one specific constraint name, although PostgreSQL may report either violated CHECK. The migration constraint is consistent with the approved account-status rule and does not need weakening.
2. **`Allow multiple Staff to share shop contact email` — invalid fixture.** The fixture built `staff_id` by appending characters from `uuid.hex`; hexadecimal suffixes may contain `a` through `f`. V001 correctly requires Staff IDs to match `^STAFF[0-9]{3,}$`, so a valid shared shop email could not be evaluated for those fixtures. The staff email is intentionally not covered by either role-scoped email unique index. The test fixture, not the migration, was invalid.
3. **`Validation test harness completed` — same invalid-fixture defect escaped the individual check.** A later Staff fixture also interpolated UUID hex characters into `staff_id`; that account creation was outside a `check()` wrapper and raised the uncaught `CheckViolation`. It is a continuation of cause 2, not a separate schema defect.

### Corrections prepared

- The invalid-status regression now accepts SQLSTATE `23514` from either of the two relevant CHECK constraints, while requiring rejection of `DISABLED`. The harness also exercises a valid ARCHIVED account with an archive timestamp; existing fixtures exercise ACTIVE accounts.
- All Staff fixture IDs now use deterministic numeric values that satisfy V001's format. The shared-email regression verifies that both distinct Staff rows remain present with the same shop email. Existing Contact Lens User and Optometrist duplicate-email tests remain in place, so their partial unique rules continue to be checked.
- No business constraint or migration source was changed. The design stays at exactly seven tables. Both migration copies were inspected: the affected checks and indexes are the same in both. The original and timestamped SQL files remain unmodified.
- A branch-specific `push` trigger was added for `test/lenssync-postgres-validation` so pushing the corrected harness starts the isolated workflow. The job still uses only the disposable PostgreSQL 17.12 service and has no Supabase connection or deployment steps.

### Rerun status

| Result category | Result |
|---|---|
| First run, as reported by owner | 24 PASS, 3 FAIL, 0 NOT TESTED |
| Corrected PostgreSQL 17.12 workflow rerun | NOT TESTED — corrected commit was pushed to the branch-scoped trigger, but Actions run status/logs could not be retrieved (GitHub API returned 404) |
| Migration SQL change | None; the corrected CI result is unavailable, and no hosted/remote database was accessed |
| Hosted Supabase / `db push` | NOT TESTED and not attempted |

At the time of this earlier status entry, the corrected run had not yet been verified. This status is superseded by the completed push-triggered run recorded below. No hosted Supabase connection or remote SQL was used.

## PostgreSQL 17.12 GitHub Actions Run #4 notification/security failures

### Run #4 results

The owner reported Run #4 completed with **71 PASS, 3 FAIL, 5 NOT TESTED**. The three named failures were:

| Test | Reported result |
|---|---|
| Reject pending notification without lens | FAIL — TypeError |
| Enforce notification owner/lens composite FK | FAIL — AssertionError |
| No unintended PUBLIC ACLs or API schema CREATE | FAIL — UndefinedTable, SQLSTATE 42P01 |

The complete Run #4 logs were not accessible during the initial source investigation: the connected Actions API returned 404 and the GitHub CLI was not authenticated. The root-cause analysis below matches the supplied failure summary against the exact SQL and Python source. The corrected run's complete status lines were later retrieved from GitHub Actions.

### Root causes and migration consistency

1. **Pending notification without a lens — Python test defect.** `notification_check_case()` passed `active_lens_id` positionally to `insert_notification()` and also expanded `kwargs` containing `lens_id=None`. Python rejects the duplicate argument before PostgreSQL sees the row. V001's `notifications_pending_lens_ck` is correct: a row with `delivery_status = 'PENDING'` requires a non-NULL `lens_record_id`. The helper now removes an optional `lens_id` override and passes exactly one lens value. Added acceptance coverage for a valid owner/lens pending notification.
2. **Notification owner/lens composite FK — test data collision.** The negative test used the same lens, reminder type, lead days, and channel as an existing PENDING notification. The partial unique index `notifications_one_pending_reminder_uq` therefore rejected the row before the composite owner/lens FK could be tested, causing the test to receive the wrong database error and raise AssertionError. The test now uses an unused valid reminder key (`PACKAGE_EXPIRY_DATE`, 3 days, EMAIL), so the unrelated unique index does not mask the FK. Added explicit positive matching-owner coverage. The negative test continues to use a real second account with the first account's lens and expects `notifications_owner_lens_fk` to reject it.
3. **PUBLIC ACL/schema CREATE — Python SQL defect.** The schema ACL query referenced `n.nspacl`, `n.nspowner`, and `n.oid` without declaring a `pg_namespace AS n` relation. PostgreSQL therefore returned `42P01` (undefined table/relation alias). The query now reads `pg_namespace AS n` and uses `CROSS JOIN LATERAL aclexplode(...)`. PUBLIC object ACL checks, PUBLIC schema CREATE checks, and API-role schema CREATE/effective object privilege checks remain in place and now report separately.

The exact V001 notification design remains intact: `notifications.user_id` references `user_accounts.user_id`; `(notifications.user_id, notifications.lens_record_id)` references the matching `(contact_lens_records.user_id, contact_lens_records.lens_record_id)` pair; `notifications_pending_lens_ck` prohibits pending rows without a lens; and the composite FK uses column-specific `ON DELETE SET NULL (lens_record_id)` so notification retention remains possible. The partial unique index still prevents duplicate pending reminders by lens/event/lead/channel. None of these are migration defects, and no migration constraint was weakened or changed.

The two migration files were checked and remain byte-identical (SHA-256 `53EC092A13F7F55F58F16DBBB3AA02913F1A147F2914FE8A9CDE52F22837DE6F`). V001 and its timestamped copy were not modified.

### Regression coverage added

- Reject a pending notification without `lens_record_id` through `notifications_pending_lens_ck`.
- Accept and read back a valid PENDING notification whose `user_id` owns the referenced lens.
- Reject a PENDING notification whose owner is a different valid account from the referenced lens owner, specifically through `notifications_owner_lens_fk` without colliding with the pending-reminder unique index.
- Accept a matching owner/lens pair in an additional composite-FK case.
- Retain the PUBLIC ACL scan for the seven tables, Staff sequence, and helper functions; check PUBLIC `CREATE` on `public`; check schema `CREATE` for each API role; and retain effective table, sequence, and function privilege checks for API roles.

### Corrected rerun and final validation status

| Result | Status |
|---|---|
| Run #4 as reported by owner | 71 PASS, 3 FAIL, 5 NOT TESTED |
| Root cause analysis | PASS (source inspection; Run #4 raw logs unavailable) |
| Python validation harness corrections | PASS (executed in the completed isolated workflow) |
| V001 / timestamped migration consistency | PASS (matching SHA-256); neither file changed |
| Corrected isolated PostgreSQL 17.12 GitHub Actions rerun | **78 PASS, 0 FAIL, 5 NOT TESTED** - completed successfully on push event, run `48049218366`, commit `b7174e53b70dfbd5501d6e990bc6b17df83a60f5` |
| Hosted Supabase access / `supabase db push` | NOT TESTED and not attempted |

The completed GitHub Actions job summary reports **78 PASS, 0 FAIL, 5 NOT TESTED**. The five NOT TESTED checks are Java LocalDate month-end replacement calculation; Spring Security per-user ownership/authorization; email delivery and reminder-worker scheduling; hosted Supabase effective privileges/owner; and hosted deployment or Supabase CLI dry run. See [Run 48049218366](https://github.com/nfamf/lensSync-contact-lens-management/actions/runs/48049218366). It used only the disposable PostgreSQL 17.12 service. The migration source files were not changed, no hosted Supabase connection was made, and no deployment command was run. The corrected script and this report are the only two files committed for this correction.

## V001 followed by V002 isolated validation preparation

The owner confirmed that the Supabase dry run lists V001 (`20261208131109`) followed by V002 (`20261221023724`) and no V003. This only previews the hosted migration queue; it does not execute or behavior-test either migration.

The GitHub Actions workflow now has a second job configured to use a fresh PostgreSQL 17.12 service. In V002 mode, the validation harness executes the exact timestamped Supabase V001 migration and then the exact timestamped V002 migration. Before execution, it checks each timestamped file against its reviewed `database/migrations` source copy. It then verifies the seven tables, seven primary keys, seven foreign keys, 25 CHECK constraints, V002 status behavior, global case-insensitive normalized email uniqueness, the single shared Staff account index, and retained credential-cardinality triggers. Its behavioral fixtures use disposable example.invalid addresses and fake non-password credential strings only in the CI database. The isolated service uses local trust authentication and contains no Supabase credentials or connection URL.

The existing V001-only job remains in place. No migration SQL, application code, or frontend code was changed. Both workflow jobs connect only to their disposable service container; they contain no Supabase URL, account, password, or deployment command.

### Results and remaining validation

| Check | Status |
|---|---|
| Supabase CLI dry run, as reported by owner | PASS: V001 then V002; no V003 or unexpected migration |
| Workflow and V002 harness edits | Pushed in commit `19bea4e52dae8ae87f436c3cd36ec2c3f02fce52` to the test branch |
| First V001→V002 PostgreSQL 17.12 execution | 11 PASS, 1 test-expectation FAIL, 0 NOT TESTED; details below |
| Hosted Supabase migration | NOT RUN; requires explicit owner approval |

The updated workflow ran after the approved test-branch push. The first V001→V002 attempt exposed one test-expectation issue, which is being corrected and rerun. A green isolated run will verify migration execution and the database checks above, but it cannot guarantee that the hosted project has no hidden drift or permission differences. The already successful dry run and final migration-history/schema inspection remain required before live application.

### First V001→V002 Actions run

The approved six-file commit `19bea4e52dae8ae87f436c3cd36ec2c3f02fce52` was pushed only to `test/lenssync-postgres-validation`. GitHub started both the push and associated pull-request workflow runs. In the push run (`50674567123`), the V001-only job completed successfully. The V001→V002 job executed both migrations and passed the table, key, CHECK, status, index, legacy-column, Staff uniqueness, and credential-trigger checks, but ended with **11 PASS, 1 FAIL, 0 NOT TESTED**.

The failing email test supplied an uppercase form of an email to test the new unique index. V001 already requires normalized lowercase email values through `user_accounts_contact_email_normalized_ck`, so PostgreSQL correctly returned SQLSTATE `23514` before the V002 unique index could be exercised. This was a test expectation defect, not a migration failure. The test now separately expects the normalization CHECK to reject uppercase input and expects a duplicate normalized email across roles to fail with SQLSTATE `23505` through `user_accounts_contact_email_global_uq`. The V001/V002 SQL files remain unchanged.

### Corrected PostgreSQL 17.12 run

After the test correction, GitHub Actions run [50674922462](https://github.com/nfamf/lensSync-contact-lens-management/actions/runs/50674922462) completed successfully on commit `568dd42ff2b4356f13bf96bf10b364b3db5ab7a8`:

| Job | Result |
|---|---|
| V001 baseline suite | **79 PASS, 0 FAIL, 5 NOT TESTED** |
| V001 followed by V002 | **12 PASS, 0 FAIL, 0 NOT TESTED** |

The V001→V002 job verified the PostgreSQL 17.12 server, matching migration copies, execution of timestamped V001 then V002, seven tables and their primary/foreign/check constraints, the normalized global email rule, the single shared Staff account rule, and credential-cardinality triggers. The five V001 NOT TESTED items concern Java month-end behavior, Spring Security access enforcement, notification delivery, hosted Supabase privileges, and hosted deployment; the isolated workflow does not test application code or the live project.

The earlier first attempt's single email-test failure is resolved. No migration file was changed, no V003 was run, and no hosted Supabase connection or deployment command was used.
