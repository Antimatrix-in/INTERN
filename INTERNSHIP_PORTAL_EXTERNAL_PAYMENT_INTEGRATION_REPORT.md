# ANTI-MATRIX INTERNSHIP PORTAL — CASHFREE EXTERNAL PAYMENT HANDOFF INTEGRATION REPORT
**Production Deployment & Implementation Verification**  
**Date:** November 26, 2026  
**Status:** FULLY IMPLEMENTED, TESTED (15/15 PASSED), AND DEPLOYED TO PRODUCTION VPS  
**Portal Domain:** `https://intern.antimatrix.co.in`  
**Approved Checkout Domain:** `https://antimatrix.co.in`  
**Database:** PostgreSQL (`internship_db` on VPS / Supabase pooler)  

---

## 1. Executive Summary & Architectural Overview

### 1.1 The Domain Approval Context
Cashfree Payments has approved the primary corporate domain **`https://antimatrix.co.in`** for payment processing and checkout. The sub-domain **`https://intern.antimatrix.co.in`** (Internship Portal) is **not approved** for standalone checkout drop-in or SDK initialization. Launching Cashfree Web SDK directly on `intern.antimatrix.co.in` triggers domain verification warnings and checkout authorization rejections.

### 1.2 Two-Application Architecture
To maintain enterprise-grade security and full compliance with Cashfree’s domain approval policies, we have implemented the **Two-Application Payment Architecture**:
1. **Internship Portal (`https://intern.antimatrix.co.in`)**:
   - Manages student onboarding, tracking, deliverables, milestone grading, and administrative approval.
   - Determines completion payment eligibility.
   - **Never initializes Cashfree Web SDK** and **never opens checkout directly**.
   - Generates cryptographically secure, single-use, 10-minute payment handoffs.
   - Exposes authenticated server-to-server endpoints for billing query and payment confirmation.
   - Unlocks tamper-evident credentials (Certificates and Experience Letters) upon verified server confirmation.
2. **Corporate Website (`https://antimatrix.co.in`)**:
   - Approved by Cashfree for checkout.
   - Receives the student via handoff redirect (`?token=...&ref=...`).
   - Retrieves verified billing metadata directly from the Internship Portal.
   - Hosts the official Cashfree checkout drop-in/redirect.
   - Verifies the payment outcome directly with Cashfree.
   - Sends an authenticated server-to-server confirmation with HMAC-SHA256 signature to the Internship Portal.
   - Redirects the student back to `https://intern.antimatrix.co.in/documents`.

```
┌────────────────────────────────────────────────────────────────────────────────────────┐
│                                TWO-APPLICATION WORKFLOW                                │
└────────────────────────────────────────────────────────────────────────────────────────┘

 [Student Browser]               [Internship Portal]                 [Corporate Portal]              [Cashfree Gateway]
         │                     intern.antimatrix.co.in                 antimatrix.co.in                  cashfree.com
         │                               │                                   │                                 │
         │─── 1. Complete Milestones ───>│                                   │                                 │
         │    & Admin Approval           │                                   │                                 │
         │                               │                                   │                                 │
         │─── 2. Claim Certificate ─────>│                                   │                                 │
         │                               │── Check Eligibility               │                                 │
         │                               │── Create PaymentHandoff (10m)     │                                 │
         │<── 3. 302 Redirect ───────────│                                   │                                 │
         │       to antimatrix.co.in     │                                   │                                 │
         │                                                                   │                                 │
         │─── 4. Visit Payment URL with token & ref ────────────────────────>│                                 │
         │                                                                   │── 5. GET /handoff/<token> ─────>│
         │                               <───────────────────────────────────│      Verify Student & Amount    │
         │                                                                   │                                 │
         │                                                                   │── 6. Create Cashfree Order ────>│
         │                                                                   │<── Returns Session ID ──────────│
         │                                                                   │                                 │
         │<── 7. Render Approved Cashfree Checkout ──────────────────────────│                                 │
         │─── 8. Pay ₹1.00 via UPI / Card / NetBanking ───────────────────────────────────────────────────────>│
         │<── 9. Payment Confirmation ─────────────────────────────────────────────────────────────────────────│
         │                                                                   │                                 │
         │                                                                   │── 10. Verify with Cashfree ────>│
         │                                                                   │<── Payment Status: SUCCESS ─────│
         │                                                                   │                                 │
         │                               │<── 11. POST /api/external-payment/confirm ──────────────────────────│
         │                               │        (HMAC-SHA256 Signature + Timestamp + Raw JSON)               │
         │                               │                                   │                                 │
         │                               │── Verify HMAC Signature & Clock   │                                 │
         │                               │── Validate Amount, Token, Student │                                 │
         │                               │── Consume Handoff & Record Paid   │                                 │
         │                               │── Issue Certificate / Letter      │                                 │
         │                               │── Returns 200 OK ────────────────>│                                 │
         │                                                                   │                                 │
         │<── 12. Redirect to intern.antimatrix.co.in/documents ─────────────│                                 │
         │                               │                                                                     │
         │─── 13. Download Verified PDF Documents ──────────────────────────>│                                 │
```

