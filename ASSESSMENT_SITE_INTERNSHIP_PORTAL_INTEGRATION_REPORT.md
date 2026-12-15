# Anti-Matrix Internship Portal — Assessment Site Integration & Employee Credential Issuance Report

**Date:** December 4, 2026  
**Target Application:** Anti-Matrix Internship Portal (`https://intern.antimatrix.co.in`)  
**Source Assessment Platform:** Anti-Matrix Assessment Site (`https://assessment.antimatrix.co.in`)  
**Scope Status:** **Implemented & Verified Locally (84/84 Automated Tests Passed) — Awaiting Approval Before Deployment**

---

## 1. Existing Architecture Discovered

### 1.1 Internship Portal (`INTERN`)
- **Employee Creation Route (`app/admin/routes.py`):** `/admin/employees/create` previously rendered only a manual Application ID lookup input (`#applicationIdInput`) calling `/admin/api/application/<app_id>` (`CareerIntegrationService`).
- **Employee Provisioning (`app/services/career_integration.py` & `app/auth/routes.py`):**
  - Sequential Employee IDs (`AM-INT-XXXX`) generated via `generate_next_employee_id()`.
  - Supports **1-Month Project Track (`1_MONTH_PROJECT`, 4 milestones)** and **3-Month Professional Track (`3_MONTH_PROFESSIONAL`, 12 milestones)**.
  - Creates `User` (`role='student'`), `Student`, `Application`, `Internship` (assigned an approved mentor via `get_approved_mentors()`), and allocates an eligible project (`ProblemAllocationService`) with Week 1 unlocked (`AVAILABLE`) and Weeks 2+ locked (`LOCKED`).
  - Passwords hashed with Werkzeug (`generate_password_hash` / `check_password_hash`).
  - Certificate (1M & 3M) and Experience Letter (3M only) gated behind admin completion approval and verified payment.
- **Authorization & CSRF:** All `/admin` routes require authenticated staff session (`current_user.is_admin_or_staff`, `session.get('auth_realm') != 'employee'`) and Flask-WTF CSRF validation (`CSRFProtect`).

### 1.2 Assessment Site (`assessment.antimatrix.co.in` — Read-Only Inspection on VPS)
Read-only inspection of `/var/www/anti-matrix-assessment` established the exact data model and offer issuance lifecycle:
- **`candidates` (`models/candidate.py`):** Stores `application_id` (unique, e.g., `AM-APP-000601`), `full_name`, `email`, `phone`, `job_code`, `job_title`, `duration`, `recruitment_stage`, and `user_id` (FK -> `users.id`).
- **`users` (`models/user.py`):** Stores `user_id` (maps to `application_id`), `username`, `email`, `full_name`, `role` (`'CANDIDATE'`, `'ADMIN'`).
- **`offer_letters` (`models/offer_letter.py` & `services/offer_letter_service.py`):**
  - Key fields: `offer_letter_number` (`AM-OFFER-2026-000001`), `candidate_id` (FK -> `users.id`), `application_id`, `candidate_email`, `candidate_name`, `candidate_phone`, `job_role`, `department`, `internship_duration`, `status`, `email_status`, `sent_at`, `approved_at`.
  - Lifecycle: `PENDING_APPROVAL` → admin approves preview (`APPROVED`) → admin clicks Send (`send_approved_offer_letter`) → Brevo accepts → `status = 'EMAIL_SENT'`, `email_status = 'ACCEPTED'`, `sent_at` populated. Superseded offers use `status = 'REISSUED'`, rejected previews use `'REJECTED'`, and failed sends use `'EMAIL_FAILED'`.
- **Existing API (`routes/api.py` & `services/candidate_sync_service.py`):**
  - Currently exposes only `GET /api/v1/ping` and `POST /api/v1/sync/candidate` (HMAC-SHA256 authenticated via `X-Sync-Signature` + `X-Sync-Timestamp` using `ASSESSMENT_SYNC_SECRET`).
  - No read/query endpoint currently exists on the Assessment Site to list or verify offer-issued candidates.

---

## 2. Assessment Site API Contract & Implementation Status

