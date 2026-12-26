import base64
import hashlib
import hmac
import json
import time
import unittest
from datetime import datetime

from app import create_app
from app.extensions import db
from app.models import (
    User, Student, Internship, InternshipPlan, ProjectAssignment,
    WeeklyMilestone, Payment, Notification
)
from app.seed import seed_initial_data
from app.services.cashfree_service import CashfreeService
from tests.test_config import TestConfig


class CashfreePaymentAndCompletionTestCase(unittest.TestCase):
    """
    Comprehensive test suite for Anti-Matrix Internship Portal:
    - 1-Month (Aarav Kumar, AM-INT-2026-001) and 3-Month (Sneha Patel, AM-INT-2026-002)
    - Completion requirements and admin approval gates
    - Payment eligibility checks (no payment before approval)
    - Cashfree order creation (₹1 fee)
    - Independent payment verification
    - Webhook processing with HMAC-SHA256 signature verification & idempotency
    - Document protection (403 Forbidden before verified payment)
    - Certificate and Experience Letter unlock rules
    - Admin supervision views & approval actions
    """

    def setUp(self):
        self.app = create_app(TestConfig)
        self.app.config.update({
            'COMPLETION_FEE_1_MONTH': 1.0,
            'COMPLETION_FEE_3_MONTH': 1.0,
            'CASHFREE_APP_ID': '',  # Runs in deterministic sandbox mode without external network calls
            'CASHFREE_SECRET_KEY': '',
            'CASHFREE_WEBHOOK_SECRET': 'TEST_CF_WEBHOOK_SECRET_789',
            'CASHFREE_ENV': 'sandbox',
            'CASHFREE_API_VERSION': '2023-08-01',
            'USE_EXTERNAL_PAYMENT_HANDOFF': False,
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

    # ─── 1. New Student / In-Progress Student Tests ─────────────────────────────

    def test_in_progress_student_has_no_payment_visible_and_checkout_blocked(self):
        """Student with incomplete milestones has no payment UI and cannot access checkout."""
        self._login('AM-INT-2026-001')
        resp = self.client.get('/dashboard')
        self.assertEqual(resp.status_code, 200)

        # Confirm no payment button or fee prompt on dashboard
        self.assertNotIn(b'Pay Verification Fee', resp.data)
        self.assertNotIn(b'Pay Now', resp.data)

        # Attempting direct checkout returns redirect with alert
        checkout_resp = self.client.get('/payment/checkout', follow_redirects=True)
        self.assertIn(b'Payment is not available', checkout_resp.data)

        # Direct document download returns 403 Forbidden
        cert_resp = self.client.get('/documents/download/certificate')
        self.assertEqual(cert_resp.status_code, 403)

    def test_completed_tasks_but_approval_pending_blocks_payment(self):
        """Even if 100% of milestones are finished, payment remains blocked until admin explicitly approves."""
        with self.app.app_context():
            student = Student.query.filter_by(student_uid='AM-INT-2026-001').first()
            intern = student.active_internship
            # Mark all milestones completed
            for m in intern.assignments.first().weekly_milestones:
                m.status = 'COMPLETED'
            intern.update_progress()
            self.assertEqual(intern.progress_percent, 100)
            self.assertEqual(intern.admin_approval_status, 'PENDING')
            self.assertFalse(intern.is_eligible_for_payment)

        self._login('AM-INT-2026-001')
        resp = self.client.get('/dashboard')
        self.assertEqual(resp.status_code, 200)
        self.assertNotIn(b'Pay Now', resp.data)

        # Direct checkout attempt redirects
        checkout_resp = self.client.get('/payment/checkout', follow_redirects=True)
        self.assertIn(b'Payment is not available', checkout_resp.data)

    # ─── 2. Admin Explicit Approval Workflow ───────────────────────────────────

    def test_admin_approval_unlocks_payment(self):
        """Admin explicitly approves completion; payment becomes available for ₹1."""
        # Setup: Complete all milestones for Student 1
        with self.app.app_context():
            student = Student.query.filter_by(student_uid='AM-INT-2026-001').first()
            intern = student.active_internship
            for m in intern.assignments.first().weekly_milestones:
                m.status = 'COMPLETED'
            intern.update_progress()
            intern_id = intern.id

        # 1. Log in as Admin and approve
        self._login_admin()
        approve_resp = self.client.post(f'/admin/internship/{intern_id}/approve-completion', data={
            'notes': 'Exemplary project submission and code review.'
        }, follow_redirects=True)
        self.assertEqual(approve_resp.status_code, 200)
        self.assertIn(b'Internship completion successfully APPROVED', approve_resp.data)

        with self.app.app_context():
            intern = db.session.get(Internship, intern_id)
            self.assertEqual(intern.admin_approval_status, 'APPROVED')
            self.assertTrue(intern.is_completion_approved)
            self.assertTrue(intern.is_eligible_for_payment)
            self.assertEqual(intern.completion_fee, 1.0)

        # 2. Log in as Student and check dashboard
        self._logout()
        self._login('AM-INT-2026-001')
        dash_resp = self.client.get('/dashboard')
        self.assertEqual(dash_resp.status_code, 200)
        self.assertIn(b'Internship Successfully Completed', dash_resp.data)
        self.assertIn(b'Pay Now', dash_resp.data)

        # 3. Checkout page is now accessible
        checkout_resp = self.client.get('/payment/checkout')
        self.assertEqual(checkout_resp.status_code, 200)
        self.assertIn(b'Cashfree Payment Gateway', checkout_resp.data)
        self.assertIn(b'Pay \xe2\x82\xb91', checkout_resp.data)

    # ─── 3. Cashfree Backend Order Creation ────────────────────────────────────

    def test_backend_order_creation_with_server_fee(self):
        """Backend order creation creates ₹1 Cashfree order associated with the intern."""
        with self.app.app_context():
            student = Student.query.filter_by(student_uid='AM-INT-2026-001').first()
            intern = student.active_internship
            for m in intern.assignments.first().weekly_milestones:
                m.status = 'COMPLETED'
            intern.update_progress()
            intern.admin_approval_status = 'APPROVED'
            db.session.commit()
            intern_id = intern.id

        self._login('AM-INT-2026-001')

        # Request order creation
        order_resp = self.client.post('/payment/create-order')
        self.assertEqual(order_resp.status_code, 200)
        data = json.loads(order_resp.data)
        self.assertTrue(data.get('success'))
        self.assertIn('order_id', data)
        self.assertIn('payment_session_id', data)
        self.assertEqual(data.get('amount'), 1.0)
        self.assertEqual(data.get('currency'), 'INR')

        # Verify Payment record saved in DB with correct FK
        with self.app.app_context():
            p = Payment.query.filter_by(order_id=data['order_id']).first()
            self.assertIsNotNone(p)
            self.assertEqual(p.amount, 1.0)
            self.assertEqual(p.status, 'PENDING')
            self.assertEqual(p.internship_id, intern_id)

    # ─── 4. Document Protection & Unlock Rules (1-Month vs 3-Month) ────────────

    def test_1_month_successful_payment_unlocks_certificate_only(self):
        """1-Month plan: verified payment unlocks Certificate but rejects Experience Letter."""
        with self.app.app_context():
            student = Student.query.filter_by(student_uid='AM-INT-2026-001').first()
            intern = student.active_internship
            for m in intern.assignments.first().weekly_milestones:
                m.status = 'COMPLETED'
            intern.update_progress()
            intern.admin_approval_status = 'APPROVED'
            intern.status = 'COMPLETED'
            db.session.commit()

            # Record verified payment
            p = Payment(
                student_id=intern.student_id,
                internship_id=intern.id,
                order_id='TEST_ORDER_1M_PAID',
                cashfree_order_id='TEST_ORDER_1M_PAID',
                transaction_id='CF_TXN_12345',
                cf_payment_id='CF_TXN_12345',
                amount=1.0,
                status='PAID',
                payment_status='paid',
                paid_at=datetime.utcnow()
            )
            db.session.add(p)
            db.session.commit()

        self._login('AM-INT-2026-001')

        # 1. Certificate download succeeds (returns PDF attachment)
        cert_resp = self.client.get('/documents/download/certificate')
        self.assertEqual(cert_resp.status_code, 200)
        self.assertEqual(cert_resp.mimetype, 'application/pdf')
        self.assertIn('attachment', cert_resp.headers.get('Content-Disposition', ''))

        # 2. Experience letter download rejected (404) for 1-month intern
        exp_resp = self.client.get('/documents/download/experience_letter', follow_redirects=True)
        self.assertEqual(exp_resp.status_code, 404)

    def test_3_month_successful_payment_unlocks_both_certificate_and_experience_letter(self):
        """3-Month plan: verified payment unlocks both Certificate and Experience Letter."""
        with self.app.app_context():
            student = Student.query.filter_by(student_uid='AM-INT-2026-002').first()
            intern = student.active_internship
            for m in intern.assignments.first().weekly_milestones:
                m.status = 'COMPLETED'
            intern.update_progress()
            intern.admin_approval_status = 'APPROVED'
            intern.status = 'COMPLETED'
            db.session.commit()

            # Record verified payment
            p = Payment(
                student_id=intern.student_id,
                internship_id=intern.id,
                order_id='TEST_ORDER_3M_PAID',
                cashfree_order_id='TEST_ORDER_3M_PAID',
                transaction_id='CF_TXN_67890',
                cf_payment_id='CF_TXN_67890',
                amount=1.0,
                status='PAID',
                payment_status='paid',
                paid_at=datetime.utcnow()
            )
            db.session.add(p)
            db.session.commit()

        self._login('AM-INT-2026-002')

        # 1. Certificate download succeeds
        cert_resp = self.client.get('/documents/download/certificate')
        self.assertEqual(cert_resp.status_code, 200)
        self.assertEqual(cert_resp.mimetype, 'application/pdf')

        # 2. Experience letter download succeeds
        exp_resp = self.client.get('/documents/download/experience_letter')
        self.assertEqual(exp_resp.status_code, 200)
        self.assertEqual(exp_resp.mimetype, 'application/pdf')
        self.assertIn('attachment', exp_resp.headers.get('Content-Disposition', ''))

    # ─── 5. Failed / Cancelled Outcomes ────────────────────────────────────────

    def test_failed_payment_keeps_certificates_locked(self):
        """Failed payment keeps certificates locked and provides retry on dashboard."""
        with self.app.app_context():
            student = Student.query.filter_by(student_uid='AM-INT-2026-001').first()
            intern = student.active_internship
            for m in intern.assignments.first().weekly_milestones:
                m.status = 'COMPLETED'
            intern.update_progress()
            intern.admin_approval_status = 'APPROVED'

            p = Payment(
                student_id=intern.student_id,
                internship_id=intern.id,
                order_id='TEST_ORDER_FAILED',
                cashfree_order_id='TEST_ORDER_FAILED',
                amount=1.0,
                status='FAILED',
                payment_status='failed'
            )
            db.session.add(p)
            db.session.commit()

        self._login('AM-INT-2026-001')

        # Dashboard shows failure & retry
        dash_resp = self.client.get('/dashboard')
        self.assertEqual(dash_resp.status_code, 200)
        self.assertIn(b'Payment Unsuccessful', dash_resp.data)
        self.assertIn(b'Retry Payment', dash_resp.data)

        # Download route remains locked
        cert_resp = self.client.get('/documents/download/certificate')
        self.assertEqual(cert_resp.status_code, 403)

    # ─── 6. Webhook HMAC-SHA256 Signature Verification & Idempotency ────────────

    def test_webhook_hmac_signature_verification_and_idempotency(self):
        """Cashfree webhook verifies HMAC-SHA256 signature and processes idempotently."""
        secret = self.app.config['CASHFREE_WEBHOOK_SECRET']

        with self.app.app_context():
            student = Student.query.filter_by(student_uid='AM-INT-2026-001').first()
            intern = student.active_internship
            intern.admin_approval_status = 'APPROVED'
            p = Payment(
                student_id=intern.student_id,
                internship_id=intern.id,
                order_id='ORDER_WEBHOOK_TEST_01',
                cashfree_order_id='ORDER_WEBHOOK_TEST_01',
                amount=1.0,
                status='PENDING',
                payment_status='pending'
            )
            db.session.add(p)
            db.session.commit()

        webhook_payload = json.dumps({
            'type': 'PAYMENT_SUCCESS_WEBHOOK',
            'data': {
                'order': {
                    'order_id': 'ORDER_WEBHOOK_TEST_01',
                    'order_amount': 1.0,
                    'order_currency': 'INR'
                },
                'payment': {
                    'cf_payment_id': 99887766,
                    'payment_status': 'SUCCESS',
                    'payment_amount': 1.0,
                    'payment_currency': 'INR',
                    'payment_time': '2026-02-28T12:00:00+05:30'
                }
            }
        })

        timestamp = str(int(time.time()))
        signed_payload = timestamp.encode('utf-8') + webhook_payload.encode('utf-8')
        valid_signature = base64.b64encode(
            hmac.new(secret.encode('utf-8'), signed_payload, hashlib.sha256).digest()
        ).decode('utf-8')

        # A. Invalid signature -> rejected with 400 or 401
        bad_resp = self.client.post(
            '/api/payment/cashfree-webhook',
            data=webhook_payload,
            content_type='application/json',
            headers={
                'x-webhook-signature': 'INVALID_SIGNATURE',
                'x-webhook-timestamp': timestamp
            }
        )
        self.assertIn(bad_resp.status_code, [400, 401])

        # B. Valid signature -> accepted and marked PAID
        ok_resp = self.client.post(
            '/api/payment/cashfree-webhook',
            data=webhook_payload,
            content_type='application/json',
            headers={
                'x-webhook-signature': valid_signature,
                'x-webhook-timestamp': timestamp
            }
        )
        self.assertEqual(ok_resp.status_code, 200)
        data = json.loads(ok_resp.data)
        self.assertTrue(data.get('success'))

        with self.app.app_context():
            p_refreshed = Payment.query.filter_by(order_id='ORDER_WEBHOOK_TEST_01').first()
            self.assertIn(p_refreshed.status, ['PAID', 'SUCCESSFUL', 'SUCCESS'])
            self.assertEqual(p_refreshed.cf_payment_id, '99887766')

        # C. Duplicate webhook delivery -> idempotent (returns 200, no duplicates)
        dup_resp = self.client.post(
            '/api/payment/cashfree-webhook',
            data=webhook_payload,
            content_type='application/json',
            headers={
                'x-webhook-signature': valid_signature,
                'x-webhook-timestamp': timestamp
            }
        )
        self.assertEqual(dup_resp.status_code, 200)
        with self.app.app_context():
            count = Payment.query.filter_by(order_id='ORDER_WEBHOOK_TEST_01').count()
            self.assertEqual(count, 1)

    # ─── 7. Admin Supervisory Views & Actions ──────────────────────────────────

    def test_admin_supervision_and_document_download(self):
        """Admin can supervise completion & payment, and download generated credentials."""
        with self.app.app_context():
            student = Student.query.filter_by(student_uid='AM-INT-2026-001').first()
            intern = student.active_internship
            for m in intern.assignments.first().weekly_milestones:
                m.status = 'COMPLETED'
            intern.update_progress()
            intern.admin_approval_status = 'APPROVED'
            intern.status = 'COMPLETED'
            p = Payment(
                student_id=intern.student_id,
                internship_id=intern.id,
                order_id='ADMIN_INSPECT_ORDER_01',
                cashfree_order_id='ADMIN_INSPECT_ORDER_01',
                transaction_id='CF_TXN_ADMIN_01',
                cf_payment_id='CF_TXN_ADMIN_01',
                amount=1.0,
                status='PAID',
                payment_status='paid',
                paid_at=datetime.utcnow()
            )
            db.session.add(p)
            db.session.commit()
            student_id = student.id

        # 1. Non-admin accessing admin employee view is rejected (403)
        self._login('AM-INT-2026-001')
        forbidden_resp = self.client.get(f'/admin/employees/{student_id}')
        self.assertEqual(forbidden_resp.status_code, 403)

        # 2. Admin logs in
        self._logout()
        self._login_admin()

        # Employee detail view
        detail_resp = self.client.get(f'/admin/employees/{student_id}')
        self.assertEqual(detail_resp.status_code, 200)
        self.assertIn(b'APPROVED', detail_resp.data)
        self.assertIn(b'PAID', detail_resp.data)
        self.assertIn(b'ADMIN_INSPECT_ORDER_01', detail_resp.data)

        # Admin document download route
        admin_doc_resp = self.client.get(f'/admin/employees/{student_id}/documents/CERTIFICATE')
        self.assertEqual(admin_doc_resp.status_code, 200)
        self.assertEqual(admin_doc_resp.mimetype, 'application/pdf')

        # Employee directory table contains all required audit fields
        emp_list_resp = self.client.get('/admin/employees')
        self.assertEqual(emp_list_resp.status_code, 200)
        self.assertIn(b'AM-INT-2026-001', emp_list_resp.data)
        self.assertIn(b'APPROVED', emp_list_resp.data)
        self.assertIn(b'PAID', emp_list_resp.data)


if __name__ == '__main__':
    unittest.main()