---

## 2. Complete Student & Admin Workflow

1. **Internship Execution**:
   - The student completes all weekly assignments (Week 1–4 for 1-month track; Week 1–12 for 3-month track).
   - Submits GitHub repository links, demo video URLs, and project summaries.
2. **Admin Review & Approval**:
   - Administrator reviews deliverables in the Admin Supervision Console (`/admin/evaluations` or `/admin/students/<id>`).
   - Admin approves final milestones and clicks **"Approve Internship Completion"**.
   - Database flags `internship.is_completed = True`, `internship.admin_approval_status = 'APPROVED'`, and `internship.admin_approved_at = datetime.utcnow()`.
3. **Claiming Certificate**:
   - Student dashboard displays the active celebration card: `"Internship Successfully Completed & Approved"`.
   - The button prompts: **`Claim Certificate (Pay Now ₹1) →`**.
   - Student clicks this button, invoking `GET /payment/claim-certificate`.
4. **Handoff Generation**:
   - Backend verifies student session, active internship, completion flags, and admin approval.
   - Derives fee strictly from server configuration (`COMPLETION_FEE_1_MONTH = 1.0` or `COMPLETION_FEE_3_MONTH = 1.0`).
   - Cancels any existing pending handoffs for this internship to prevent race conditions.
   - Creates a new `PaymentHandoff` record with a cryptographically unpredictable token (`secrets.token_urlsafe(32)`), unique reference (`AM-HO-XXXX-timestamp-hex`), and strict 10-minute expiry (`now + timedelta(minutes=10)`).
   - Redirects browser to `https://antimatrix.co.in/payment/internship?token=<handoff_token>&ref=<reference_id>`.
5. **Payment on Approved Domain**:
   - `antimatrix.co.in` receives the token and fetches details from `https://intern.antimatrix.co.in/api/external-payment/handoff/<token>`.
   - Displays student name, employee ID, project title, and fee amount (₹1.00).
   - Student completes payment via Cashfree Redirect Checkout or Web SDK hosted on `antimatrix.co.in`.
6. **Server-to-Server Confirmation**:
   - After confirming payment with Cashfree, `antimatrix.co.in` sends an authenticated `POST` request to `https://intern.antimatrix.co.in/api/external-payment/confirm`.
   - Payload includes timestamp, handoff token, student ID, internship ID, Cashfree order ID, transaction ID, amount (1.00), currency (`INR`), and status (`SUCCESS`).
   - Request includes `X-Signature: <hmac>` and `X-Timestamp: <unix_epoch>`.
7. **Fulfillment & Document Unlocking**:
   - Internship Portal verifies signature and timestamp freshness (skew < 300s).
   - Validates student ID, internship ID, fee amount, and single-use status.
   - Marks handoff as `CONSUMED`.
   - Records successful `Payment` row in `payments` table with `status = 'SUCCESSFUL'`, `payment_status = 'paid'`, and `handoff_reference`.
   - Calls `DocumentService.issue_all_eligible_documents(internship, student)`:
     - 1-Month Intern: Generates tamper-proof **Completion Certificate** with QR code verification.
     - 3-Month Intern: Generates **Completion Certificate** AND **Official Experience Letter**.
   - Emits in-app student notification.
8. **Student Document Access**:
   - Student is returned to `https://intern.antimatrix.co.in/documents` (or via `/payment/return`).
   - Direct download links (`/documents/download/certificate` and `/documents/download/experience_letter`) return 200 OK with `application/pdf`.

---

## 3. Database Models & Schema Migration