Because modifying unrelated applications is outside the approved scope of this change, the **Assessment Site backend (`anti-matrix-assessment/routes/api.py`) has not been altered**. The Internship Portal now implements the full client and server-to-server verification layer targeting the contract below.

### 2.1 Authentication Headers (Server-to-Server Only)
`AssessmentSiteClient` (`app/services/assessment_client.py`) sends:
- `Authorization: Bearer <ASSESSMENT_API_KEY>` and `X-API-Key: <ASSESSMENT_API_KEY>` (when configured)
- `X-Sync-Timestamp`: Unix epoch timestamp (seconds)
- `X-Sync-Signature`: `HMAC_SHA256(ASSESSMENT_SYNC_SECRET, f"{timestamp}.{canonical_message}").hexdigest()`
- Never exposed in frontend JavaScript or browser requests.

### 2.2 Required Endpoint 1 — List Offer-Issued Candidates
- **Method & Path:** `GET /api/v1/offer-issued-candidates` (configurable via `ASSESSMENT_OFFER_CANDIDATES_ENDPOINT`)
- **Query Parameters:** `page` (int, default `1`), `per_page` (int, default `15`, max `100`), `search` (string filtering name/email/application_id)
- **Required Assessment Site Query Filter:** Join active `OfferLetter` records (`status IN ('EMAIL_SENT', 'ISSUED')`, excluding `REISSUED`, `REJECTED`, `APPROVED` not yet sent, `PENDING_APPROVAL`, `EMAIL_FAILED`, and `email_status != 'FAILED'`).
- **Expected Response (`200 OK`):**
  ```json
  {
    "success": true,
    "candidates": [
      {
        "candidate_id": "AM-APP-2026-001",
        "application_id": "AM-APP-2026-001",
        "candidate_name": "Priya Sharma",
        "email": "priya.sharma@example.com",
        "mobile": "9876543210",
        "offered_role": "AI & ML Intern",
        "internship_duration": "3 Months",
        "offer_status": "EMAIL_SENT",
        "email_status": "ACCEPTED",
        "offer_letter_number": "AM-OFFER-2026-000101",
        "offer_issued_at": "2026-12-03T10:15:00Z"
      }
    ],
    "pagination": {
      "page": 1,
      "per_page": 15,
      "total": 1,
      "pages": 1
    }
  }
  ```

### 2.3 Required Endpoint 2 — Revalidate Single Candidate Offer
- **Method & Path:** `GET /api/v1/offer-issued-candidates/<candidate_id>`
- **Expected Response (`200 OK`):**
  ```json
  {
    "success": true,
    "candidate": {
      "candidate_id": "AM-APP-2026-001",
      "application_id": "AM-APP-2026-001",
      "candidate_name": "Priya Sharma",
      "email": "priya.sharma@example.com",
      "mobile": "9876543210",
      "offered_role": "AI & ML Intern",
      "internship_duration": "3 Months",
      "offer_status": "EMAIL_SENT",
      "email_status": "ACCEPTED",
      "offer_letter_number": "AM-OFFER-2026-000101"
    }
  }
  ```
- **Failure Statuses Handled by Internship Portal:** `401`/`403` (API authentication failure), `404` (endpoint/candidate not found), `502`/`503`/`504` (unavailable or timeout).

---

## 3. Files Changed & Added (Local Workspace)

### Modified Files
- `config.py` — Added `ASSESSMENT_SITE_URL`, `ASSESSMENT_API_KEY`, `ASSESSMENT_SYNC_SECRET`, `ASSESSMENT_API_TIMEOUT`, `ASSESSMENT_OFFER_CANDIDATES_ENDPOINT`, `BREVO_*`, `SMTP_*`, `SUPPORT_EMAIL`, `COMPANY_WEBSITE`, `INTERNSHIP_PORTAL_URL`, `ACTIVATION_TOKEN_EXPIRY_HOURS`, and `MAIL_SUPPRESS_SEND`.
- `app/models.py` — Added `CandidateAccountIssuance` and `AccountActivationToken`.
- `app/db_migration.py` — Added idempotent, non-destructive `CREATE TABLE IF NOT EXISTS` DDL for `candidate_account_issuances` and `account_activation_tokens` (and unique/lookup indexes).
- `app/__init__.py` — Added `/admin/api/` handling to `unauthorized_handler`, `handle_csrf_error`, and `handle_500_error` so admin AJAX APIs consistently return structured JSON errors.
- `app/admin/routes.py` — Added:
  - `/admin/api/assessment-candidates` (`GET`)
  - `/admin/api/assessment-candidates/<candidate_id>/issue-credentials` (`POST`)
  - `/admin/api/assessment-candidates/<candidate_id>/retry-email` (`POST`)
  - Updated `create_employee` (`GET/POST`) to pass `recent_issuances` while retaining the existing manual Application ID workflow.
  - Updated `employee_detail` to pass `issuance` tracking data.
  - Extended `/admin/api/` JSON 403 responses in `require_admin()`.
