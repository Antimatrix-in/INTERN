import base64
import hashlib
import hmac
import json
import time
import unittest
from datetime import datetime, timedelta

from app import create_app
from app.extensions import db
from app.models import (
    User, Student, Internship, InternshipPlan, ProjectAssignment,
    WeeklyMilestone, Payment, PaymentHandoff, Notification
)
from app.seed import seed_initial_data
from app.services.external_payment_service import ExternalPaymentService
from tests.test_config import TestConfig


class ExternalPaymentHandoffTestCase(unittest.TestCase):
    """
    Comprehensive verification suite for the Two-Application Cashfree External Payment Architecture:
    1. Eligible student handoff creation (200 / 302 redirect to antimatrix.co.in)
    2. Ineligible student rejection (milestones incomplete)
    3. Ineligible student rejection (missing admin approval)
    4. Expired handoff token rejection (>10 minutes)
    5. Reused handoff token rejection (single-use enforcement)
    6. Invalid HMAC signature rejection (401 Unauthorized)
    7. Invalid timestamp rejection (clock skew > 300s -> 401)
    8. Student ID mismatch rejection (400 Bad Request)
    9. Internship ID mismatch rejection (400 Bad Request)
    10. Amount mismatch rejection (400 Bad Request)
    11. Currency mismatch rejection (400 Bad Request)
    12. Duplicate payment confirmation idempotency (HTTP 200, no double charge)
    13. Payment already completed (redirect to /documents)
    14. Certificate download blocked before payment (HTTP 403 Forbidden)
    15. Verified payment unlocks Certificate (1M & 3M) and Experience Letter (3M only; 1M gets 404)
    """

    def setUp(self):
        self.app = create_app(TestConfig)
        self.app.config.update({
            'COMPLETION_FEE_1_MONTH': 1.0,
            'COMPLETION_FEE_3_MONTH': 1.0,
            'EXTERNAL_PAYMENT_SECRET': 'test-secret-key-external-handoff-2026',
            'MAIN_WEBSITE_PAYMENT_URL': 'https://antimatrix.co.in/payment/internship',
            'EXTERNAL_HANDOFF_EXPIRY_MINUTES': 10,
            'ALLOWLISTED_RETURN_URL': 'https://intern.antimatrix.co.in/documents',
            'WTF_CSRF_ENABLED': False
        })

        with self.app.app_context():
            db.drop_all()
            db.create_all()
            seed_initial_data()

        self.client = self.app.test_client()

    def tearDown(self):
        with self.app.app_context():
            db.session.remove()
            db.drop_all()

    def _login(self, employee_id, password='Student@2026Password!'):
        return self.client.post('/login', data={
            'employee_id': employee_id,
            'password': password
        }, follow_redirects=True)

    def _login_admin(self, email='admin@antimatrix.com', password='Admin@2026Password!'):
        return self.client.post('/admin/login', data={
            'email_or_id': email,
            'password': password
        }, follow_redirects=True)

    def _logout(self):
        return self.client.get('/logout', follow_redirects=True)

    def _logout(self):
        return self.client.get('/logout', follow_redirects=True)

    def _approve_internship(self, student_uid):
        with self.app.app_context():
            student = Student.query.filter_by(student_uid=student_uid).first()
            intern = student.active_internship
            assignment = intern.active_assignment
            for m in assignment.weekly_milestones:
                m.status = 'APPROVED'
                m.completion_percentage = 100
                m.submission_text = 'Completed tasks and submitted deliverables.'
            assignment.is_completed = True
            intern.is_completed = True
            intern.admin_approval_status = 'APPROVED'
            intern.admin_approved_at = datetime.utcnow()
            intern.status = 'COMPLETED'
            db.session.commit()

    def _generate_signature(self, timestamp, body_str):
        secret = self.app.config['EXTERNAL_PAYMENT_SECRET']
        payload = f"{timestamp}.{body_str}".encode('utf-8')
        sig = hmac.new(secret.encode('utf-8'), payload, hashlib.sha256).digest()
        return base64.b64encode(sig).decode('utf-8')

    # ─── 1. Eligible Student Handoff Creation ─────────────────────────────────

    def test_01_eligible_student_handoff_creation(self):
        """Approved student clicking Claim Certificate receives valid handoff token & antimatrix.co.in redirect."""
        self._approve_internship('AM-INT-2026-001')
        self._login('AM-INT-2026-001')

        # Test AJAX handoff generation
        resp = self.client.get('/payment/claim-certificate', headers={'X-Requested-With': 'XMLHttpRequest'})
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertTrue(data['success'])
        self.assertIn('token', data)
        self.assertIn('reference_id', data)
        self.assertIn('https://antimatrix.co.in/payment/internship', data['redirect_url'])
        self.assertEqual(data['amount'], 1.0)
        self.assertEqual(data['currency'], 'INR')

        # Verify record in DB
        with self.app.app_context():
            handoff = PaymentHandoff.query.filter_by(handoff_token=data['token']).first()
            self.assertIsNotNone(handoff)
            self.assertEqual(handoff.status, 'PENDING')
            self.assertFalse(handoff.is_consumed)
            self.assertEqual(handoff.amount, 1.0)

        # Test regular browser GET redirect
        browser_resp = self.client.get('/payment/claim-certificate')
        self.assertEqual(browser_resp.status_code, 302)
        self.assertTrue(browser_resp.location.startswith('https://antimatrix.co.in/payment/internship'))

    # ─── 2. Ineligible Student (Milestones Incomplete) ──────────────────────────

    def test_02_ineligible_student_rejection_milestones_incomplete(self):
        """Student with incomplete milestones is rejected with 403 / redirect to dashboard."""
        self._login('AM-INT-2026-001')

        resp = self.client.get('/payment/claim-certificate', headers={'X-Requested-With': 'XMLHttpRequest'})
        self.assertEqual(resp.status_code, 403)
        data = resp.get_json()
        self.assertFalse(data['success'])
        self.assertIn('Certificate claim is not available', data['error'])

        # Verify no handoff created
        with self.app.app_context():
            student = Student.query.filter_by(student_uid='AM-INT-2026-001').first()
            count = PaymentHandoff.query.filter_by(student_id=student.id).count()
            self.assertEqual(count, 0)

    # ─── 3. Ineligible Student (Missing Admin Approval) ────────────────────────

    def test_03_ineligible_student_rejection_missing_admin_approval(self):
        """Student with 100% completed tasks but missing explicit admin approval is rejected."""
        with self.app.app_context():
            student = Student.query.filter_by(student_uid='AM-INT-2026-001').first()
            intern = student.active_internship
            for m in intern.assignments.first().weekly_milestones:
                m.status = 'APPROVED'
                m.completion_percentage = 100
            intern.is_completed = True
            intern.admin_approval_status = 'PENDING'  # Admin has not approved yet
            db.session.commit()

        self._login('AM-INT-2026-001')
        resp = self.client.get('/payment/claim-certificate', follow_redirects=True)
        self.assertIn(b'Certificate claim is not available', resp.data)

        with self.app.app_context():
            student = Student.query.filter_by(student_uid='AM-INT-2026-001').first()
            self.assertEqual(PaymentHandoff.query.filter_by(student_id=student.id).count(), 0)

    # ─── 4. Expired Handoff Token Rejection ────────────────────────────────────

    def test_04_expired_handoff_token_rejection(self):
        """Handoff older than 10 minutes is rejected on retrieval and confirmation."""
        self._approve_internship('AM-INT-2026-001')
        with self.app.app_context():
            student = Student.query.filter_by(student_uid='AM-INT-2026-001').first()
            intern = student.active_internship
            student_id = student.id
            internship_id = intern.id
            handoff = PaymentHandoff(
                handoff_token='expired_token_12345',
                reference_id='AM-HO-EXP-001',
                student_id=student_id,
                internship_id=internship_id,
                amount=1.0,
                currency='INR',
                purpose='Expired Handoff Test',
                status='PENDING',
                is_consumed=False,
                expires_at=datetime.utcnow() - timedelta(minutes=5)  # Expired 5 mins ago
            )
            db.session.add(handoff)
            db.session.commit()

        # Check retrieval returns 410 Gone
        retrieval_resp = self.client.get('/api/external-payment/handoff/expired_token_12345')
        self.assertEqual(retrieval_resp.status_code, 410)

        # Check confirmation returns 400 Bad Request
        now_ts = str(int(time.time()))
        payload = {
            'handoff_token': 'expired_token_12345',
            'reference_id': 'AM-HO-EXP-001',
            'student_id': student_id,
            'internship_id': internship_id,
            'cashfree_order_id': 'CF_ORDER_EXP_001',
            'cf_payment_id': 'CF_PAY_EXP_001',
            'amount': 1.0,
            'currency': 'INR',
            'payment_status': 'SUCCESS'
        }
        raw_body = json.dumps(payload)
        sig = self._generate_signature(now_ts, raw_body)

        confirm_resp = self.client.post(
            '/api/external-payment/confirm',
            data=raw_body,
            headers={
                'Content-Type': 'application/json',
                'X-Signature': sig,
                'X-Timestamp': now_ts
            }
        )
        self.assertEqual(confirm_resp.status_code, 400)
        self.assertIn('expired', confirm_resp.get_json()['error'].lower())

    # ─── 5. Reused Handoff Token Rejection (Single-Use Enforcement) ───────────

    def test_05_reused_handoff_token_rejection(self):
        """A consumed handoff token cannot be reused for a different payment (409 Conflict)."""
        self._approve_internship('AM-INT-2026-001')
        with self.app.app_context():
            student = Student.query.filter_by(student_uid='AM-INT-2026-001').first()
            intern = student.active_internship
            student_id = student.id
            internship_id = intern.id
            handoff = PaymentHandoff(
                handoff_token='consumed_token_abc',
                reference_id='AM-HO-CONSUMED-001',
                student_id=student_id,
                internship_id=internship_id,
                amount=1.0,
                currency='INR',
                purpose='Single Use Test',
                status='CONSUMED',
                is_consumed=True,
                consumed_at=datetime.utcnow(),
                expires_at=datetime.utcnow() + timedelta(minutes=10)
            )
            db.session.add(handoff)
            db.session.commit()

        now_ts = str(int(time.time()))
        payload = {
            'handoff_token': 'consumed_token_abc',
            'reference_id': 'AM-HO-CONSUMED-001',
            'student_id': student_id,
            'internship_id': internship_id,
            'cashfree_order_id': 'CF_NEW_ORDER_DIFFERENT',
            'cf_payment_id': 'CF_NEW_PAY_DIFFERENT',
            'amount': 1.0,
            'currency': 'INR',
            'payment_status': 'SUCCESS'
        }
        raw_body = json.dumps(payload)
        sig = self._generate_signature(now_ts, raw_body)

        resp = self.client.post(
            '/api/external-payment/confirm',
            data=raw_body,
            headers={
                'Content-Type': 'application/json',
                'X-Signature': sig,
                'X-Timestamp': now_ts
            }
        )
        self.assertEqual(resp.status_code, 409)
        self.assertIn('already been consumed', resp.get_json()['error'].lower())

    # ─── 6. Invalid HMAC Signature Rejection ──────────────────────────────────

    def test_06_invalid_hmac_signature_rejection(self):
        """Endpoint rejects requests with corrupted or invalid HMAC signature with 401."""
        now_ts = str(int(time.time()))
        raw_body = json.dumps({'payment_status': 'SUCCESS'})
        bad_sig = "invalid_base64_signature_here"

        resp = self.client.post(
            '/api/external-payment/confirm',
            data=raw_body,
            headers={
                'Content-Type': 'application/json',
                'X-Signature': bad_sig,
                'X-Timestamp': now_ts
            }
        )
        self.assertEqual(resp.status_code, 401)
        self.assertIn('Authentication failed', resp.get_json()['error'])

    # ─── 7. Invalid Timestamp Skew Rejection (Replay Attack Defense) ──────────

    def test_07_invalid_timestamp_skew_rejection(self):
        """Endpoint rejects requests where timestamp is skewed beyond 300 seconds."""
        old_ts = str(int(time.time()) - 350)  # 350 seconds ago (max skew is 300)
        raw_body = json.dumps({'payment_status': 'SUCCESS'})
        sig = self._generate_signature(old_ts, raw_body)

        resp = self.client.post(
            '/api/external-payment/confirm',
            data=raw_body,
            headers={
                'Content-Type': 'application/json',
                'X-Signature': sig,
                'X-Timestamp': old_ts
            }
        )
        self.assertEqual(resp.status_code, 401)

    # ─── 8. Student ID Mismatch Rejection ─────────────────────────────────────

    def test_08_student_id_mismatch_rejection(self):
        """Confirmation payload containing a mismatched student_id is rejected with 400."""
        self._approve_internship('AM-INT-2026-001')
        with self.app.app_context():
            student = Student.query.filter_by(student_uid='AM-INT-2026-001').first()
            intern = student.active_internship
            student_id = student.id
            internship_id = intern.id
            handoff = PaymentHandoff(
                handoff_token='valid_token_student_test',
                reference_id='AM-HO-STU-001',
                student_id=student_id,
                internship_id=internship_id,
                amount=1.0,
                currency='INR',
                status='PENDING',
                expires_at=datetime.utcnow() + timedelta(minutes=10)
            )
            db.session.add(handoff)
            db.session.commit()

        wrong_student_id = student_id + 9999
        now_ts = str(int(time.time()))
        payload = {
            'handoff_token': 'valid_token_student_test',
            'student_id': wrong_student_id,
            'internship_id': internship_id,
            'cashfree_order_id': 'CF_ORD_STU_MISMATCH',
            'cf_payment_id': 'CF_PAY_STU_MISMATCH',
            'amount': 1.0,
            'currency': 'INR',
            'payment_status': 'SUCCESS'
        }
        raw_body = json.dumps(payload)
        sig = self._generate_signature(now_ts, raw_body)

        resp = self.client.post(
            '/api/external-payment/confirm',
            data=raw_body,
            headers={'Content-Type': 'application/json', 'X-Signature': sig, 'X-Timestamp': now_ts}
        )
        self.assertEqual(resp.status_code, 400)
        self.assertIn('Student identity mismatch', resp.get_json()['error'])

    # ─── 9. Internship ID Mismatch Rejection ──────────────────────────────────

    def test_09_internship_id_mismatch_rejection(self):
        """Confirmation payload containing a mismatched internship_id is rejected with 400."""
        self._approve_internship('AM-INT-2026-001')
        with self.app.app_context():
            student = Student.query.filter_by(student_uid='AM-INT-2026-001').first()
            intern = student.active_internship
            student_id = student.id
            internship_id = intern.id
            handoff = PaymentHandoff(
                handoff_token='valid_token_intern_test',
                reference_id='AM-HO-INT-001',
                student_id=student_id,
                internship_id=internship_id,
                amount=1.0,
                currency='INR',
                status='PENDING',
                expires_at=datetime.utcnow() + timedelta(minutes=10)
            )
            db.session.add(handoff)
            db.session.commit()

        wrong_internship_id = internship_id + 8888
        now_ts = str(int(time.time()))
        payload = {
            'handoff_token': 'valid_token_intern_test',
            'student_id': student_id,
            'internship_id': wrong_internship_id,
            'cashfree_order_id': 'CF_ORD_INT_MISMATCH',
            'cf_payment_id': 'CF_PAY_INT_MISMATCH',
            'amount': 1.0,
            'currency': 'INR',
            'payment_status': 'SUCCESS'
        }
        raw_body = json.dumps(payload)
        sig = self._generate_signature(now_ts, raw_body)

        resp = self.client.post(
            '/api/external-payment/confirm',
            data=raw_body,
            headers={'Content-Type': 'application/json', 'X-Signature': sig, 'X-Timestamp': now_ts}
        )
        self.assertEqual(resp.status_code, 400)
        self.assertIn('Internship record mismatch', resp.get_json()['error'])

    # ─── 10. Amount Mismatch Rejection ────────────────────────────────────────

    def test_10_amount_mismatch_rejection(self):
        """Confirmation payload with altered amount (e.g. ₹0.50 instead of ₹1.00) is rejected."""
        self._approve_internship('AM-INT-2026-001')
        with self.app.app_context():
            student = Student.query.filter_by(student_uid='AM-INT-2026-001').first()
            intern = student.active_internship
            student_id = student.id
            internship_id = intern.id
            handoff = PaymentHandoff(
                handoff_token='valid_token_amount_test',
                reference_id='AM-HO-AMT-001',
                student_id=student_id,
                internship_id=internship_id,
                amount=1.0,
                currency='INR',
                status='PENDING',
                expires_at=datetime.utcnow() + timedelta(minutes=10)
            )
            db.session.add(handoff)
            db.session.commit()

        now_ts = str(int(time.time()))
        payload = {
            'handoff_token': 'valid_token_amount_test',
            'student_id': student_id,
            'internship_id': internship_id,
            'cashfree_order_id': 'CF_ORD_AMT_MISMATCH',
            'cf_payment_id': 'CF_PAY_AMT_MISMATCH',
            'amount': 0.50,  # Wrong amount
            'currency': 'INR',
            'payment_status': 'SUCCESS'
        }
        raw_body = json.dumps(payload)
        sig = self._generate_signature(now_ts, raw_body)

        resp = self.client.post(
            '/api/external-payment/confirm',
            data=raw_body,
            headers={'Content-Type': 'application/json', 'X-Signature': sig, 'X-Timestamp': now_ts}
        )
        self.assertEqual(resp.status_code, 400)
        self.assertIn('Payment amount mismatch', resp.get_json()['error'])

    # ─── 11. Currency Mismatch Rejection ──────────────────────────────────────

    def test_11_currency_mismatch_rejection(self):
        """Confirmation payload with non-INR currency is rejected."""
        self._approve_internship('AM-INT-2026-001')
        with self.app.app_context():
            student = Student.query.filter_by(student_uid='AM-INT-2026-001').first()
            intern = student.active_internship
            student_id = student.id
            internship_id = intern.id
            handoff = PaymentHandoff(
                handoff_token='valid_token_curr_test',
                reference_id='AM-HO-CUR-001',
                student_id=student_id,
                internship_id=internship_id,
                amount=1.0,
                currency='INR',
                status='PENDING',
                expires_at=datetime.utcnow() + timedelta(minutes=10)
            )
            db.session.add(handoff)
            db.session.commit()

        now_ts = str(int(time.time()))
        payload = {
            'handoff_token': 'valid_token_curr_test',
            'student_id': student_id,
            'internship_id': internship_id,
            'cashfree_order_id': 'CF_ORD_CUR_MISMATCH',
            'cf_payment_id': 'CF_PAY_CUR_MISMATCH',
            'amount': 1.0,
            'currency': 'USD',  # Wrong currency
            'payment_status': 'SUCCESS'
        }
        raw_body = json.dumps(payload)
        sig = self._generate_signature(now_ts, raw_body)

        resp = self.client.post(
            '/api/external-payment/confirm',
            data=raw_body,
            headers={'Content-Type': 'application/json', 'X-Signature': sig, 'X-Timestamp': now_ts}
        )
        self.assertEqual(resp.status_code, 400)
        self.assertIn('Currency mismatch', resp.get_json()['error'])

    # ─── 12. Duplicate Payment Confirmation Idempotency ───────────────────────

    def test_12_duplicate_payment_confirmation_idempotency(self):
        """Second identical payment confirmation returns HTTP 200 without creating duplicate payments."""
        self._approve_internship('AM-INT-2026-001')
        with self.app.app_context():
            student = Student.query.filter_by(student_uid='AM-INT-2026-001').first()
            intern = student.active_internship
            student_id = student.id
            internship_id = intern.id
            handoff = PaymentHandoff(
                handoff_token='valid_token_idempotent',
                reference_id='AM-HO-IDEM-001',
                student_id=student_id,
                internship_id=internship_id,
                amount=1.0,
                currency='INR',
                status='PENDING',
                expires_at=datetime.utcnow() + timedelta(minutes=10)
            )
            db.session.add(handoff)
            db.session.commit()

        now_ts = str(int(time.time()))
        payload = {
            'handoff_token': 'valid_token_idempotent',
            'reference_id': 'AM-HO-IDEM-001',
            'student_id': student_id,
            'internship_id': internship_id,
            'cashfree_order_id': 'CF_ORD_IDEM_123',
            'cf_payment_id': 'CF_PAY_IDEM_123',
            'amount': 1.0,
            'currency': 'INR',
            'payment_status': 'SUCCESS'
        }
        raw_body = json.dumps(payload)
        sig = self._generate_signature(now_ts, raw_body)

        # 1st call: Successful fulfillment
        resp1 = self.client.post(
            '/api/external-payment/confirm',
            data=raw_body,
            headers={'Content-Type': 'application/json', 'X-Signature': sig, 'X-Timestamp': now_ts}
        )
        self.assertEqual(resp1.status_code, 200)
        data1 = resp1.get_json()
        self.assertTrue(data1['success'])
        self.assertTrue(data1['documents_unlocked'])

        # 2nd call: Duplicate identical confirmation (idempotent success)
        resp2 = self.client.post(
            '/api/external-payment/confirm',
            data=raw_body,
            headers={'Content-Type': 'application/json', 'X-Signature': sig, 'X-Timestamp': now_ts}
        )
        self.assertEqual(resp2.status_code, 200)
        data2 = resp2.get_json()
        self.assertTrue(data2['success'])
        self.assertTrue(data2['already_confirmed'])

        # Verify exactly one payment record exists in DB
        with self.app.app_context():
            payments = Payment.query.filter_by(cashfree_order_id='CF_ORD_IDEM_123').all()
            self.assertEqual(len(payments), 1)

    # ─── 13. Payment Already Completed Redirects to /documents ────────────────

    def test_13_payment_already_completed_redirects_to_documents(self):
        """Student who has already paid is redirected directly to /documents when claiming."""
        self._approve_internship('AM-INT-2026-001')
        with self.app.app_context():
            student = Student.query.filter_by(student_uid='AM-INT-2026-001').first()
            intern = student.active_internship
            payment = Payment(
                student_id=student.id,
                internship_id=intern.id,
                cashfree_order_id='PAID_PREVIOUSLY_001',
                amount=1.0,
                currency='INR',
                payment_status='paid',
                payment_method='upi',
                created_at=datetime.utcnow(),
                paid_at=datetime.utcnow()
            )
            db.session.add(payment)
            intern.is_paid = True
            intern.paid_at = datetime.utcnow()
            db.session.commit()

        self._login('AM-INT-2026-001')
        resp = self.client.get('/payment/claim-certificate', follow_redirects=False)
        self.assertEqual(resp.status_code, 302)
        self.assertTrue(resp.location.endswith('/documents'))

    # ─── 14. Certificate Download Blocked Before Payment ──────────────────────

    def test_14_certificate_download_blocked_before_payment(self):
        """Approved student who has not paid is rejected with 403 Forbidden when trying to download certificate."""
        self._approve_internship('AM-INT-2026-001')
        self._login('AM-INT-2026-001')

        cert_resp = self.client.get('/documents/download/certificate')
        self.assertEqual(cert_resp.status_code, 403)

    # ─── 15. Verified Payment Unlocks Documents (1M & 3M Matrix) ──────────────

    def test_15_verified_payment_unlocks_documents_1m_and_3m(self):
        """
        Matrix test verifying credential unlock rules:
        - 1-Month Intern (Aarav): Unlocks Certificate (200), Experience Letter returns 404 (ineligible).
        - 3-Month Intern (Sneha): Unlocks Certificate (200) AND Experience Letter (200).
        """
        # --- Part A: 1-Month Intern (AM-INT-2026-001) ---
        self._approve_internship('AM-INT-2026-001')
        with self.app.app_context():
            stu1 = Student.query.filter_by(student_uid='AM-INT-2026-001').first()
            int1 = stu1.active_internship
            stu1_id = stu1.id
            int1_id = int1.id
            handoff1 = PaymentHandoff(
                handoff_token='token_1m_success',
                reference_id='AM-HO-1M-001',
                student_id=stu1_id,
                internship_id=int1_id,
                amount=1.0,
                currency='INR',
                status='PENDING',
                expires_at=datetime.utcnow() + timedelta(minutes=10)
            )
            db.session.add(handoff1)
            db.session.commit()

        ts1 = str(int(time.time()))
        body1 = json.dumps({
            'handoff_token': 'token_1m_success',
            'student_id': stu1_id,
            'internship_id': int1_id,
            'cashfree_order_id': 'CF_ORD_1M_PAID',
            'cf_payment_id': 'CF_PAY_1M_PAID',
            'amount': 1.0,
            'currency': 'INR',
            'payment_status': 'SUCCESS'
        })
        sig1 = self._generate_signature(ts1, body1)

        conf1 = self.client.post(
            '/api/external-payment/confirm',
            data=body1,
            headers={'Content-Type': 'application/json', 'X-Signature': sig1, 'X-Timestamp': ts1}
        )
        self.assertEqual(conf1.status_code, 200)

        # Login as 1M intern and verify download permissions
        self._login('AM-INT-2026-001')
        c1_resp = self.client.get('/documents/download/certificate')
        self.assertEqual(c1_resp.status_code, 200)
        self.assertEqual(c1_resp.content_type, 'application/pdf')

        # Experience letter for 1M should return 404 Not Found
        e1_resp = self.client.get('/documents/download/experience_letter')
        self.assertEqual(e1_resp.status_code, 404)

        self._logout()

        # --- Part B: 3-Month Intern (AM-INT-2026-002) ---
        self._approve_internship('AM-INT-2026-002')
        with self.app.app_context():
            stu3 = Student.query.filter_by(student_uid='AM-INT-2026-002').first()
            int3 = stu3.active_internship
            stu3_id = stu3.id
            int3_id = int3.id
            handoff3 = PaymentHandoff(
                handoff_token='token_3m_success',
                reference_id='AM-HO-3M-001',
                student_id=stu3_id,
                internship_id=int3_id,
                amount=1.0,
                currency='INR',
                status='PENDING',
                expires_at=datetime.utcnow() + timedelta(minutes=10)
            )
            db.session.add(handoff3)
            db.session.commit()

        ts3 = str(int(time.time()))
        body3 = json.dumps({
            'handoff_token': 'token_3m_success',
            'student_id': stu3_id,
            'internship_id': int3_id,
            'cashfree_order_id': 'CF_ORD_3M_PAID',
            'cf_payment_id': 'CF_PAY_3M_PAID',
            'amount': 1.0,
            'currency': 'INR',
            'payment_status': 'SUCCESS'
        })
        sig3 = self._generate_signature(ts3, body3)

        conf3 = self.client.post(
            '/api/external-payment/confirm',
            data=body3,
            headers={'Content-Type': 'application/json', 'X-Signature': sig3, 'X-Timestamp': ts3}
        )
        self.assertEqual(conf3.status_code, 200)

        # Login as 3M intern and verify both documents unlock
        self._login('AM-INT-2026-002')
        c3_resp = self.client.get('/documents/download/certificate')
        self.assertEqual(c3_resp.status_code, 200)
        self.assertEqual(c3_resp.content_type, 'application/pdf')

        e3_resp = self.client.get('/documents/download/experience_letter')
        self.assertEqual(e3_resp.status_code, 200)
        self.assertEqual(e3_resp.content_type, 'application/pdf')
