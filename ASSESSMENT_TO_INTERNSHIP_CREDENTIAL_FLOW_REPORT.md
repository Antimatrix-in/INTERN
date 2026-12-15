# Anti-Matrix — Verification & Implementation Report: Assessment-to-Internship Credential Issuance Flow

**Project:** Anti-Matrix Internship Portal (`https://intern.antimatrix.co.in`)  
**Assessment Source:** Anti-Matrix Assessment Site (`https://assessment.antimatrix.co.in`)  
**Date:** December 6, 2026  

## Overall Integration Status: `BLOCKED BY ASSESSMENT API` *(Internship Portal Side Implemented & Tested Locally; Assessment Site Read Endpoints Missing & Production Deployment Pending Approval)*

> **Honest Status Breakdown:**
> - **Internship Portal (Local Workspace):** All UI, backend endpoints, candidate validation, account creation, duplicate prevention, password-activation token flow, onboarding email delivery, and automated tests are implemented and passing (`41/41` after the final edit).
> - **Assessment Site (`https://assessment.antimatrix.co.in`):** Currently returns `HTTP 404` for `GET /api/v1/offer-issued-candidates` (verified against live Gunicorn port `8015` on VPS; `routes/api.py` only has `/api/v1/ping` and `/api/v1/sync/candidate`). Under Phase 8 safety restrictions (*"Do not modify unrelated applications"* / *"stop at the integration boundary until the API is available"*), live end-to-end fetching from the Assessment Site remains **BLOCKED BY ASSESSMENT API**.
> - **Production Internship Portal (`https://intern.antimatrix.co.in`):** Not deployed yet (`NOT_DEPLOYED_TO_VPS_PORTAL`), awaiting your explicit deployment approval.

---

## 1. Existing Implementation Verification (Phase 1 — Production Baseline)

Before adding local changes, the deployed Internship Portal (`/var/www/internship-portal/INTERN`) and Assessment Site (`/var/www/anti-matrix-assessment`) were inspected read-only:

| Verification Question | Deployed Production Status | Evidence & Finding |
|---|---|---|
| 1. Is there already an API connecting the Assessment Site and Internship Portal? | **MISSING** | Assessment Site `routes/api.py` only has `GET /api/v1/ping` and `POST /api/v1/sync/candidate` (inbound from careers portal). Live `GET /api/v1/offer-issued-candidates` returns `404`. |
| 2. Does the API retrieve candidates whose offer letters are issued? | **MISSING** | No Assessment Site endpoint queries `offer_letters` (`status IN ('EMAIL_SENT', 'ISSUED')`). |
| 3. Is the candidate list displayed in the Internship Portal admin dashboard? | **MISSING** | Production `/admin/employees/create` (`create_employee.html`) only renders the legacy manual `applicationIdInput` lookup form. |
| 4. Does an Issue Credentials button already exist? | **MISSING** | Production `/admin/employees/create` has no Assessment candidate table or Issue Credentials action. |
| 5. Does clicking it create an employee account? | **PARTIALLY IMPLEMENTED** *(legacy manual flow only)* | Production `POST /admin/employees/create` creates accounts only from local/career `applications` via `CareerIntegrationService.create_or_link_employee_from_application`, not from Assessment Site offer-issued candidates. |
| 6. Are candidate details mapped correctly? | **PARTIALLY IMPLEMENTED** *(legacy manual flow only)* | Existing `CareerIntegrationService` maps `Application` fields to `User`, `Student`, and `Internship`, but lacked `candidate_account_issuances` mapping Assessment Candidate ID <-> Employee ID <-> User ID <-> Internship ID. |
| 7. Are login credentials emailed successfully? | **MISSING** *(in Internship Portal)* | Internship Portal had no email service/templates configured (`BREVO_API_KEY` / SMTP integration was only present in corporate website and Assessment Site). Legacy manual creation only displayed a one-time plaintext temp password on screen. |
| 8. Is duplicate account creation prevented? | **EXISTING** *(for `Application` / `User` email)* / **MISSING** *(for Assessment Site candidates)* | Legacy `CareerIntegrationService` checks `is_converted_to_employee` and `User.email`. Assessment candidate ID uniqueness (`candidate_account_issuances`) and single-use activation tokens did not exist in production. |