- `app/auth/forms.py` — Added `ActivateAccountForm`.
- `app/auth/routes.py` — Added `/activate/<token>` (`GET/POST`) and whitelisted `/activate/` in `enforce_password_change_guard`.
- `app/templates/admin/create_employee.html` — Redesigned to display the paginated Assessment Site offer-issued candidate table, search/filter toolbar, Refresh Candidates control, confirmation modal, Retry Email controls, local audit panel, and retained fallback Manual Application ID Lookup section.
- `app/templates/admin/student_detail.html` — Added Assessment Site onboarding tracking summary (status, candidate ID, issuance/retry timestamps).

### New Files
- `app/services/assessment_client.py` — Authenticated Assessment Site HTTP client & strict offer-status eligibility validator.
- `app/services/onboarding_email_service.py` — Anti-Matrix branded HTML + plain-text onboarding email builder and Brevo/SMTP sender.
- `app/services/candidate_onboarding_service.py` — Duplicate-safe account issuance, activation token lifecycle, email retry, and password activation orchestrator.
- `app/templates/auth/activate_account.html` — Candidate password-setup page for single-use activation links.
- `tests/test_assessment_integration.py` — Automated verification test suite covering all integration, security, email retry, activation, and regression scenarios.
- `ASSESSMENT_SITE_INTERNSHIP_PORTAL_INTEGRATION_REPORT.md` — This deliverable report.

---

## 4. Database Changes Implemented (Schema Only — Pending Production Migration)

Added two additive, non-destructive tables via SQLAlchemy models and `app/db_migration.py` (no existing tables altered, dropped, or truncated):

1. **`candidate_account_issuances`**
   - Unique constraints: `candidate_id` (`UNIQUE`), `user_id` (`UNIQUE`) — guarantees one Assessment Site candidate maps to at most one Internship Portal user.
   - Tracking columns: `application_id`, `offer_letter_number`, `candidate_name`, `candidate_email`, `candidate_phone`, `offered_role`, `internship_duration`, `offer_status`, `offer_verified_at`, `user_id`, `student_id`, `employee_id`, `account_creation_status`, `email_delivery_status`, `issuance_status`, `email_provider_id`, `credentials_issued_at`, `last_email_retry_at`, `error_details`, `issued_by_id`, `created_at`, `updated_at`.
   - Status labels supported:
     - `OFFER_ISSUED_PENDING` → *Offer Issued — Credentials Pending*
     - `ACCOUNT_CREATED_EMAIL_PENDING` → *Account Created — Email Pending*
     - `CREDENTIALS_SENT` → *Credentials Sent*
     - `EMAIL_FAILED` → *Email Failed*
     - `ALREADY_REGISTERED` → *Already Registered*

2. **`account_activation_tokens`**
   - Columns: `id`, `user_id` (FK -> `users.id`), `issuance_id` (FK -> `candidate_account_issuances.id`), `token_hash` (`VARCHAR(128) UNIQUE` storing SHA-256 hex digest only), `expires_at` (`48` hours default), `is_used`, `used_at`, `is_revoked`, `created_at`.

---

## 5. Candidate Eligibility Logic