### 3.1 Model Schema: `PaymentHandoff` (`payment_handoffs` table)
```python
class PaymentHandoff(db.Model):
    __tablename__ = 'payment_handoffs'

    id = db.Column(db.Integer, primary_key=True)
    handoff_token = db.Column(db.String(128), unique=True, nullable=False, index=True)
    reference_id = db.Column(db.String(100), unique=True, nullable=False, index=True)
    student_id = db.Column(db.Integer, db.ForeignKey('students.id'), nullable=False, index=True)
    internship_id = db.Column(db.Integer, db.ForeignKey('internships.id'), nullable=False, index=True)
    amount = db.Column(db.Float, nullable=False, default=1.0)
    currency = db.Column(db.String(10), nullable=False, default='INR')
    purpose = db.Column(db.String(255), nullable=True)
    status = db.Column(db.String(30), nullable=False, default='PENDING', index=True)  # PENDING, CONSUMED, EXPIRED, CANCELLED
    is_consumed = db.Column(db.Boolean, nullable=False, default=False)
    consumed_at = db.Column(db.DateTime, nullable=True)
    expires_at = db.Column(db.DateTime, nullable=False, index=True)
    payment_id = db.Column(db.Integer, db.ForeignKey('payments.id'), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)
```

### 3.2 Update to `Payment` Model (`payments` table)
- Added column: `handoff_reference = db.Column(db.String(100), nullable=True, index=True)`
- Tracks which external handoff generated the payment record.

### 3.3 Safe Non-Destructive Migration
Migration added to `app/db_migration.py` and executed on both the Supabase PostgreSQL database and the VPS production database (`internship_db` on `127.0.0.1:5432`):
- `CREATE TABLE IF NOT EXISTS payment_handoffs (...)`
- `CREATE UNIQUE INDEX IF NOT EXISTS ix_payment_handoffs_token ON payment_handoffs (handoff_token);`
- `CREATE UNIQUE INDEX IF NOT EXISTS ix_payment_handoffs_ref ON payment_handoffs (reference_id);`
- `ALTER TABLE payments ADD COLUMN IF NOT EXISTS handoff_reference VARCHAR(100);`
- Zero data loss, zero table drops, zero modification to existing student, employee, or milestone data.

---

## 4. API Endpoints Specification

### 4.1 Handoff Initiator (Student Action)
- **Route**: `GET /payment/claim-certificate` (also supports `POST`)
- **Access**: `@login_required` (authenticated student only)
- **Behavior**:
  - Validates `internship.is_eligible_for_payment`.
  - If already verified paid: returns 302 redirect to `/documents`.
  - If ineligible: returns 403 / redirect to dashboard with explanatory warning.
  - Generates single-use handoff and redirects to:
    `https://antimatrix.co.in/payment/internship?token=<handoff_token>&ref=<reference_id>`
  - If requested via AJAX (`X-Requested-With: XMLHttpRequest`), returns JSON (200 OK):
    ```json
    {
      "success": true,
      "token": "E1dF9xY...",
      "reference_id": "AM-HO-0001-1772069400-ABCD",
      "redirect_url": "https://antimatrix.co.in/payment/internship?token=E1dF9xY...&ref=AM-HO-0001-1772069400-ABCD",
      "amount": 1.0,
      "currency": "INR",
      "expires_at": "2026-11-26T07:10:00"
    }
    ```

### 4.2 Handoff Verification API (Query Endpoint)
- **Route**: `GET /api/external-payment/handoff/<handoff_token>`
- **Access**: Public / Server-to-server query
- **Success Response (200 OK)**:
  ```json
  {
    "success": true,
    "valid": true,
    "handoff": {
      "handoff_token": "E1dF9xY...",
      "reference_id": "AM-HO-0001-1772069400-ABCD",
      "student_id": 1,
      "student_name": "Aarav Kumar",
      "employee_id": "AM-INT-2026-001",
      "internship_id": 1,
      "track": "Web Development",
      "duration_months": 1,
      "amount": 1.0,
      "currency": "INR",
      "purpose": "Anti-Matrix Web Development Completion Credential Verification",
      "status": "PENDING",
      "is_consumed": false,
      "expires_at": "2026-11-26T07:10:00"
    }
  }
  ```