### Offer Issuance Logic Verified on Assessment Site
Read-only inspection of `/var/www/anti-matrix-assessment/models/offer_letter.py` and `services/offer_letter_service.py` confirmed:
- `OfferLetter.status` transitions: `PENDING_APPROVAL` → `APPROVED` (preview approved only) → `send_approved_offer_letter()` dispatches PDF via Brevo → `status = 'EMAIL_SENT'`, `email_status = 'ACCEPTED'`, `sent_at` timestamp recorded.
- Failed sends are marked `status = 'EMAIL_FAILED'`, `email_status = 'FAILED'`; superseded offers are marked `'REISSUED'`; rejected offers are marked `'REJECTED'`.
- Therefore, **shortlisted or `APPROVED`-only candidates have NOT received issued offer letters**. Only active records with `status IN ('EMAIL_SENT', 'ISSUED')` and `email_status NOT IN ('FAILED')` qualify.

---

## 2. Missing Functionality (Across Live Two-App Integration Boundary)

1. **Assessment Site Backend Endpoints (Outside This Repository):**
   - `GET /api/v1/offer-issued-candidates` and `GET /api/v1/offer-issued-candidates/<candidate_id>` still need to be added to `/var/www/anti-matrix-assessment/routes/api.py` and deployed.
2. **Production Internship Portal Environment & Deployment:**
   - Local changes have not yet been deployed to `intern.antimatrix.co.in` (per Phase 8 rules).
   - Shared auth secrets (`ASSESSMENT_SYNC_SECRET` / `ASSESSMENT_API_KEY`) and email provider credentials (`BREVO_API_KEY` or `SMTP_*`) must be added to Internship Portal production `.env` before live use.
   - Note from local DNS check: `assessment.antimatrix.co.in` failed DNS lookup locally while `/var/www/anti-matrix-assessment/nginx-assessment.conf` lists both `assesment.antimatrix.co.in` and `assessment.antimatrix.co.in` forwarding to `127.0.0.1:8015`. DNS / Nginx routing from `intern.antimatrix.co.in` to the Assessment Site should be verified during deployment.

---

## 3. Files Modified & Added (Local Workspace Only)