Both the candidate list view (`GET /admin/api/assessment-candidates`) and account issuance action (`POST /admin/api/assessment-candidates/<candidate_id>/issue-credentials`) enforce `AssessmentSiteClient.is_offer_issued()`:
- Accepts **only** records where `offer_status` (or `offer_letter_status`) is `ISSUED` or `EMAIL_SENT`.
- Rejects `email_status == 'FAILED'`.
- Explicitly excludes `SHORTLISTED`, `APPLIED`, `PENDING`, `PENDING_APPROVAL`, `GENERATED`, `APPROVED` (preview approved but email not issued), `REJECTED`, `REISSUED`, and `EMAIL_FAILED`.
- Rejects candidates missing a valid `email` address before creating any account.

---

## 6. Account Issuance & Email Workflow

1. Admin clicks **Issue Credentials** → Confirmation modal displays Candidate ID, Name, Email, Offered Role, and Duration.
2. Backend revalidates offer status live with `GET <ASSESSMENT_SITE_URL>/api/v1/offer-issued-candidates/<candidate_id>`.
3. Checks `CandidateAccountIssuance`, `User.email`, and `Application.application_no` for existing accounts.
4. Provisions `User` (`AM-INT-XXXX`, `role='student'`, random unguessable password hash — **never sends plaintext permanent passwords**), `Student`, `Application`, `Internship` (1-month or 3-month plan + approved mentor), and `ProjectAssignment` (when an eligible problem exists in the college pool; safely allows later manual assignment if the default college pool is exhausted).
5. Records `CandidateAccountIssuance` initially as `ACCOUNT_CREATED_EMAIL_PENDING`.
6. Generates a 256-bit token (`secrets.token_urlsafe(32)`), stores only its SHA-256 hash in `account_activation_tokens`, and calls Brevo API v3 (or configured SMTP relay) via `OnboardingEmailService`.
7. Email includes candidate name, offered role, duration, Candidate ID & Employee ID, portal URL (`https://intern.antimatrix.co.in`), single-use activation link (`/activate/<token>`), password setup steps, and configured support contact (`SUPPORT_EMAIL`, defaulting to `info@antimatrix.co.in`).
8. **Outcome Handling:**
   - **Provider Confirms Acceptance:** Marks `issuance_status = 'CREDENTIALS_SENT'`, `email_delivery_status = 'SENT'`, records `credentials_issued_at`.
   - **Provider Fails / Unconfigured:** Revokes the unconfirmed token, preserves the created `User`/`Student`/`Internship`, sets `issuance_status = 'EMAIL_FAILED'`, records `error_details`, and exposes **Retry Email** (`POST /admin/api/assessment-candidates/<candidate_id>/retry-email`) which issues a fresh single-use token and updates `last_email_retry_at` without creating another account.
9. Candidate clicks `/activate/<token>`, sets their password (`>= 8` chars), token is permanently marked `is_used = True`, and candidate signs in with their Employee ID or email.

---

## 7. Duplicate Prevention & Security Controls

- **Database Uniqueness:** `UNIQUE` constraints on `candidate_account_issuances.candidate_id` and `candidate_account_issuances.user_id`.
- **Cross-Table Duplicate Checks:** Prevents creating duplicate `User` accounts if the candidate already registered manually or via Career Application fallback (`ALREADY_REGISTERED`).
- **Idempotency:** Repeated clicks on **Issue Credentials** for an already-issued candidate return `200` idempotently without creating duplicate accounts or sending duplicate emails; failed/pending email states route safely to retry.
- **No Plaintext Tokens or Passwords Persisted:** Permanent passwords are never generated or emailed in plaintext; activation tokens are hashed with SHA-256 (`AccountActivationToken.hash_token`) before DB storage and excluded from audit logs.
- **Access & CSRF Protection:** Protected by `@admin_bp.before_request` (`current_user.is_admin_or_staff`, `auth_realm != 'employee'`) and Flask-WTF CSRF token validation.

---

## 8. Automated Test Results (Local Verification)

Command executed:
```bash
python -m pytest tests/test_assessment_integration.py tests/test_admin.py tests/test_career_integration.py tests/test_phase1.py tests/test_authorization_boundary.py tests/test_first_login_and_allocation.py tests/test_migration.py -v
```

Result: **84 passed in 380.25s (0 failures, 0 skipped)** using mocked Assessment Site API responses and mocked Brevo HTTP calls (no real candidate emails dispatched, no production DB touched).

