# CRM Login Hardening and 2FA Deployment

Last updated: 2026-12-07

This change adds three things to the company CRM:

1. Login lockout for repeated failures (per account and per source IP).
2. Optional per-user TOTP two-factor authentication with recovery codes.
3. An unauthenticated health probe and optional Sentry error monitoring.

The database changes are additive. `user_two_factor` and `login_throttle` are
created by the existing `Base.metadata.create_all` startup path; no `ALTER
TABLE users` is required.

## 1. Before deploying

- Take a fresh database backup with `backend/scripts/backup.py`.
- Confirm `SECRET_KEY` is set to a long random value and is the same on every
  API instance. TOTP secrets are encrypted with a key derived from it; changing
  `SECRET_KEY` invalidates enrolled authenticators.
- Generate separate values for any new environment settings:

```dotenv
LOGIN_MAX_FAILED_ATTEMPTS="5"
LOGIN_IP_MAX_FAILED_ATTEMPTS="20"
LOGIN_LOCKOUT_MINUTES="15"
USER_2FA_CHALLENGE_EXPIRE_MINUTES="5"
USER_2FA_ISSUER="WA!CRM"
SENTRY_DSN=""
```

- Add `sentry-sdk` to the virtualenv (`pip install -r requirements.txt`) if
  error monitoring will be enabled.
- The frontend dependency is `qrcode.react`; deploy the updated `package-lock.json`
  and `frontend/dist`.

## 2. Deploy order

1. Stop the API (or drain the load balancer).
2. Deploy the backend code and run `pip install -r requirements.txt`.
3. Start the API. Confirm the log shows `Database tables created/verified
   successfully.` and that the two new tables exist:

   ```sql
   SHOW TABLES LIKE 'user_two_factor';
   SHOW TABLES LIKE 'login_throttle';
   ```

4. Check the probe from the server and from outside:

   ```bash
   curl -fsS https://<domain>/api/health
   curl -fsS https://<domain>/health
   ```

   Expected: `{"status":"ok","service":"wacrm-api","database":"ok",...}`.

5. Deploy `frontend/dist` and the lockfile.
6. Sign in as a non-2FA user and confirm the normal login still works.
7. As an Admin, open **My Profile → Account & Security → Two-factor
   authentication**, enroll, save the recovery codes, sign out, and sign back
   in with a code.
8. Test one recovery code, then confirm it cannot be reused.
9. Optionally enable `SENTRY_DSN` and trigger a controlled error to verify
   alert delivery. Never use production customer data for the test.

## 3. Recommended rollout

- Enroll Admin and Manager accounts first.
- Keep 2FA optional per user, but require it by policy for roles that can
  export customer data or change user permissions.
- Store recovery codes in the team password manager, not in chat or email.
- If a user loses both the authenticator and recovery codes, an Admin uses
  **Users & Roles → Reset 2FA** (`POST /api/users/{id}/reset-2fa`). The user can
  then enroll again with their password.

## 4. Rollback

- **Backend rollback:** redeploy the previous build. The new tables are ignored
  by old code and can stay in place. Do not drop them while any instance still
  runs the new code.
- **Frontend rollback:** the old bundle ignores the extra login response fields.
  A user with 2FA enabled would receive a challenge response from the new
  backend but the old bundle cannot render the second step, so roll back both
  sides together, or reset affected users' 2FA before rolling the API back.
- **Lockout rollback:** delete rows from `login_throttle` to clear active
  lockouts. The table is safe to truncate; it contains no user content.
- **2FA reset:** delete the user's row from `user_two_factor` or call the admin
  reset endpoint. Never delete rows for users who still need 2FA without their
  knowledge.

## 5. Operational monitoring

- Alert if `/api/health` is not 200 for two consecutive checks (1-minute
  interval, 3-minute threshold).
- Track the rate of `TWO_FACTOR_ENABLED`, `TWO_FACTOR_DISABLED` and
  `TWO_FACTOR_RESET` audit events; a burst of resets is worth reviewing.
- Review `login_throttle` rows with `locked_until` in the future during
  credential-stuffing attempts. Do not expose the table to end users.
- `/api/health` is intentionally unauthenticated and returns only service,
  database status and time. It must not be extended with tenant names, versions,
  environment variables or connection strings.

## 6. Known limits

- The lockout counter is stored in the application database, not a shared Redis
  cache. Multiple API instances share it through the database, which is
  sufficient at current scale but adds one write per failed login.
- Recovery codes are stored as SHA-256 hashes. They are 64-bit random values and
  are consumed on first use.
- 2FA protects the web/password flow. The OAuth2 `/auth/token` endpoint rejects
  accounts with 2FA enabled and tells native clients to use the web app.
- This change does not add passkeys, SMS fallback or organization-wide
  enforcement. Those are separate product decisions.