### Modified Files
- [config.py](file:///c:/Users/Prave/Desktop/ANTI-MATRIX/INTERN/INTERN/config.py) — Added `ASSESSMENT_SITE_URL`, `ASSESSMENT_API_KEY`, `ASSESSMENT_SYNC_SECRET`, `ASSESSMENT_API_TIMEOUT`, `ASSESSMENT_OFFER_CANDIDATES_ENDPOINT`, `BREVO_API_KEY`, `BREVO_SENDER_EMAIL`, `BREVO_SENDER_NAME`, `SMTP_*`, `SUPPORT_EMAIL`, `COMPANY_WEBSITE`, `INTERNSHIP_PORTAL_URL`, `ACTIVATION_TOKEN_EXPIRY_HOURS`, and `MAIL_SUPPRESS_SEND`.
- [app/models.py](file:///c:/Users/Prave/Desktop/ANTI-MATRIX/INTERN/INTERN/app/models.py) — Added `CandidateAccountIssuance` (`candidate_account_issuances`) and `AccountActivationToken` (`account_activation_tokens`).
- [app/db_migration.py](file:///c:/Users/Prave/Desktop/ANTI-MATRIX/INTERN/INTERN/app/db_migration.py) — Added non-destructive `CREATE TABLE IF NOT EXISTS` DDL and unique indexes in `run_safe_schema_migrations`.
- [app/__init__.py](file:///c:/Users/Prave/Desktop/ANTI-MATRIX/INTERN/INTERN/app/__init__.py) — Ensured `/admin/api/` returns JSON `401`/`400`/`500` responses for auth/CSRF/server errors.
- [app/admin/routes.py](file:///c:/Users/Prave/Desktop/ANTI-MATRIX/INTERN/INTERN/app/admin/routes.py) — Added `/admin/api/assessment-candidates`, `/admin/api/assessment-candidates/<candidate_id>/issue-credentials`, `/admin/api/assessment-candidates/<candidate_id>/retry-email`, and issuance context in `create_employee` and `employee_detail` while retaining manual lookup routes.
- [app/auth/forms.py](file:///c:/Users/Prave/Desktop/ANTI-MATRIX/INTERN/INTERN/app/auth/forms.py) — Added `ActivateAccountForm`.
- [app/auth/routes.py](file:///c:/Users/Prave/Desktop/ANTI-MATRIX/INTERN/INTERN/app/auth/routes.py) — Added `/activate/<token>` (`GET`, `POST`) and allowed `/activate/` in `enforce_password_change_guard`.
- [app/templates/admin/create_employee.html](file:///c:/Users/Prave/Desktop/ANTI-MATRIX/INTERN/INTERN/app/templates/admin/create_employee.html) — Redesigned with 10-column Assessment candidate table, search/filter controls, Refresh button, pagination, confirmation modal, Retry Email controls, local tracking log, and preserved manual Application ID fallback section.
- [app/templates/admin/student_detail.html](file:///c:/Users/Prave/Desktop/ANTI-MATRIX/INTERN/INTERN/app/templates/admin/student_detail.html) — Added Assessment Site credential issuance tracking block on employee profile.

### New Files
- [app/services/assessment_client.py](file:///c:/Users/Prave/Desktop/ANTI-MATRIX/INTERN/INTERN/app/services/assessment_client.py) — Server-to-server HTTP client (`AssessmentSiteClient`) for fetching and revalidating offer-issued candidates.
- [app/services/onboarding_email_service.py](file:///c:/Users/Prave/Desktop/ANTI-MATRIX/INTERN/INTERN/app/services/onboarding_email_service.py) — Anti-Matrix onboarding email builder & Brevo/SMTP dispatcher (`OnboardingEmailService`).
- [app/services/candidate_onboarding_service.py](file:///c:/Users/Prave/Desktop/ANTI-MATRIX/INTERN/INTERN/app/services/candidate_onboarding_service.py) — Account creation, duplicate prevention, token hashing, retry, and activation service (`CandidateOnboardingService`).
- [app/templates/auth/activate_account.html](file:///c:/Users/Prave/Desktop/ANTI-MATRIX/INTERN/INTERN/app/templates/auth/activate_account.html) — Password setup UI for single-use activation tokens.
- [tests/test_assessment_integration.py](file:///c:/Users/Prave/Desktop/ANTI-MATRIX/INTERN/INTERN/tests/test_assessment_integration.py) — Automated test suite validating Assessment integration, issuance, email delivery/retry, activation links, auth, and CSRF.
- `ASSESSMENT_TO_INTERNSHIP_CREDENTIAL_FLOW_REPORT.md` — This report.

---

## 4. Assessment API Integration Status

- **Internship Portal Client (`AssessmentSiteClient`):** Implemented. Uses server-side `requests.get` with `X-Sync-Timestamp` + `X-Sync-Signature` (HMAC-SHA256 matching Assessment Site's `candidate_sync_service.py` convention) plus `Authorization: Bearer` / `X-API-Key` headers. No credentials are exposed to browser JS.
- **Assessment Site Server (`https://assessment.antimatrix.co.in`):** Currently missing the required read endpoints (`/api/v1/ping` returns `200 OK`, `/api/v1/offer-issued-candidates` returns `404`).

### Required API Contract on Assessment Site (`routes/api.py`)
1. `GET /api/v1/offer-issued-candidates?page=1&per_page=15&search=...`
   - Must query active `OfferLetter` joined with `Candidate` / `User` where `OfferLetter.status IN ('EMAIL_SENT', 'ISSUED')` and `OfferLetter.email_status != 'FAILED'`.
   - Returns `candidates` array (`candidate_id`/`application_id`, `candidate_name`, `email`, `mobile`, `offered_role`, `internship_duration`, `offer_status`, `email_status`, `offer_letter_number`, `offer_issued_at`) + `pagination` (`page`, `per_page`, `total`, `pages`).
2. `GET /api/v1/offer-issued-candidates/<candidate_id>`
   - Revalidates an individual candidate's current offer-issued status before the Internship Portal creates their account.

---

## 5. Candidate Fetching Functionality

- **Endpoint:** `GET /admin/api/assessment-candidates` (`app/admin/routes.py`)
- Calls `AssessmentSiteClient.fetch_offer_issued_candidates(page=..., per_page=..., search=...)`.
- Enforces defense-in-depth eligibility validation (`AssessmentSiteClient.is_offer_issued`): keeps only `offer_status in {'ISSUED', 'EMAIL_SENT'}` and rejects `APPROVED`, `PENDING_APPROVAL`, `GENERATED`, `SHORTLISTED`, `REJECTED`, `REISSUED`, and `EMAIL_FAILED`.
- Enriches candidates via batched queries (`CandidateOnboardingService.enrich_candidates_with_portal_status`) with live Portal state (`Account Status`: `Pending` / `Created`; `Email Status`: `Pending` / `Sent` / `Failed`; `Employee ID`).
- Gracefully surfaces upstream `401`/`403` (`AUTH_FAILED`), `404` (`ENDPOINT_NOT_FOUND`), `503` (`UNAVAILABLE`), and `504` (`TIMEOUT`) errors without creating fake data.

---

## 6. Admin Dashboard Changes (`app/templates/admin/create_employee.html`)

Updated `/admin/employees/create` to display:
- **10-Column Candidate Table:** `Candidate ID` | `Candidate Name` | `Email` | `Mobile` | `Internship Role` | `Duration` | `Offer Status` (`Issued`) | `Account Status` (`Pending` / `Created` + `Employee ID`) | `Email Status` (`Pending` / `Sent` / `Failed`) | `Action` (`Issue Credentials`, `Retry Email`, or `View Profile →`).
- **Controls:** Search by name/email/candidate ID, Offer Status filter, Account Status filter (`Pending` / `Created`), **Refresh Candidates** button, loading indicator row, error banner with retry button, and pagination (`Previous` / `Next`).
- **Local Audit Tracking Panel:** Lists `CandidateAccountIssuance` records so admins can track and retry failed emails even if the Assessment Site is temporarily unreachable.
- **Preserved Fallback:** Manual Application ID Lookup remains cleanly separated below the Assessment table.

---

## 7. Credential Issuance Functionality (`CandidateOnboardingService`)

When admin confirms in the modal (`POST /admin/api/assessment-candidates/<candidate_id>/issue-credentials`):
1. Revalidates candidate live via `AssessmentSiteClient.fetch_candidate_by_id(candidate_id)` (rejects if unavailable, offer not issued, or email missing).
2. Checks duplicate prevention (`CandidateAccountIssuance.candidate_id`, `User.email`, `Application.application_no`).
3. Reuses existing Portal logic (`generate_next_employee_id()`, `InternshipPlan` 1-month/3-month, `get_approved_mentors()`, `College`, `Department`, `ProblemAllocationService` with safe pool fallback) to create `User` (`role='student'`, unguessable random password hash), `Student`, `Application`, and `Internship`.
4. Creates `CandidateAccountIssuance` linking `candidate_id`, `employee_id`, `user_id`, `student_id`, and `internship_id`.
5. Generates a 256-bit single-use token (`secrets.token_urlsafe(32)`), persists only `sha256(raw_token)` in `account_activation_tokens` (48-hour expiry), and calls `OnboardingEmailService.send_activation_email(...)`.
6. Marks `CREDENTIALS_SENT` only if the email provider confirms acceptance; if delivery fails, revokes the unconfirmed token, keeps the created account intact as `EMAIL_FAILED`, and supports safe retry via `POST /admin/api/assessment-candidates/<candidate_id>/retry-email` without creating another user.
7. Candidate completes activation on `GET/POST /activate/<token>`, sets their password (`>= 8` chars), and signs in normally.

---

## 8. Email Implementation (`OnboardingEmailService`)

- **Subject:** `Welcome to Anti-Matrix — Your Internship Portal Credentials`
- **Included Fields (HTML + Plain Text):** Candidate name, Employee ID (`AM-INT-XXXX`), Username (registered email), Internship role, Internship duration, Internship Portal URL (`https://intern.antimatrix.co.in`), single-use activation link (`/activate/<token>`), password setup instructions, and configured support contact (`SUPPORT_EMAIL`, defaulting to `info@antimatrix.co.in`).
- **Security:** Permanent passwords are never generated in plaintext or sent via email.
- **Providers:** Brevo API v3 (`BREVO_API_KEY`) and SMTP relay fallback (`SMTP_SERVER`), plus `MAIL_SUPPRESS_SEND` for testing.

---

## 9. Database Mapping & Duplicate Prevention

4-way relationship stored in `candidate_account_issuances`:
```
Assessment Site candidate_id (UNIQUE)
        │
Internship Portal employee_id (AM-INT-XXXX)
        │
Internship Portal user_id (UNIQUE FK -> users.id)
        │
student_id (FK -> students.id) / internship_id (FK -> internships.id) / application_id (AM-APP-...)
```
- **DB-Level Enforcement:** `UNIQUE` constraints on `candidate_account_issuances.candidate_id`, `candidate_account_issuances.user_id`, and `account_activation_tokens.token_hash`.
- **Idempotency & Security:** Repeat clicks on `Issue Credentials` never create a second user/student/internship; admin routes enforce `@login_required`, `is_admin_or_staff`, `session['auth_realm'] != 'employee'`, and CSRF validation. Activation tokens are single-use (`is_used`), time-limited (`expires_at`), and stored strictly as SHA-256 hashes.

---

## 10. Automated Test Results

After the final edit, ran:
```bash
python -m pytest tests/test_assessment_integration.py tests/test_admin.py tests/test_career_integration.py -v
```
- **Result:** **41 passed in 112.36s (0 failed, 0 skipped)** using mocked Assessment Site API and Brevo responses (no real candidate emails sent).
  - `tests/test_assessment_integration.py`: **11 passed** (covering all 13 Phase 7 scenarios: offer-issued inclusion, non-issued exclusion, candidate field mapping, auth/unavailable errors, missing email rejection, 1M/3M account creation, Employee ID generation, email subject/username/body verification, repeat click idempotency, existing account identification, email failure & safe retry, expired/reused activation link rejection, unauthorized/CSRF rejection, redesigned page & manual fallback).
  - `tests/test_admin.py`: **15 passed**
  - `tests/test_career_integration.py`: **15 passed**

---

## 11. Remaining Dependencies

1. **Assessment Site Backend Work:** Implement and deploy `GET /api/v1/offer-issued-candidates` and `GET /api/v1/offer-issued-candidates/<candidate_id>` on `/var/www/anti-matrix-assessment/routes/api.py` (port `8015`).
2. **Hostname / DNS Resolution:** Ensure `assessment.antimatrix.co.in` resolves cleanly from the Internship Portal server (or configure `ASSESSMENT_SITE_URL` appropriately in production `.env` once approved).
3. **Production `.env` Variables (Internship Portal):** Configure `ASSESSMENT_SYNC_SECRET` / `ASSESSMENT_API_KEY`, `ASSESSMENT_SITE_URL`, and `BREVO_API_KEY` (or SMTP relay credentials).

---

## 12. Production Deployment Requirements (Waiting for Approval)

No production files were modified, no commits were pushed to GitHub, and no production services were restarted. Once you approve deployment:
1. Add the two read endpoints to the Assessment Site and verify `GET /api/v1/offer-issued-candidates`.
2. Deploy updated Internship Portal files to `/var/www/internship-portal/INTERN`.
3. Add required Assessment API and Brevo/SMTP environment variables to `/var/www/internship-portal/INTERN/.env` safely without overwriting existing variables.
4. Run non-destructive schema migration (`run_safe_schema_migrations`) to create `candidate_account_issuances` and `account_activation_tokens`.
5. Reload `internship-portal.service` and test live candidate fetch & issuance cleanly.