### New Assessment Integration Suite (`tests/test_assessment_integration.py` — 11 tests passed)
1. `test_01_and_02_only_offer_issued_candidates_appear` — Verified `EMAIL_SENT`/`ISSUED` appear while `APPROVED` and `EMAIL_FAILED` are filtered out.
2. `test_03_assessment_site_auth_failure_handled_gracefully` — Verified `401` returns structured `AUTH_FAILED` error with zero fake candidates.
3. `test_04_assessment_site_unavailable_and_timeout` — Verified network failures (`503`) and timeouts (`504`) return clear errors.
4. `test_05_missing_candidate_email_or_unissued_offer_rejected` — Verified rejection with zero DB account creation.
5. `test_06_07_08_09_successful_issuance_email_content_and_idempotency` — Verified 3-Month account creation (`12` weeks), SHA-256 token hashing, Brevo payload fields (portal URL, Employee ID, Candidate ID, role, duration, activation link, support contact, no plaintext password), and idempotent repeat click.
6. `test_07_duplicate_existing_email_prevents_second_account` — Verified existing Portal email returns `ALREADY_REGISTERED` with unchanged user count.
7. `test_10_email_failure_preserves_account_and_allows_safe_retry` — Verified Brevo `500` preserves account as `EMAIL_FAILED` (`credentials_issued_at=None`), revokes unconfirmed token, and retry succeeds without duplicating user.
8. `test_11_activation_link_sets_password_single_use_and_expiry` — Verified `/activate/<token>` sets password, enforces single-use (`400` on revisit), allows student login & dashboard access, and rejects expired tokens (`400`).
9. `test_12_admin_authorization_enforced_on_new_endpoints` — Verified unauthenticated (`401`) and student (`403`) access blocked on all Assessment API routes.
10. `test_13_and_14_create_employee_page_and_manual_fallback_intact` — Verified redesigned `/admin/employees/create` UI and preserved manual lookup elements.
11. `test_15_csrf_enforced_and_1m_track_workflow` — Verified 1-Month track (`4` weeks) creation and CSRF (`400`) rejection when `WTF_CSRF_ENABLED=True`.

### Existing Regression Suites Included in the Run (73 tests passed)
- `tests/test_admin.py` (15 passed)
- `tests/test_career_integration.py` (15 passed)
- `tests/test_phase1.py` (7 passed)
- `tests/test_authorization_boundary.py` (15 passed)
- `tests/test_first_login_and_allocation.py` (8 passed)
- `tests/test_migration.py` (13 passed)

---

## 9. Remaining Dependencies

1. **Assessment Site Backend Implementation (`anti-matrix-assessment`):**
   - Implement `GET /api/v1/offer-issued-candidates` and `GET /api/v1/offer-issued-candidates/<candidate_id>` in `routes/api.py`, secured with `ASSESSMENT_SYNC_SECRET` HMAC / `ASSESSMENT_API_KEY` verification and filtering strictly for issued offer letters.
2. **Shared Environment Variables (Internship Portal `.env`):**
   - Configure `ASSESSMENT_SITE_URL=https://assessment.antimatrix.co.in`
   - Configure `ASSESSMENT_SYNC_SECRET` and/or `ASSESSMENT_API_KEY` matching the Assessment Site.
   - Configure `BREVO_API_KEY` (or `SMTP_SERVER` / `SMTP_USER` / `SMTP_PASSWORD`) and `BREVO_SENDER_EMAIL` (`info@antimatrix.co.in`) so real onboarding emails succeed when triggered.

---

## 10. Deployment Requirements (Awaiting Approval)

No files have been deployed to the VPS, pushed to GitHub, or migrated in production. Upon your approval:
1. Deploy updated Internship Portal files to `/var/www/internship-portal/INTERN`.
2. Add the Assessment Site & Email environment variables to the Internship Portal production `.env` (without overwriting existing keys).
3. Run the non-destructive schema migration (`run_safe_schema_migrations()`) to create `candidate_account_issuances` and `account_activation_tokens`.
4. Reload `internship-portal.service` and implement/deploy the corresponding two read endpoints on `anti-matrix-assessment`.
5. Verify `/admin/employees/create` live with a test offer-issued candidate.