- **Error Responses**:
  - `404 Not Found`: `{"success": false, "valid": false, "error": "Payment handoff record not found."}`
  - `410 Gone` (Consumed): `{"success": false, "valid": false, "error": "Payment handoff has already been consumed."}`
  - `410 Gone` (Expired): `{"success": false, "valid": false, "error": "Payment handoff has expired (10-minute limit exceeded)."}`

### 4.3 Server-to-Server Payment Confirmation API
- **Route**: `POST /api/external-payment/confirm`
- **Access**: Server-to-server (CSRF exempt via `@csrf.exempt`)
- **Required Headers**:
  - `Content-Type: application/json`
  - `X-Signature: <base64_or_hex_hmac_sha256>`
  - `X-Timestamp: <unix_epoch_seconds>`
- **Request Body (JSON)**:
  ```json
  {
    "handoff_token": "E1dF9xY...",
    "reference_id": "AM-HO-0001-1772069400-ABCD",
    "student_id": 1,
    "internship_id": 1,
    "cashfree_order_id": "order_am_ext_20261126_001",
    "cf_payment_id": "cf_pay_987654321",
    "amount": 1.0,
    "currency": "INR",
    "payment_status": "SUCCESS"
  }
  ```
- **Success Response (200 OK)**:
  ```json
  {
    "success": true,
    "message": "Payment confirmed and credentials unlocked successfully.",
    "documents_unlocked": true,
    "order_id": "order_am_ext_20261126_001",
    "reference_id": "AM-HO-0001-1772069400-ABCD",
    "student_id": 1,
    "internship_id": 1,
    "redirect_url": "https://intern.antimatrix.co.in/documents",
    "status_code": 200
  }
  ```
- **Idempotent Duplicate Response (200 OK)**:
  ```json
  {
    "success": true,
    "message": "Payment already confirmed and credentials unlocked.",
    "already_confirmed": true,
    "order_id": "order_am_ext_20261126_001",
    "reference_id": "AM-HO-0001-1772069400-ABCD",
    "redirect_url": "https://intern.antimatrix.co.in/documents",
    "status_code": 200
  }
  ```
- **Security & Validation Failure Codes**:
  - `401 Unauthorized`: Bad HMAC signature or timestamp skew > 300s.
  - `400 Bad Request`: Expired handoff, non-SUCCESS payment, amount mismatch, currency mismatch, or student/internship ID mismatch.
  - `404 Not Found`: Unknown handoff token/reference.
  - `409 Conflict`: Handoff token already consumed by a different order.

---

## 5. Cryptographic Security & Anti-Fraud Architecture

| Security Layer | Implementation Mechanism | Purpose |
|---|---|---|
| **Cryptographic Token Entropy** | `secrets.token_urlsafe(32)` (256 bits of CSPRNG entropy) | Guarantees handoff tokens cannot be guessed, brute-forced, or enumerated. |
| **Strict Expiry Window** | Enforced 10-minute expiry (`expires_at = now + timedelta(minutes=10)`) | Prevents dangling or abandoned checkout sessions. Overdue tokens return 410 on query and 400 on confirmation. |
| **HMAC-SHA256 Authentication** | `HMAC-SHA256(secret, f"{timestamp}.{raw_body}")` | Authenticates that confirmation requests originate solely from the verified Anti-Matrix payment backend. |
| **Constant-Time Comparison** | `hmac.compare_digest(expected, provided)` | Prevents timing attacks on signature comparison. |
| **Replay Attack Defense** | Rejects requests where `abs(time.time() - float(timestamp)) > 300` | Prevents interception and replaying of confirmation requests after 5 minutes. |
| **Single-Use Enforcement** | `is_consumed = True`, `status = 'CONSUMED'`, `consumed_at = utcnow()` | Once confirmed, the token is permanently retired. Reuse attempts with different order IDs are rejected with `409 Conflict`. |
| **Duplicate Idempotency** | Checks `Payment.cashfree_order_id == cashfree_order_id` | If the same order ID is sent again, returns HTTP 200 without creating duplicate payments or corrupting records. |
| **Tamper-Proof Parameter Binding** | Validates `student_id`, `internship_id`, `amount`, and `currency` (`INR`) against DB record | Prevents parameter alteration attacks or cross-student credit hijacking. |
| **CSRF Exemption Scoping** | Only `/api/external-payment/confirm` is exempted from CSRF | All student and admin browser routes retain strict CSRF token validation. |

---

