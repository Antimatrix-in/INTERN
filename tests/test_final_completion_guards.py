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
    Internship, InternshipPlan, Payment, PaymentHandoff, ProjectAssignment,
    Student, User, WeeklyMilestone, WeeklySubmission
)
from app.seed import seed_initial_data
from tests.test_config import TestConfig


class FinalCompletionGuardsAndReconciliationTestCase(unittest.TestCase):
    """
    Verifies final-phase production safeguards in INTERN:
    - Temp ₹1 fee allowlist restriction blocks non-allowlisted real students
    - Allowlisted designated test account proceeds cleanly to handoff
    - Unapproved final-week submission blocks admin approval and payment
    - /payment/checkout on intern domain redirects cleanly without Cashfree Web SDK
    - Already-created order can reconcile even if 10-minute checkout handoff expired
    """

    def setUp(self):
        self.app = create_app(TestConfig)
        self.app.config.update({
            'COMPLETION_FEE_1_MONTH': 1.0,
            'COMPLETION_FEE_3_MONTH': 1.0,
            'EXTERNAL_PAYMENT_SECRET': 'TEST_EXT_SECRET_RECONCILE_2026',
            'USE_EXTERNAL_PAYMENT_HANDOFF': True,
            'RESTRICT_TEMP_FEE_TO_TEST_ACCOUNT': True,
            'TEST_PAYMENT_ALLOWED_EMAILS': ['aarav.kumar@example.com'],
            'TEST_PAYMENT_ALLOWED_USER_IDS': [],
            'WTF_CSRF_ENABLED': False,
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

    def _login(self, uid, password='Student@2026Password!'):
        return self.client.post('/login', data={'employee_id': uid, 'password': password}, follow_redirects=False)

    def _login_admin(self):
        return self.client.post('/admin/login', data={
            'email_or_id': 'admin@antimatrix.com',
            'password': 'Admin@2026Password!'
        }, follow_redirects=False)

    def _sign(self, ts: str, raw_body: str) -> str:
        secret = self.app.config['EXTERNAL_PAYMENT_SECRET']
        digest = hmac.new(secret.encode('utf-8'), f"{ts}.{raw_body}".encode('utf-8'), hashlib.sha256).digest()
        return base64.b64encode(digest).decode('utf-8')

    def _complete_all_milestones(self, student_uid, with_final_sub_status=None):
        with self.app.app_context():
            student = Student.query.filter_by(student_uid=student_uid).first()
            intern = student.active_internship
            assign = intern.active_assignment
            milestones = assign.weekly_milestones.order_by(WeeklyMilestone.week_number.asc()).all()
            for m in milestones:
                m.status = 'APPROVED'
                m.completion_percentage = 100
            if with_final_sub_status and milestones:
                sub = WeeklySubmission(
                    milestone_id=milestones[-1].id,
                    student_id=student.id,
                    github_url='https://github.com/example/final',
                    status=with_final_sub_status
                )
                db.session.add(sub)
            intern.progress_percent = 100
            intern.is_completed = True
            db.session.commit()
            return intern.id

    def test_non_allowlisted_real_student_blocked_from_temp_fee(self):
        # AM-INT-2026-002 (sneha.patel@example.com) is NOT in TEST_PAYMENT_ALLOWED_EMAILS
        intern_id = self._complete_all_milestones('AM-INT-2026-002', with_final_sub_status='APPROVED')
        with self.app.app_context():
            intern = db.session.get(Internship, intern_id)
            intern.admin_approval_status = 'APPROVED'
            intern.status = 'COMPLETED'
            db.session.commit()
            self.assertFalse(intern.is_eligible_for_payment)

        self._login('AM-INT-2026-002')
        resp = self.client.get('/payment/claim-certificate', headers={'X-Requested-With': 'XMLHttpRequest'})
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(self.client.get('/documents/download/certificate').status_code, 403)

    def test_allowlisted_test_account_eligible_and_intern_checkout_redirects_externally(self):
        self._complete_all_milestones('AM-INT-2026-001', with_final_sub_status='APPROVED')
        with self.app.app_context():
            student = Student.query.filter_by(student_uid='AM-INT-2026-001').first()
            intern = student.active_internship
            intern.admin_approval_status = 'APPROVED'
            intern.status = 'COMPLETED'
            db.session.commit()
            self.assertTrue(intern.is_eligible_for_payment)

        self._login('AM-INT-2026-001')
        # /payment/checkout must redirect to claim_certificate rather than rendering Cashfree SDK
        checkout_resp = self.client.get('/payment/checkout', follow_redirects=False)
        self.assertEqual(checkout_resp.status_code, 302)
        self.assertIn('/payment/claim-certificate', checkout_resp.location)

        # /payment/create-order on intern portal is disabled under external handoff mode
        create_resp = self.client.post('/payment/create-order')
        self.assertEqual(create_resp.status_code, 403)

        # claim_certificate redirects to antimatrix.co.in/payment/internship
        claim_resp = self.client.get('/payment/claim-certificate', follow_redirects=False)
        self.assertEqual(claim_resp.status_code, 302)
        self.assertTrue(claim_resp.location.startswith('https://antimatrix.co.in/payment/internship?token='))

    def test_final_week_unreviewed_submission_blocks_admin_approval(self):
        intern_id = self._complete_all_milestones('AM-INT-2026-001', with_final_sub_status='SUBMITTED')
        self._login_admin()
        self.client.post(f'/admin/internship/{intern_id}/approve-completion', follow_redirects=True)
        with self.app.app_context():
            intern = db.session.get(Internship, intern_id)
            self.assertNotEqual(intern.admin_approval_status, 'APPROVED')
            self.assertFalse(intern.is_eligible_for_payment)

    def test_expired_handoff_reconciles_when_order_already_created(self):
        intern_id = self._complete_all_milestones('AM-INT-2026-001', with_final_sub_status='APPROVED')
        with self.app.app_context():
            student = Student.query.filter_by(student_uid='AM-INT-2026-001').first()
            student_id = student.id
            intern = db.session.get(Internship, intern_id)
            intern.admin_approval_status = 'APPROVED'
            intern.status = 'COMPLETED'
            db.session.commit()

        self._login('AM-INT-2026-001')
        claim = self.client.get('/payment/claim-certificate', headers={'X-Requested-With': 'XMLHttpRequest'}).get_json()
        token = claim['handoff_token']
        ref = claim['reference_id']

        # Corporate domain registers Cashfree order while handoff is valid
        ts1 = str(int(time.time()))
        reg_body = json.dumps({
            'handoff_token': token,
            'reference_id': ref,
            'cashfree_order_id': 'AM_INT_RECONCILE_001',
            'payment_session_id': 'sess_reconcile_001'
        })
        reg_resp = self.client.post(
            '/api/external-payment/order-created',
            data=reg_body,
            headers={'Content-Type': 'application/json', 'X-Signature': self._sign(ts1, reg_body), 'X-Timestamp': ts1}
        )
        self.assertEqual(reg_resp.status_code, 200)

        # Simulate handoff expiring before late Cashfree confirmation arrives
        with self.app.app_context():
            h = PaymentHandoff.query.filter_by(reference_id=ref).first()
            h.expires_at = datetime.utcnow() - timedelta(minutes=2)
            db.session.commit()

        ts2 = str(int(time.time()))
        conf_body = json.dumps({
            'handoff_token': token,
            'reference_id': ref,
            'student_id': student_id,
            'internship_id': intern_id,
            'cashfree_order_id': 'AM_INT_RECONCILE_001',
            'cf_payment_id': 'cf_late_999',
            'amount': 1.0,
            'currency': 'INR',
            'payment_status': 'SUCCESS',
            'reconcile_existing_order': True
        })
        conf_resp = self.client.post(
            '/api/external-payment/confirm',
            data=conf_body,
            headers={'Content-Type': 'application/json', 'X-Signature': self._sign(ts2, conf_body), 'X-Timestamp': ts2}
        )
        self.assertEqual(conf_resp.status_code, 200)
        self.assertTrue(conf_resp.get_json()['documents_unlocked'])

        # Certificate download now unlocked for 1-month test track; experience letter 404 (3-month only)
        self.assertEqual(self.client.get('/documents/download/certificate').status_code, 200)
        self.assertEqual(self.client.get('/documents/download/experience_letter').status_code, 404)

    def test_sandbox_payment_rejected_and_ignored_when_production_required(self):
        intern_id = self._complete_all_milestones('AM-INT-2026-001', with_final_sub_status='APPROVED')
        self.app.config['INTERNSHIP_REQUIRE_PRODUCTION_PAYMENT'] = True
        with self.app.app_context():
            student = Student.query.filter_by(student_uid='AM-INT-2026-001').first()
            student_id = student.id
            intern = db.session.get(Internship, intern_id)
            intern.admin_approval_status = 'APPROVED'
            intern.status = 'COMPLETED'
            # Pre-existing sandbox payment row must NOT unlock production certificate check
            db.session.add(Payment(
                student_id=student_id,
                internship_id=intern_id,
                cashfree_order_id='CF_SBX_OLD_001',
                amount=1.0,
                currency='INR',
                payment_status='paid',
                status='SUCCESSFUL',
                gateway='cashfree_external',
                gateway_env='sandbox',
            ))
            db.session.commit()
            self.assertFalse(intern.is_payment_verified)

        self._login('AM-INT-2026-001')
        claim = self.client.get('/payment/claim-certificate', headers={'X-Requested-With': 'XMLHttpRequest'}).get_json()
        ts = str(int(time.time()))
        sbx_body = json.dumps({
            'handoff_token': claim['handoff_token'],
            'reference_id': claim['reference_id'],
            'student_id': student_id,
            'internship_id': intern_id,
            'cashfree_order_id': 'CF_SBX_REJECT_001',
            'cf_payment_id': 'cf_sbx_1',
            'amount': 1.0,
            'currency': 'INR',
            'payment_status': 'SUCCESS',
            'gateway_env': 'sandbox',
        })
        rej = self.client.post(
            '/api/external-payment/confirm',
            data=sbx_body,
            headers={'Content-Type': 'application/json', 'X-Signature': self._sign(ts, sbx_body), 'X-Timestamp': ts}
        )
        self.assertEqual(rej.status_code, 400)
        self.assertEqual(self.client.get('/documents/download/certificate').status_code, 403)

        prod_body = json.dumps({
            'handoff_token': claim['handoff_token'],
            'reference_id': claim['reference_id'],
            'student_id': student_id,
            'internship_id': intern_id,
            'cashfree_order_id': 'CF_PROD_OK_001',
            'cf_payment_id': 'cf_prod_1',
            'amount': 1.0,
            'currency': 'INR',
            'payment_status': 'SUCCESS',
            'gateway_env': 'production',
        })
        ok = self.client.post(
            '/api/external-payment/confirm',
            data=prod_body,
            headers={'Content-Type': 'application/json', 'X-Signature': self._sign(ts, prod_body), 'X-Timestamp': ts}
        )
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(self.client.get('/documents/download/certificate').status_code, 200)

    def test_production_gst_pricing_1m_and_3m_and_historical_1rs_preserved(self):
        from app.services.pricing_service import calculate_completion_fee_breakdown
        self.app.config.update({
            'COMPLETION_FEE_1_MONTH': 199.00,
            'COMPLETION_FEE_3_MONTH': 499.00,
            'COMPLETION_GST_PERCENT': 18.00,
            'RESTRICT_TEMP_FEE_TO_TEST_ACCOUNT': False,
            'INTERNSHIP_REQUIRE_PRODUCTION_PAYMENT': True,
        })

        # Exact paise & GST arithmetic
        b1 = calculate_completion_fee_breakdown(1)
        b3 = calculate_completion_fee_breakdown(3)
        self.assertEqual(b1['base_amount'], 199.00)
        self.assertEqual(b1['gst_amount'], 35.82)
        self.assertEqual(b1['total_amount'], 234.82)
        self.assertEqual(b1['amount_paise'], 23482)
        self.assertEqual(b3['base_amount'], 499.00)
        self.assertEqual(b3['gst_amount'], 89.82)
        self.assertEqual(b3['total_amount'], 588.82)
        self.assertEqual(b3['amount_paise'], 58882)

        # Genuine 1-Month student AM-INT-2026-001 (Aarav)
        intern_1m_id = self._complete_all_milestones('AM-INT-2026-001', with_final_sub_status='APPROVED')
        # Genuine 3-Month student AM-INT-2026-002 (Sneha)
        intern_3m_id = self._complete_all_milestones('AM-INT-2026-002', with_final_sub_status='APPROVED')
        with self.app.app_context():
            for iid in (intern_1m_id, intern_3m_id):
                i = db.session.get(Internship, iid)
                i.admin_approval_status = 'APPROVED'
                i.status = 'COMPLETED'
            db.session.commit()

        # Verify 1-Month dashboard, documents, handoff, tampered-amount rejection, payment & repeated download
        self._login('AM-INT-2026-001')
        dash1 = self.client.get('/dashboard')
        self.assertEqual(dash1.status_code, 200)
        self.assertIn(b'199.00', dash1.data)
        self.assertIn(b'35.82', dash1.data)
        self.assertIn(b'234.82', dash1.data)

        docs1 = self.client.get('/documents')
        self.assertIn(b'234.82', docs1.data)
        self.assertEqual(self.client.get('/documents/download/certificate').status_code, 403)

        claim1 = self.client.get('/payment/claim-certificate', headers={'X-Requested-With': 'XMLHttpRequest'}).get_json()
        self.assertTrue(claim1['success'])
        self.assertEqual(claim1['base_amount'], 199.00)
        self.assertEqual(claim1['gst_amount'], 35.82)
        self.assertEqual(claim1['amount'], 234.82)

        with self.app.app_context():
            s1_id = Student.query.filter_by(student_uid='AM-INT-2026-001').first().id

        ts = str(int(time.time()))
        # Temporary Rs 1 or untaxed Rs 199 rejected cleanly
        for bad_amt in (1.0, 199.0):
            bad_body = json.dumps({
                'handoff_token': claim1['handoff_token'],
                'reference_id': claim1['reference_id'],
                'student_id': s1_id,
                'internship_id': intern_1m_id,
                'cashfree_order_id': 'AM_INT_BAD_AMT',
                'cf_payment_id': 'cf_bad_1',
                'amount': bad_amt,
                'currency': 'INR',
                'payment_status': 'SUCCESS',
                'gateway_env': 'production',
            })
            bad_res = self.client.post(
                '/api/external-payment/confirm',
                data=bad_body,
                headers={'Content-Type': 'application/json', 'X-Signature': self._sign(ts, bad_body), 'X-Timestamp': ts}
            )
            self.assertEqual(bad_res.status_code, 400)

        # Valid Rs 234.82 payment unlocks certificate twice (repeated download without recharge)
        good1_body = json.dumps({
            'handoff_token': claim1['handoff_token'],
            'reference_id': claim1['reference_id'],
            'student_id': s1_id,
            'internship_id': intern_1m_id,
            'duration_months': 1,
            'base_amount': 199.00,
            'gst_rate': 18.00,
            'gst_amount': 35.82,
            'cashfree_order_id': 'AM_INT_PROD_1M_23482',
            'cf_payment_id': 'cf_prod_1m_1',
            'amount': 234.82,
            'currency': 'INR',
            'payment_status': 'SUCCESS',
            'gateway_env': 'production',
        })
        res1 = self.client.post(
            '/api/external-payment/confirm',
            data=good1_body,
            headers={'Content-Type': 'application/json', 'X-Signature': self._sign(ts, good1_body), 'X-Timestamp': ts}
        )
        self.assertEqual(res1.status_code, 200)
        self.assertEqual(self.client.get('/documents/download/certificate').status_code, 200)
        self.assertEqual(self.client.get('/documents/download/certificate').status_code, 200)
        self.assertEqual(self.client.get('/documents/download/experience_letter').status_code, 404)

        with self.app.app_context():
            p1 = Payment.query.filter_by(cashfree_order_id='AM_INT_PROD_1M_23482').first()
            self.assertIsNotNone(p1)
            self.assertEqual(p1.base_amount, 199.00)
            self.assertEqual(p1.gst_rate, 18.00)
            self.assertEqual(p1.gst_amount, 35.82)
            self.assertEqual(p1.amount, 234.82)
            self.assertEqual(p1.gateway_env, 'production')

        # Verify 3-Month genuine student Sneha pays Rs 588.82 ONCE for both documents
        self.client.get('/logout')
        self._login('AM-INT-2026-002')
        dash3 = self.client.get('/dashboard')
        self.assertIn(b'499.00', dash3.data)
        self.assertIn(b'89.82', dash3.data)
        self.assertIn(b'588.82', dash3.data)

        claim3 = self.client.get('/payment/claim-certificate', headers={'X-Requested-With': 'XMLHttpRequest'}).get_json()
        self.assertEqual(claim3['base_amount'], 499.00)
        self.assertEqual(claim3['gst_amount'], 89.82)
        self.assertEqual(claim3['amount'], 588.82)

        with self.app.app_context():
            s3_id = Student.query.filter_by(student_uid='AM-INT-2026-002').first().id
        good3_body = json.dumps({
            'handoff_token': claim3['handoff_token'],
            'reference_id': claim3['reference_id'],
            'student_id': s3_id,
            'internship_id': intern_3m_id,
            'duration_months': 3,
            'base_amount': 499.00,
            'gst_rate': 18.00,
            'gst_amount': 89.82,
            'cashfree_order_id': 'AM_INT_PROD_3M_58882',
            'cf_payment_id': 'cf_prod_3m_1',
            'amount': 588.82,
            'currency': 'INR',
            'payment_status': 'SUCCESS',
            'gateway_env': 'production',
        })
        res3 = self.client.post(
            '/api/external-payment/confirm',
            data=good3_body,
            headers={'Content-Type': 'application/json', 'X-Signature': self._sign(ts, good3_body), 'X-Timestamp': ts}
        )
        self.assertEqual(res3.status_code, 200)
        self.assertEqual(self.client.get('/documents/download/certificate').status_code, 200)
        self.assertEqual(self.client.get('/documents/download/experience_letter').status_code, 200)