## 6. Frontend Sanitation & SDK Removal

### 6.1 Complete Removal of Cashfree Web SDK
The Internship Portal frontend has been completely sanitized to guarantee that no Cashfree SDK script is loaded and no direct SDK calls are made:
- **`app/templates/student/payment_checkout.html`**:
  - **Removed**: `<script src="https://sdk.cashfree.com/js/v3/cashfree.js"></script>`
  - **Removed**: `Cashfree({ mode: ... })` initialization.
  - **Removed**: `cashfreeInstance.checkout(checkoutOptions)`.
  - **Added**: Enterprise Secure Payment Handoff information card explaining that checkout is completed on `https://antimatrix.co.in`.
  - **Added**: Action button linking to `url_for('student.claim_certificate')`:
    `Proceed to Pay ₹1 on antimatrix.co.in →`
- **`app/templates/student/dashboard.html`**:
  - Replaced legacy payment button with:
    `Claim Certificate (Pay Now ₹1) →` linking directly to `url_for('student.claim_certificate')`.
  - Retry banner button updated to:
    `Retry Payment / Claim Certificate (₹1) →` linking to `url_for('student.claim_certificate')`.

---

## 7. Verification Test Suite & Results

### 7.1 15-Scenario External Payment Test Matrix (`tests/test_external_payment_handoff.py`)
All 15 required scenarios from the specification were implemented in a dedicated test suite and verified:

| # | Test Method Name | Scenario Tested | Result |
|---|---|---|---|
| **1** | `test_01_eligible_student_handoff_creation` | Approved student clicking Claim Certificate receives valid handoff token & 302 redirect to `antimatrix.co.in` | **PASSED** |
| **2** | `test_02_ineligible_student_rejection_milestones_incomplete` | Student with incomplete milestones is rejected (403 / redirect) | **PASSED** |
| **3** | `test_03_ineligible_student_rejection_missing_admin_approval` | Student with 100% completed tasks but missing admin approval is rejected | **PASSED** |
| **4** | `test_04_expired_handoff_token_rejection` | Handoff older than 10 minutes returns 410 on query and 400 on confirmation | **PASSED** |
| **5** | `test_05_reused_handoff_token_rejection` | Consumed handoff token rejected with 409 Conflict if reused | **PASSED** |
| **6** | `test_06_invalid_hmac_signature_rejection` | Invalid or forged HMAC signature rejected with 401 Unauthorized | **PASSED** |
| **7** | `test_07_invalid_timestamp_skew_rejection` | Timestamp skewed beyond 300 seconds rejected with 401 Unauthorized | **PASSED** |
| **8** | `test_08_student_id_mismatch_rejection` | Confirmation with mismatched student ID rejected with 400 Bad Request | **PASSED** |
| **9** | `test_09_internship_id_mismatch_rejection` | Confirmation with mismatched internship ID rejected with 400 Bad Request | **PASSED** |
| **10** | `test_10_amount_mismatch_rejection` | Confirmation with altered amount (e.g. ₹0.50 instead of ₹1.00) rejected | **PASSED** |
| **11** | `test_11_currency_mismatch_rejection` | Confirmation with non-INR currency (e.g. USD) rejected with 400 | **PASSED** |
| **12** | `test_12_duplicate_payment_confirmation_idempotency` | Duplicate identical confirmation returns HTTP 200 without creating second payment | **PASSED** |
| **13** | `test_13_payment_already_completed_redirects_to_documents` | Student who already paid is redirected directly to `/documents` when claiming | **PASSED** |
| **14** | `test_14_certificate_download_blocked_before_payment` | Unpaid approved student receives 403 Forbidden on document download route | **PASSED** |
| **15** | `test_15_verified_payment_unlocks_documents_1m_and_3m` | 1-Month intern gets Certificate (200) and Letter 404; 3-Month intern gets both Certificate (200) and Letter (200) | **PASSED** |

### 7.2 Full Regression Suite Summary
- `tests/test_external_payment_handoff.py`: **15 passed** (100% pass rate)
- `tests/test_cashfree_payment_and_completion.py`: **9 passed** (100% pass rate)
- Combined payment tests: **24 passed in 55.86s**
- Live VPS Execution: **15 passed in 22.40s** (`Ran 15 tests ... OK`)

---

## 8. Production VPS Deployment & Live Endpoint Verification

### 8.1 Deployment Details
- **VPS Host**: `145.223.23.169` (`srv2018952`)
- **Application Path**: `/var/www/internship-portal/INTERN`
- **Systemd Service**: `internship-portal.service` (Active, PID 3869708)
- **Gunicorn Master & Workers**: Master PID 3869708, Workers reloaded via `kill -HUP 3869708`
- **Database Migrations**: Executed `run_safe_schema_migrations()` on PostgreSQL database `internship_db`. Verified `PaymentHandoff.query.count() == 0` with proper indexes created.

### 8.2 Live Endpoint Verification Evidence

#### Test 1: Handoff Query API (Non-Existent Token)
```bash
curl -s -i "https://intern.antimatrix.co.in/api/external-payment/handoff/test_token_not_found"
```
**Live Production Response**:
```http
HTTP/1.1 404 NOT FOUND
Server: nginx/1.24.0 (Ubuntu)
Content-Type: application/json
Content-Length: 76

{"error":"Payment handoff record not found.","success":false,"valid":false}
```

#### Test 2: Confirmation API Without Signature
```bash
curl -s -i -X POST "https://intern.antimatrix.co.in/api/external-payment/confirm"
```
**Live Production Response**:
```http
HTTP/1.1 401 UNAUTHORIZED
Server: nginx/1.24.0 (Ubuntu)
Content-Type: application/json
Content-Length: 114

{"error":"Authentication failed: Invalid HMAC signature or expired timestamp.","status_code":401,"success":false}
```

#### Test 3: Confirmation API HTTP Method Enforcement (GET)
```bash
curl -s -i "https://intern.antimatrix.co.in/api/external-payment/confirm"
```
**Live Production Response**:
```http
HTTP/1.1 405 METHOD NOT ALLOWED
Server: nginx/1.24.0 (Ubuntu)
Allow: OPTIONS, POST

<title>405 Method Not Allowed</title>
```

#### Test 4: Live HMAC-Signed Request Verification
Executed signed request using `EXTERNAL_PAYMENT_SECRET`:
```python
secret = 'antimatrix-ext-pay-secret-2026-production-v1'
ts = str(int(time.time()))
body = json.dumps({'handoff_token': 'non_existent_token_123', 'payment_status': 'SUCCESS', 'cashfree_order_id': 'CF_123', 'cf_payment_id': 'PAY_123'})
sig = base64.b64encode(hmac.new(secret.encode('utf-8'), f'{ts}.{body}'.encode('utf-8'), hashlib.sha256).digest()).decode('utf-8')
headers = {'Content-Type': 'application/json', 'X-Signature': sig, 'X-Timestamp': ts}
r = requests.post('https://intern.antimatrix.co.in/api/external-payment/confirm', data=body, headers=headers)
```
**Live Production Response**:
```json
HTTP 404 Not Found
{"error":"Payment handoff record not found.","status_code":404,"success":false}
```
*(Verified: Signature passed without 401; token lookup correctly returned 404).*

#### Test 5: Live Replay Attack Defense (Clock Skew > 300s)
Executed signed request with `ts = now - 400s`:
**Live Production Response**:
```json
HTTP 401 Unauthorized
{"error":"Authentication failed: Invalid HMAC signature or expired timestamp.","status_code":401,"success":false}
```
*(Verified: Expired timestamp rejected immediately).*

---

## 9. Integration Contract for the Main Website (`antimatrix.co.in`)

This section contains the exact implementation guidelines for developers building the checkout handler on `https://antimatrix.co.in`:

### Step 1: Receiving the Redirect
When an eligible intern clicks "Claim Certificate", they arrive at:
```
https://antimatrix.co.in/payment/internship?token=<handoff_token>&ref=<reference_id>
```
Extract `token` and `ref` from query parameters.

### Step 2: Fetch Verified Billing Details from Internship Portal
Make a server-side `GET` request from `antimatrix.co.in` backend to:
```http
GET https://intern.antimatrix.co.in/api/external-payment/handoff/<token>
Accept: application/json
```
If response is `410 Gone`:
- Handoff expired or already consumed. Show: *"This payment link has expired. Please return to your internship dashboard to generate a new claim."*
If response is `200 OK`:
- Read `data.handoff.amount` (e.g. `1.0`), `data.handoff.student_name`, `data.handoff.track`, and `data.handoff.purpose`.
- **Never allow frontend user input to override the amount.**

### Step 3: Create Cashfree Order on `antimatrix.co.in`
Using your server-side Cashfree API credentials (`x-client-id` and `x-client-secret`):
- Endpoint: `POST https://sandbox.cashfree.com/pg/orders` (or production URL).
- `order_amount`: `data.handoff.amount` (₹1.00).
- `order_currency`: `"INR"`.
- `customer_details`:
  - `customer_id`: `f"STUDENT_{data.handoff.student_id}"`
  - `customer_name`: `data.handoff.student_name`
- `order_meta`:
  - `return_url`: `f"https://antimatrix.co.in/payment/callback?order_id={{order_id}}&token={token}&ref={ref}"`
- Receive `payment_session_id`.

### Step 4: Render Cashfree Checkout on `antimatrix.co.in`
Initialize Cashfree Web SDK or redirect:
```javascript
const cashfree = Cashfree({ mode: "sandbox" }); // or production
cashfree.checkout({
    paymentSessionId: payment_session_id,
    redirectTarget: "_self"
});
```

### Step 5: Verify Payment & Send Server-to-Server Confirmation
Once Cashfree returns `SUCCESS`:
1. Prepare payload:
   ```json
   {
     "handoff_token": "<token>",
     "reference_id": "<ref>",
     "student_id": <student_id_from_step_2>,
     "internship_id": <internship_id_from_step_2>,
     "cashfree_order_id": "<cashfree_order_id>",
     "cf_payment_id": "<cashfree_payment_id>",
     "amount": 1.0,
     "currency": "INR",
     "payment_status": "SUCCESS"
   }
   ```
2. Generate HMAC-SHA256 signature:
   ```python
   import time, hmac, hashlib, base64, json

   SECRET = "antimatrix-ext-pay-secret-2026-production-v1" # Or configure via env EXTERNAL_PAYMENT_SECRET
   timestamp = str(int(time.time()))
   raw_body = json.dumps(payload)

   signed_payload = f"{timestamp}.{raw_body}".encode('utf-8')
   signature = base64.b64encode(hmac.new(SECRET.encode('utf-8'), signed_payload, hashlib.sha256).digest()).decode('utf-8')
   ```
3. Send POST request to Internship Portal:
   ```http
   POST https://intern.antimatrix.co.in/api/external-payment/confirm
   Content-Type: application/json
   X-Signature: <signature>
   X-Timestamp: <timestamp>

   <raw_body>
   ```
4. Verify HTTP 200 response:
   - If HTTP 200: Credentials unlocked!
   - Redirect student back to:
     `https://intern.antimatrix.co.in/payment/return?ref=<ref>&status=success`
     (or directly to `https://intern.antimatrix.co.in/documents`).

---

## 10. Verification Checklist & Sign-off

- [x] **Zero Cashfree SDK on `intern.antimatrix.co.in`**: Confirmed no script tags or SDK initialization code remain in portal templates.
- [x] **Secure 10-Minute Handoff**: `PaymentHandoff` model with CSPRNG token (`secrets.token_urlsafe(32)`), unique reference ID, and 10-minute expiry window.
- [x] **Database Non-Destructive Migration**: Applied safely to Supabase and VPS PostgreSQL without altering or deleting existing records.
- [x] **Cryptographic Authentication**: HMAC-SHA256 signature verification over `f"{timestamp}.{raw_body}"` with constant-time equality check (`hmac.compare_digest`).
- [x] **Replay Attack Defense**: Rejects timestamps with > 300-second clock skew.
- [x] **Anti-Fraud Validation**: Server-enforced student ID, internship ID, fee amount (₹1.00), and currency (`INR`).
- [x] **Idempotent Confirmation**: Repeated notifications for the same Cashfree order ID return HTTP 200 without creating duplicate payments or corrupting state.
- [x] **Tamper-Proof Document Access**: 403 Forbidden enforced prior to verified payment; unlocks Certificate (1M/3M) and Experience Letter (3M only) upon payment confirmation.
- [x] **Automated Test Suite**: 15/15 unit & integration tests pass cleanly (`Ran 15 tests in 22.40s ... OK`).
- [x] **Live Production VPS Deployment**: Deployed to `145.223.23.169`, verified live with curl and Python requests (404 on invalid token, 401 on unauthenticated confirmation, 405 on GET).
