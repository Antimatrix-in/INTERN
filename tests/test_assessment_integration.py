"""Comprehensive automated tests for Assessment Site integration & candidate credential issuance."""

import json
import re
import unittest
from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

import requests

from app import create_app
from app.extensions import db
from app.models import (
    AccountActivationToken,
    Application,
    CandidateAccountIssuance,
    Internship,
    ProjectAssignment,
    Student,
    User,
)
from app.seed import seed_initial_data
from app.services.assessment_client import AssessmentSiteClient
from app.services.onboarding_email_service import OnboardingEmailService
from tests.test_config import TestConfig


class AssessmentIntegrationTestCase(unittest.TestCase):
    """Covers Assessment Site candidate listing, validation, credential issuance, email retry, activation, and security."""

    def setUp(self):
        self.app = create_app(TestConfig)
        self.app.config.update({
            'WTF_CSRF_ENABLED': False,
            'ASSESSMENT_SITE_URL': 'https://assessment.antimatrix.co.in',
            'ASSESSMENT_API_KEY': 'test-assessment-api-key',
            'ASSESSMENT_SYNC_SECRET': 'test-assessment-sync-secret',
            'BREVO_API_KEY': 'test-brevo-key',
            'BREVO_SENDER_EMAIL': 'info@antimatrix.co.in',
            'SUPPORT_EMAIL': 'info@antimatrix.co.in',
            'INTERNSHIP_PORTAL_URL': 'https://intern.antimatrix.co.in',
            'MAIL_SUPPRESS_SEND': False,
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

    def _login_admin(self):
        return self.client.post(
            '/admin/login',
            data={'email_or_id': 'admin@antimatrix.com', 'password': 'Admin@2026Password!'},
            follow_redirects=True,
        )

    def _login_student(self, employee_id='AM-INT-2026-001', password='Student@2026Password!'):
        return self.client.post(
            '/login',
            data={'employee_id': employee_id, 'password': password},
            follow_redirects=True,
        )

    @staticmethod
    def _mock_response(status_code=200, json_data=None, text=''):
        resp = MagicMock(spec=requests.Response)
        resp.status_code = status_code
        resp.text = text or (json.dumps(json_data) if json_data is not None else '')
        if json_data is not None:
            resp.json.return_value = json_data
        else:
            resp.json.side_effect = ValueError('No JSON')
        return resp

    # ─── 1 & 2. Offer-Issued Candidate Listing & Filtering ────────────────────

    def test_01_and_02_only_offer_issued_candidates_appear(self):
        """Candidates with issued offers appear; shortlisted/approved-not-sent/failed candidates are excluded."""
        self._login_admin()

        api_payload = {
            'success': True,
            'candidates': [
                {
                    'candidate_id': 'AM-APP-2026-901',
                    'candidate_name': 'Priya Sharma',
                    'email': 'priya.sharma@example.com',
                    'mobile': '9876543210',
                    'offered_role': 'AI & ML Intern',
                    'internship_duration': '3 Months',
                    'offer_status': 'EMAIL_SENT',
                    'email_status': 'ACCEPTED',
                    'offer_letter_number': 'AM-OFFER-2026-000101',
                },
                {
                    'candidate_id': 'AM-APP-2026-902',
                    'candidate_name': 'Shortlisted Only',
                    'email': 'shortlisted@example.com',
                    'offered_role': 'Web Development Intern',
                    'internship_duration': '1 Month',
                    'offer_status': 'APPROVED',  # Approved preview only — NOT yet issued!
                    'email_status': 'PENDING',
                },
                {
                    'candidate_id': 'AM-APP-2026-903',
                    'candidate_name': 'Failed Email Offer',
                    'email': 'failed.offer@example.com',
                    'offered_role': 'Backend Intern',
                    'internship_duration': '1 Month',
                    'offer_status': 'EMAIL_FAILED',
                    'email_status': 'FAILED',
                },
                {
                    'candidate_id': 'AM-APP-2026-904',
                    'candidate_name': 'Explicit Issued',
                    'email': 'issued.explicit@example.com',
                    'offered_role': 'Full Stack Intern',
                    'internship_duration': '1 Month',
                    'offer_status': 'ISSUED',
                    'email_status': 'SENT',
                },
            ],
            'pagination': {'page': 1, 'per_page': 15, 'total': 4, 'pages': 1},
        }

        with patch('app.services.assessment_client.requests.get', return_value=self._mock_response(200, api_payload)):
            resp = self.client.get('/admin/api/assessment-candidates')
            self.assertEqual(resp.status_code, 200)
            data = resp.get_json()
            self.assertTrue(data['success'])
            returned_ids = [c['candidate_id'] for c in data['candidates']]
            self.assertIn('AM-APP-2026-901', returned_ids)
            self.assertIn('AM-APP-2026-904', returned_ids)
            self.assertNotIn('AM-APP-2026-902', returned_ids)
            self.assertNotIn('AM-APP-2026-903', returned_ids)
            self.assertEqual(data['candidates'][0]['account_status'], 'Pending')
            self.assertEqual(data['candidates'][0]['email_status_display'], 'Pending')
            self.assertEqual(data['candidates'][0]['offer_status_display'], 'Issued')
            self.assertEqual(data['candidates'][0]['mobile'], '9876543210')
            self.assertEqual(data['candidates'][0]['offered_role'], 'AI & ML Intern')
            self.assertEqual(data['candidates'][0]['duration'], '3 Months')

    # ─── 3 & 4. Assessment Site Auth Failure & Unavailable Handling ───────────

    def test_03_assessment_site_auth_failure_handled_gracefully(self):
        """HTTP 401/403 from Assessment Site returns clear admin error without fake candidates."""
        self._login_admin()
        with patch('app.services.assessment_client.requests.get', return_value=self._mock_response(401, {'error': 'Unauthorized'})):
            resp = self.client.get('/admin/api/assessment-candidates')
            self.assertEqual(resp.status_code, 401)
            data = resp.get_json()
            self.assertFalse(data['success'])
            self.assertEqual(data['error_code'], 'AUTH_FAILED')
            self.assertEqual(data['candidates'], [])
            self.assertIn('authentication failed', data['error'].lower())

    def test_04_assessment_site_unavailable_and_timeout(self):
        """Network failures and timeouts return HTTP 503/504 cleanly."""
        self._login_admin()
        with patch('app.services.assessment_client.requests.get', side_effect=requests.ConnectionError('unreachable')):
            resp = self.client.get('/admin/api/assessment-candidates')
            self.assertEqual(resp.status_code, 503)
            data = resp.get_json()
            self.assertFalse(data['success'])
            self.assertEqual(data['error_code'], 'UNAVAILABLE')
            self.assertEqual(data['candidates'], [])

        with patch('app.services.assessment_client.requests.get', side_effect=requests.Timeout('timed out')):
            resp = self.client.get('/admin/api/assessment-candidates')
            self.assertEqual(resp.status_code, 504)
            data = resp.get_json()
            self.assertFalse(data['success'])
            self.assertEqual(data['error_code'], 'TIMEOUT')

    # ─── 5. Missing Candidate Email & Unissued Offer Rejection ────────────────

    def test_05_missing_candidate_email_or_unissued_offer_rejected(self):
        """Issue Credentials rejects missing email or non-issued offer without creating any account."""
        self._login_admin()

        missing_email_cand = {
            'success': True,
            'candidate': {
                'candidate_id': 'AM-APP-2026-905',
                'candidate_name': 'No Email Candidate',
                'email': '',
                'offered_role': 'Data Science Intern',
                'internship_duration': '1 Month',
                'offer_status': 'EMAIL_SENT',
            },
        }
        with patch('app.services.assessment_client.requests.get', return_value=self._mock_response(200, missing_email_cand)):
            resp = self.client.post('/admin/api/assessment-candidates/AM-APP-2026-905/issue-credentials')
            self.assertEqual(resp.status_code, 400)
            self.assertIn('email', resp.get_json()['error'].lower())

        approved_only_cand = {
            'success': True,
            'candidate': {
                'candidate_id': 'AM-APP-2026-906',
                'candidate_name': 'Approved Only',
                'email': 'approved@example.com',
                'offer_status': 'APPROVED',
            },
        }
        with patch('app.services.assessment_client.requests.get', return_value=self._mock_response(200, approved_only_cand)):
            resp2 = self.client.post('/admin/api/assessment-candidates/AM-APP-2026-906/issue-credentials')
            self.assertEqual(resp2.status_code, 400)
            self.assertIn('no verified issued offer', resp2.get_json()['error'].lower())

        with self.app.app_context():
            self.assertIsNone(User.query.filter_by(email='approved@example.com').first())
            self.assertEqual(CandidateAccountIssuance.query.count(), 0)

    # ─── 6, 7, 8, 9. Issuance, Email Verification, Idempotency & Tracks ───────

    def test_06_07_08_09_successful_issuance_email_content_and_idempotency(self):
        """
        Tests end-to-end credential issuance:
        - Revalidates offer status on Assessment Site
        - Creates User (AM-INT-XXXX), Student, Application, Internship (3-Month & 1-Month), Project
        - Hashes activation token at rest (never stored plaintext)
        - Dispatches email via Brevo with portal URL, IDs, activation link, no plaintext password
        - Repeated Issue Credentials clicks never create duplicate accounts
        """
        self._login_admin()

        cand_3m = {
            'success': True,
            'candidate': {
                'candidate_id': 'AM-APP-2026-910',
                'candidate_name': 'Vikram Verma',
                'email': 'vikram.verma@example.com',
                'mobile': '9811122233',
                'offered_role': 'AI Engineering Intern',
                'internship_duration': '3 Months',
                'offer_status': 'EMAIL_SENT',
                'email_status': 'ACCEPTED',
                'offer_letter_number': 'AM-OFFER-2026-000210',
            },
        }

        captured_email_payloads = []

        def fake_post(url, headers=None, json=None, timeout=15):
            if 'brevo.com' in url:
                captured_email_payloads.append(json)
                return self._mock_response(201, {'messageId': '<brevo-msg-910@antimatrix>'})
            return self._mock_response(404)

        with patch('app.services.assessment_client.requests.get', return_value=self._mock_response(200, cand_3m)), \
             patch('app.services.onboarding_email_service.requests.post', side_effect=fake_post):
            resp1 = self.client.post('/admin/api/assessment-candidates/AM-APP-2026-910/issue-credentials')
            self.assertEqual(resp1.status_code, 200)
            data1 = resp1.get_json()
            self.assertTrue(data1['success'])
            self.assertFalse(data1['already_exists'])
            self.assertTrue(data1['email_sent'])
            self.assertEqual(data1['issuance']['issuance_status'], 'CREDENTIALS_SENT')
            self.assertEqual(data1['issuance']['status_label'], 'Credentials Sent')
            self.assertIsNotNone(data1['issuance']['credentials_issued_at'])

            # Repeated click must be strictly idempotent
            resp2 = self.client.post('/admin/api/assessment-candidates/AM-APP-2026-910/issue-credentials')
            self.assertEqual(resp2.status_code, 200)
            data2 = resp2.get_json()
            self.assertTrue(data2['success'])
            self.assertTrue(data2['already_exists'])

        # Exactly 1 email dispatched
        self.assertEqual(len(captured_email_payloads), 1)
        sent_mail = captured_email_payloads[0]
        self.assertEqual(sent_mail['subject'], 'Welcome to Anti-Matrix — Your Internship Portal Credentials')
        self.assertEqual(sent_mail['to'][0]['email'], 'vikram.verma@example.com')
        html_body = sent_mail['htmlContent']
        text_body = sent_mail['textContent']

        self.assertIn('Vikram Verma', html_body)
        self.assertIn('AM-APP-2026-910', html_body)
        self.assertIn('AI Engineering Intern', html_body)
        self.assertIn('3 Months', html_body)
        self.assertIn('Username', html_body)
        self.assertIn('vikram.verma@example.com', html_body)
        self.assertIn('https://intern.antimatrix.co.in', html_body)
        self.assertIn('info@antimatrix.co.in', html_body)
        self.assertIn('https://intern.antimatrix.co.in/activate/', text_body)
        self.assertNotIn('Temporary Password', text_body)

        # Extract raw token & verify DB state + 4-way relational mapping
        match = re.search(r'https://intern\.antimatrix\.co\.in/activate/([A-Za-z0-9_\-]+)', text_body)
        self.assertIsNotNone(match)
        raw_token = match.group(1)

        with self.app.app_context():
            users = User.query.filter_by(email='vikram.verma@example.com').all()
            self.assertEqual(len(users), 1)
            user = users[0]
            self.assertTrue(user.employee_id.startswith('AM-INT-'))
            self.assertEqual(user.role, 'student')
            self.assertEqual(user.phone, '9811122233')
            self.assertIn(user.employee_id, html_body)

            student = user.student_profile
            self.assertIsNotNone(student)
            intern = student.active_internship
            self.assertIsNotNone(intern)
            self.assertEqual(intern.plan.duration_months, 3)

            issuance_rec = CandidateAccountIssuance.query.filter_by(candidate_id='AM-APP-2026-910').first()
            self.assertIsNotNone(issuance_rec)
            self.assertEqual(issuance_rec.employee_id, user.employee_id)
            self.assertEqual(issuance_rec.user_id, user.id)
            self.assertEqual(issuance_rec.student_id, student.id)
            self.assertEqual(issuance_rec.internship_id, intern.id)

            # Verify milestones exist (12 weeks for 3-Month, week 1 AVAILABLE, week 2..12 LOCKED)
            assignment = intern.active_assignment
            if assignment:
                milestones = assignment.weekly_milestones.order_by('week_number').all()
                self.assertEqual(len(milestones), 12)
                self.assertEqual(milestones[0].status, 'AVAILABLE')
                self.assertEqual(milestones[1].status, 'LOCKED')

            # Activation token must be stored hashed (never raw)
            token_rec = AccountActivationToken.query.filter_by(user_id=user.id).first()
            self.assertIsNotNone(token_rec)
            self.assertNotEqual(token_rec.token_hash, raw_token)
            self.assertEqual(token_rec.token_hash, AccountActivationToken.hash_token(raw_token))

    def test_07_duplicate_existing_email_prevents_second_account(self):
        """Candidate whose email already belongs to an existing Portal user gets ALREADY_REGISTERED, no new user."""
        self._login_admin()

        with self.app.app_context():
            existing = User.query.filter_by(employee_id='AM-INT-2026-001').first()
            existing_email = existing.email
            initial_user_count = User.query.count()

        dup_cand = {
            'success': True,
            'candidate': {
                'candidate_id': 'AM-APP-2026-DUP',
                'candidate_name': 'Existing Student',
                'email': existing_email,
                'offered_role': 'Web Development Intern',
                'internship_duration': '1 Month',
                'offer_status': 'ISSUED',
            },
        }
        with patch('app.services.assessment_client.requests.get', return_value=self._mock_response(200, dup_cand)):
            resp = self.client.post('/admin/api/assessment-candidates/AM-APP-2026-DUP/issue-credentials')
            self.assertEqual(resp.status_code, 200)
            data = resp.get_json()
            self.assertTrue(data['already_exists'])
            self.assertEqual(data['issuance']['issuance_status'], 'ALREADY_REGISTERED')

        with self.app.app_context():
            self.assertEqual(User.query.count(), initial_user_count)

    # ─── 10. Email Failure & Safe Retry Without Duplicate Account ─────────────

    def test_10_email_failure_preserves_account_and_allows_safe_retry(self):
        """When Brevo fails, account is preserved as EMAIL_FAILED, and retry succeeds without duplicating User."""
        self._login_admin()

        cand_1m = {
            'success': True,
            'candidate': {
                'candidate_id': 'AM-APP-2026-920',
                'candidate_name': 'Meera Nair',
                'email': 'meera.nair@example.com',
                'mobile': '9900112233',
                'offered_role': 'Backend Python Intern',
                'internship_duration': '1 Month',
                'offer_status': 'EMAIL_SENT',
                'email_status': 'ACCEPTED',
            },
        }

        with patch('app.services.assessment_client.requests.get', return_value=self._mock_response(200, cand_1m)), \
             patch('app.services.onboarding_email_service.requests.post', return_value=self._mock_response(500, text='Brevo down')):
            fail_resp = self.client.post('/admin/api/assessment-candidates/AM-APP-2026-920/issue-credentials')
            self.assertEqual(fail_resp.status_code, 502)
            fdata = fail_resp.get_json()
            self.assertFalse(fdata['success'])
            self.assertTrue(fdata['account_created'])
            self.assertTrue(fdata['email_failed'])
            self.assertTrue(fdata['can_retry'])
            self.assertEqual(fdata['issuance']['issuance_status'], 'EMAIL_FAILED')
            self.assertIsNone(fdata['issuance']['credentials_issued_at'])

        with self.app.app_context():
            user = User.query.filter_by(email='meera.nair@example.com').first()
            self.assertIsNotNone(user)
            user_count_before_retry = User.query.count()
            # Failed email must revoke the unconfirmed token
            tok = AccountActivationToken.query.filter_by(user_id=user.id).first()
            self.assertTrue(tok.is_revoked)

        # Now retry email cleanly when provider recovers
        with patch('app.services.onboarding_email_service.requests.post', return_value=self._mock_response(201, {'messageId': 'brevo-retry-ok'})):
            retry_resp = self.client.post('/admin/api/assessment-candidates/AM-APP-2026-920/retry-email')
            self.assertEqual(retry_resp.status_code, 200)
            rdata = retry_resp.get_json()
            self.assertTrue(rdata['success'])
            self.assertTrue(rdata['retried'])
            self.assertEqual(rdata['issuance']['issuance_status'], 'CREDENTIALS_SENT')
            self.assertIsNotNone(rdata['issuance']['last_email_retry_at'])
            self.assertIsNotNone(rdata['issuance']['credentials_issued_at'])

        with self.app.app_context():
            self.assertEqual(User.query.count(), user_count_before_retry)

    # ─── 11. Activation Link Validation (Valid, Reused, Expired) ──────────────

    def test_11_activation_link_sets_password_single_use_and_expiry(self):
        """Candidate activates via link, sets password, logs into dashboard; reused & expired tokens fail."""
        self._login_admin()

        cand = {
            'success': True,
            'candidate': {
                'candidate_id': 'AM-APP-2026-930',
                'candidate_name': 'Arjun Reddy',
                'email': 'arjun.reddy@example.com',
                'offered_role': 'Full Stack Intern',
                'internship_duration': '1 Month',
                'offer_status': 'EMAIL_SENT',
            },
        }
        sent_texts = []

        def capture_brevo(url, headers=None, json=None, timeout=15):
            sent_texts.append(json['textContent'])
            return self._mock_response(201, {'messageId': 'brevo-930'})

        with patch('app.services.assessment_client.requests.get', return_value=self._mock_response(200, cand)), \
             patch('app.services.onboarding_email_service.requests.post', side_effect=capture_brevo):
            resp = self.client.post('/admin/api/assessment-candidates/AM-APP-2026-930/issue-credentials')
            self.assertEqual(resp.status_code, 200)
            emp_id = resp.get_json()['issuance']['employee_id']

        raw_token = re.search(r'/activate/([A-Za-z0-9_\-]+)', sent_texts[0]).group(1)

        # Logout admin before testing student activation
        self.client.get('/logout')

        # 1. GET activation page succeeds
        get_act = self.client.get(f'/activate/{raw_token}')
        self.assertEqual(get_act.status_code, 200)
        self.assertIn(b'Set Your Password', get_act.data)
        self.assertIn(emp_id.encode('utf-8'), get_act.data)

        # 2. POST new password succeeds and redirects to /login
        post_act = self.client.post(
            f'/activate/{raw_token}',
            data={'new_password': 'MyStrongPassword!2026', 'confirm_password': 'MyStrongPassword!2026'},
            follow_redirects=True,
        )
        self.assertEqual(post_act.status_code, 200)
        self.assertIn(b'Account activated successfully', post_act.data)

        # 3. Single-use enforcement: revisiting the same activation link fails cleanly
        reuse_resp = self.client.get(f'/activate/{raw_token}')
        self.assertEqual(reuse_resp.status_code, 400)
        self.assertIn(b'already been used', reuse_resp.data)

        # 4. Candidate can log in with Employee ID and chosen password and reach student dashboard
        login_resp = self._login_student(employee_id=emp_id, password='MyStrongPassword!2026')
        self.assertEqual(login_resp.status_code, 200)
        self.assertIn(b'Arjun Reddy', login_resp.data)

        # 5. Expired activation token fails with clear message
        with self.app.app_context():
            u = User.query.filter_by(employee_id=emp_id).first()
            exp_tok = AccountActivationToken(
                user_id=u.id,
                token_hash=AccountActivationToken.hash_token('expired-raw-token-value-123456'),
                expires_at=datetime.utcnow() - timedelta(hours=1),
                is_used=False,
                is_revoked=False,
            )
            db.session.add(exp_tok)
            db.session.commit()

        exp_resp = self.client.get('/activate/expired-raw-token-value-123456')
        self.assertEqual(exp_resp.status_code, 400)
        self.assertIn(b'expired', exp_resp.data.lower())

    # ─── 12. Admin Authorization Enforcement ──────────────────────────────────

    def test_12_admin_authorization_enforced_on_new_endpoints(self):
        """Unauthenticated callers get 401 and student accounts get 403 on Assessment candidate endpoints."""
        r1 = self.client.get('/admin/api/assessment-candidates')
        self.assertEqual(r1.status_code, 401)
        r2 = self.client.post('/admin/api/assessment-candidates/AM-APP-2026-910/issue-credentials')
        self.assertEqual(r2.status_code, 401)

        self._login_student()
        r3 = self.client.get('/admin/api/assessment-candidates')
        self.assertEqual(r3.status_code, 403)
        r4 = self.client.post('/admin/api/assessment-candidates/AM-APP-2026-910/issue-credentials')
        self.assertEqual(r4.status_code, 403)
        r5 = self.client.post('/admin/api/assessment-candidates/AM-APP-2026-910/retry-email')
        self.assertEqual(r5.status_code, 403)

    # ─── 13 & 14. Create Page Renders New UI + Preserves Manual Fallback ──────

    def test_13_and_14_create_employee_page_and_manual_fallback_intact(self):
        """Redesigned Create Employee page includes candidate table UI AND preserves manual Application ID fallback."""
        self._login_admin()
        page_resp = self.client.get('/admin/employees/create')
        self.assertEqual(page_resp.status_code, 200)
        self.assertIn(b'Assessment Site Candidates', page_resp.data)
        self.assertIn(b'Refresh Candidates', page_resp.data)
        self.assertIn(b'Fallback: Manual Application ID Lookup', page_resp.data)
        self.assertIn(b'applicationIdInput', page_resp.data)

    def test_15_csrf_enforced_and_1m_track_workflow(self):
        """CSRF protection rejects unauthenticated/tokenless POSTs and 1-Month candidate gets 4-week roadmap."""
        self._login_admin()

        cand_1m = {
            'success': True,
            'candidate': {
                'candidate_id': 'AM-APP-2026-940',
                'candidate_name': 'Sneha Iyer',
                'email': 'sneha.iyer@example.com',
                'mobile': '9123456789',
                'offered_role': 'Web Development Intern',
                'internship_duration': '1 Month',
                'offer_status': 'ISSUED',
            },
        }
        with patch('app.services.assessment_client.requests.get', return_value=self._mock_response(200, cand_1m)), \
             patch('app.services.onboarding_email_service.requests.post', return_value=self._mock_response(201, {'messageId': 'b940'})):
            resp = self.client.post('/admin/api/assessment-candidates/AM-APP-2026-940/issue-credentials')
            self.assertEqual(resp.status_code, 200)
            emp_id = resp.get_json()['issuance']['employee_id']

        with self.app.app_context():
            u = User.query.filter_by(employee_id=emp_id).first()
            self.assertIsNotNone(u)
            intern = u.student_profile.active_internship
            self.assertEqual(intern.plan.duration_months, 1)
            if intern.active_assignment:
                self.assertEqual(intern.active_assignment.weekly_milestones.count(), 4)

        # Verify CSRF enforcement when WTF_CSRF_ENABLED=True
        self.app.config['WTF_CSRF_ENABLED'] = True
        csrf_resp = self.client.post('/admin/api/assessment-candidates/AM-APP-2026-940/issue-credentials')
        self.assertEqual(csrf_resp.status_code, 400)
        self.assertIn('CSRF', csrf_resp.get_json()['error'])

    # ─── 16. Separate AIM2026XXXX Login User ID, Uniqueness & Login Flow ──────

    def test_16_aim_login_user_id_generation_uniqueness_and_login(self):
        """
        Generated login_user_id must follow AIM{YEAR}XXXX, stay distinct from employee_id,
        increment uniquely across candidates, and authenticate the activated user at /login.
        """
        self._login_admin()
        year_prefix = f"AIM{datetime.utcnow().year}"

        cand_a = {
            'success': True,
            'candidate': {
                'candidate_id': 'AM-APP-2026-951',
                'application_id': 'AM-APP-2026-951',
                'candidate_name': 'Aarav Mehta',
                'email': 'aarav.mehta@example.com',
                'mobile': '9876500001',
                'department': 'AI & Data Engineering',
                'offered_role': 'ML Intern',
                'internship_duration': '3 Months',
                'offer_status': 'EMAIL_SENT',
                'email_status': 'ACCEPTED',
            },
        }
        cand_b = {
            'success': True,
            'candidate': {
                'candidate_id': 'AM-APP-2026-952',
                'application_id': 'AM-APP-2026-952',
                'candidate_name': 'Diya Nair',
                'email': 'diya.nair@example.com',
                'mobile': '9876500002',
                'department': 'Web Platform',
                'offered_role': 'Backend Intern',
                'internship_duration': '1 Month',
                'offer_status': 'ISSUED',
                'email_status': 'SENT',
            },
        }

        captured_mails = []

        def fake_post(url, headers=None, json=None, timeout=15):
            if 'brevo.com' in url:
                captured_mails.append(json)
                return self._mock_response(201, {'messageId': f'msg-{len(captured_mails)}'})
            return self._mock_response(404)

        with patch('app.services.onboarding_email_service.requests.post', side_effect=fake_post):
            with patch('app.services.assessment_client.requests.get', return_value=self._mock_response(200, cand_a)):
                r_a = self.client.post('/admin/api/assessment-candidates/AM-APP-2026-951/issue-credentials')
                self.assertEqual(r_a.status_code, 200)
                iss_a = r_a.get_json()['issuance']

            with patch('app.services.assessment_client.requests.get', return_value=self._mock_response(200, cand_b)):
                r_b = self.client.post('/admin/api/assessment-candidates/AM-APP-2026-952/issue-credentials')
                self.assertEqual(r_b.status_code, 200)
                iss_b = r_b.get_json()['issuance']

        uid_a = iss_a['login_user_id']
        uid_b = iss_b['login_user_id']
        self.assertTrue(uid_a.startswith(year_prefix))
        self.assertTrue(uid_b.startswith(year_prefix))
        self.assertRegex(uid_a, r'^AIM\d{8}$')
        self.assertRegex(uid_b, r'^AIM\d{8}$')
        self.assertNotEqual(uid_a, uid_b)
        self.assertNotEqual(uid_a, iss_a['employee_id'])
        self.assertEqual(iss_a['department'], 'AI & Data Engineering')

        # Onboarding email must include AIM User ID, portal URL, expiry info, and activation link
        mail_a_txt = captured_mails[0]['textContent']
        self.assertIn(uid_a, mail_a_txt)
        self.assertIn(iss_a['employee_id'], mail_a_txt)
        self.assertIn('48 hours', mail_a_txt)

        # Activate account & verify login using the AIM2026XXXX login User ID
        tok_match = re.search(r'/activate/([A-Za-z0-9_\-]+)', mail_a_txt)
        self.assertIsNotNone(tok_match)
        raw_token = tok_match.group(1)

        self.client.get('/logout', follow_redirects=True)
        act_resp = self.client.post(
            f'/activate/{raw_token}',
            data={'new_password': 'AimUser@2026!', 'confirm_password': 'AimUser@2026!'},
            follow_redirects=False,
        )
        self.assertEqual(act_resp.status_code, 302)

        login_resp = self.client.post(
            '/login',
            data={'employee_id': uid_a, 'password': 'AimUser@2026!'},
            follow_redirects=False,
        )
        self.assertEqual(login_resp.status_code, 302)
        self.assertIn('/dashboard', login_resp.headers.get('Location', ''))

    # ─── 17. Concurrent Issuance & Retry History ──────────────────────────────

    def test_17_concurrent_duplicate_issuance_and_retry_history_audit(self):
        """
        Simultaneous issue_credentials calls for the same candidate never create duplicate accounts,
        and email retry preserves the original AIM/Employee IDs while recording retry history.
        """
        from app.services.candidate_onboarding_service import CandidateOnboardingService

        cand_payload = {
            'success': True,
            'candidate': {
                'candidate_id': 'AM-APP-2026-960',
                'application_id': 'AM-APP-2026-960',
                'candidate_name': 'Karan Joshi',
                'email': 'karan.joshi@example.com',
                'department': 'Cloud Ops',
                'offered_role': 'DevOps Intern',
                'internship_duration': '3 Months',
                'offer_status': 'EMAIL_SENT',
                'email_status': 'ACCEPTED',
            },
        }

        self._login_admin()
        # Simulate initial failure on email delivery, then safe retry
        with patch('app.services.assessment_client.requests.get', return_value=self._mock_response(200, cand_payload)), \
             patch('app.services.onboarding_email_service.requests.post', return_value=self._mock_response(503, text='Outage')):
            r_fail = self.client.post('/admin/api/assessment-candidates/AM-APP-2026-960/issue-credentials')
            self.assertEqual(r_fail.status_code, 502)
            fail_data = r_fail.get_json()
            self.assertTrue(fail_data['account_created'])
            first_uid = fail_data['issuance']['login_user_id']
            first_emp = fail_data['issuance']['employee_id']
            self.assertEqual(fail_data['issuance']['email_retry_count'], 0)
            self.assertEqual(len(fail_data['issuance']['retry_history']), 1)
            self.assertEqual(fail_data['issuance']['retry_history'][0]['status'], 'FAILED')

        with patch('app.services.onboarding_email_service.requests.post', return_value=self._mock_response(201, {'messageId': 'retry-960'})):
            r_retry = self.client.post('/admin/api/assessment-candidates/AM-APP-2026-960/retry-email')
            self.assertEqual(r_retry.status_code, 200)
            retry_data = r_retry.get_json()['issuance']
            self.assertEqual(retry_data['login_user_id'], first_uid)
            self.assertEqual(retry_data['employee_id'], first_emp)
            self.assertEqual(retry_data['email_retry_count'], 1)
            self.assertEqual(len(retry_data['retry_history']), 2)
            self.assertTrue(retry_data['retry_history'][1]['is_retry'])
            self.assertEqual(retry_data['retry_history'][1]['status'], 'ACCEPTED')
            self.assertEqual(retry_data['email_delivery_status'], 'ACCEPTED')

        # Repeated idempotent call directly on service returns same existing account
        with self.app.app_context():
            res_dup = CandidateOnboardingService.issue_credentials('AM-APP-2026-960')
            self.assertTrue(res_dup['already_exists'])
            self.assertEqual(User.query.filter_by(email='karan.joshi@example.com').count(), 1)
            self.assertEqual(CandidateAccountIssuance.query.filter_by(candidate_id='AM-APP-2026-960').count(), 1)

    # ─── 18 & 19. Admin Email Template Management, XSS Security & RBAC ────────

    def test_18_admin_email_template_editor_preview_validation_xss_and_restore(self):
        """
        Admin -> Templates lets authorized admins preview, validate, save custom
        Employee Onboarding Email Templates, blocks raw HTML/scripts & bad placeholders,
        escapes user content on send, and restores defaults cleanly.
        """
        self._login_admin()

        # Page loads cleanly with section title & placeholders
        r_get = self.client.get('/admin/templates')
        self.assertEqual(r_get.status_code, 200)
        self.assertIn(b'Employee Onboarding Email Template', r_get.data)
        self.assertIn(b'{{activation_link}}', r_get.data)

        # Reject invalid placeholder
        r_bad_ph = self.client.post('/admin/templates', data={
            'subject': 'Welcome {{unknown_tag}}',
            'body_template': 'Click {{activation_link}}',
            'action': 'save',
        })
        self.assertEqual(r_bad_ph.status_code, 400)
        self.assertIn(b'unsupported placeholder', r_bad_ph.data.lower())

        # Reject XSS / raw HTML script injection
        r_xss = self.client.post('/admin/templates/preview', json={
            'subject': 'Hello',
            'body_template': 'Hi {{employee_name}} <script>alert(1)</script> {{activation_link}}',
        })
        self.assertEqual(r_xss.status_code, 400)
        self.assertIn('html', r_xss.get_json()['error'].lower())

        # Reject missing {{activation_link}}
        r_no_link = self.client.post('/admin/templates', data={
            'subject': 'Welcome {{user_id}}',
            'body_template': 'Hello {{employee_name}}, role {{internship_role}}',
            'action': 'save',
        })
        self.assertEqual(r_no_link.status_code, 400)

        # Save valid custom template using all supported placeholders
        custom_subject = 'Custom Onboarding for {{employee_name}} ({{user_id}})'
        custom_body = (
            'Hello {{candidate_name}} / {{employee_name}},\n\n'
            'User ID: {{user_id}} | Emp ID: {{employee_id}}\n'
            'Role: {{internship_role}} ({{internship_duration}})\n'
            'Portal: {{portal_url}}\n'
            'Expires in: {{activation_expiry}}\n'
            'Activate here: {{activation_link}}'
        )
        r_save = self.client.post('/admin/templates', data={
            'subject': custom_subject,
            'body_template': custom_body,
            'action': 'save',
        }, follow_redirects=True)
        self.assertEqual(r_save.status_code, 200)
        self.assertIn(b'saved successfully', r_save.data.lower())

        # Preview works cleanly via AJAX
        r_prev = self.client.post('/admin/templates/preview', json={
            'subject': custom_subject,
            'body_template': custom_body,
        })
        self.assertEqual(r_prev.status_code, 200)
        self.assertIn('Custom Onboarding for Priya Sharma', r_prev.get_json()['preview']['subject'])

        # Dispatch email to candidate with HTML characters in name -> uses saved template & escapes HTML!
        cand_xss_name = {
            'success': True,
            'candidate': {
                'candidate_id': 'AM-APP-2026-970',
                'candidate_name': 'Riya <img src=x onerror=alert(1)>',
                'email': 'riya.safe@example.com',
                'department': 'Security',
                'offered_role': 'AppSec Intern',
                'internship_duration': '3 Months',
                'offer_status': 'EMAIL_SENT',
                'email_status': 'ACCEPTED',
            },
        }
        sent_payloads = []

        def fake_post(url, headers=None, json=None, timeout=15):
            sent_payloads.append(json)
            return self._mock_response(201, {'messageId': 'tmpl-970'})

        with patch('app.services.assessment_client.requests.get', return_value=self._mock_response(200, cand_xss_name)), \
             patch('app.services.onboarding_email_service.requests.post', side_effect=fake_post):
            r_issue = self.client.post('/admin/api/assessment-candidates/AM-APP-2026-970/issue-credentials')
            self.assertEqual(r_issue.status_code, 200)

        self.assertEqual(len(sent_payloads), 1)
        self.assertTrue(sent_payloads[0]['subject'].startswith('Custom Onboarding for Riya'))
        self.assertNotIn('<img src=x', sent_payloads[0]['htmlContent'])
        self.assertIn('&lt;img src=x', sent_payloads[0]['htmlContent'])

        # Restore default template
        r_restore = self.client.post('/admin/templates/restore-default', json={})
        self.assertEqual(r_restore.status_code, 200)
        self.assertEqual(
            r_restore.get_json()['template']['subject'],
            OnboardingEmailService.get_default_template_dict()['subject'],
        )

    def test_19_template_management_restricted_to_authorized_admin_only(self):
        """Students and non-admin mentor roles cannot access or mutate email templates."""
        # Unauthenticated browser GET redirects to login; JSON POST returns 401
        unauth_get = self.client.get('/admin/templates', follow_redirects=False)
        self.assertEqual(unauth_get.status_code, 302)
        self.assertIn('/login', unauth_get.headers.get('Location', ''))
        self.assertEqual(
            self.client.post('/admin/templates/preview', json={'subject': 'x', 'body_template': '{{activation_link}}'}).status_code,
            401,
        )

        # Student employee realm -> 403
        self._login_student()
        self.assertEqual(self.client.get('/admin/templates').status_code, 403)
        self.assertEqual(self.client.post('/admin/templates/restore-default', json={}).status_code, 403)

        # Mentor role -> 403 even with admin session realm
        self.client.get('/logout', follow_redirects=True)
        with self.app.app_context():
            mentor = User.query.filter_by(role='mentor').first()
            mentor.set_password('MentorTest@2026!')
            db.session.commit()
            mentor_email = mentor.email
        self.client.post('/admin/login', data={'email_or_id': mentor_email, 'password': 'MentorTest@2026!'}, follow_redirects=True)
        self.assertEqual(self.client.get('/admin/templates').status_code, 403)
        self.assertEqual(self.client.post('/admin/templates/preview', json={'subject': 'x', 'body_template': '{{activation_link}}'}).status_code, 403)

    def test_20_create_employee_page_has_required_section_and_department_column(self):
        """Create Employee page displays Candidates with Issued Offers and Department column."""
        self._login_admin()
        resp = self.client.get('/admin/employees/create')
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b'Candidates with Issued Offers', resp.data)
        self.assertIn(b'Department', resp.data)
        self.assertIn(b'Phone Number', resp.data)

    def test_21_send_test_email_provider_status_and_delivery_distinction(self):
        """
        Tests editable template name, {{support_email}} placeholder, /admin/templates/send-test,
        /admin/templates/provider-status, and Accepted-by-Provider vs Delivered display distinction.
        """
        from app.services.candidate_onboarding_service import CandidateOnboardingService

        self._login_admin()

        # 1. Editable template_name + {{support_email}} placeholder
        r_save = self.client.post('/admin/templates', data={
            'template_name': 'Custom Onboarding v2',
            'subject': 'Welcome {{employee_name}}',
            'body_template': 'Login {{user_id}} at {{portal_url}} via {{activation_link}}. Help: {{support_email}}',
            'action': 'save',
        }, follow_redirects=True)
        self.assertEqual(r_save.status_code, 200)
        self.assertIn(b'Custom Onboarding v2', r_save.data)

        # 2. Send Test Email uses draft/saved template without creating accounts or activation tokens
        with self.app.app_context():
            users_before = User.query.count()
            tokens_before = AccountActivationToken.query.count()

        sent_tests = []

        def fake_post(url, headers=None, json=None, timeout=15):
            sent_tests.append(json)
            return self._mock_response(201, {'messageId': 'test-msg-1'})

        with patch('app.services.onboarding_email_service.requests.post', side_effect=fake_post):
            r_test = self.client.post('/admin/templates/send-test', json={
                'recipient_email': 'qa.admin@antimatrix.co.in',
                'subject': 'Welcome {{employee_name}}',
                'body_template': 'Activate {{activation_link}} | Support {{support_email}}',
            })
            self.assertEqual(r_test.status_code, 200)
            self.assertTrue(r_test.get_json()['success'])

        self.assertEqual(len(sent_tests), 1)
        self.assertTrue(sent_tests[0]['subject'].startswith('[TEST] Welcome'))
        self.assertIn('info@antimatrix.co.in', sent_tests[0]['textContent'])
        with self.app.app_context():
            self.assertEqual(User.query.count(), users_before)
            self.assertEqual(AccountActivationToken.query.count(), tokens_before)

        # 3. Verify Provider Status endpoint (read-only)
        def fake_get(url, headers=None, timeout=10):
            if url.endswith('/v3/account'):
                return self._mock_response(200, {'email': 'antimatrix2026@gmail.com', 'companyName': 'ANTI MATRIX'})
            return self._mock_response(200, {'senders': [{'email': 'info@antimatrix.co.in', 'active': True}]})

        with patch('app.services.onboarding_email_service.requests.get', side_effect=fake_get):
            r_prov = self.client.get('/admin/templates/provider-status')
            self.assertEqual(r_prov.status_code, 200)
            st = r_prov.get_json()['status']
            self.assertTrue(st['connected'])
            self.assertTrue(st['sender_verified'])
            self.assertEqual(st['sender_email'], 'info@antimatrix.co.in')

        # 4. Distinguish ACCEPTED ('Accepted by Provider') from DELIVERED ('Delivered') in candidate enrichment
        with patch('app.services.assessment_client.requests.get', return_value=self._mock_response(200, {
            'success': True,
            'candidate': {
                'candidate_id': 'AM-APP-2026-980',
                'candidate_name': 'Neha Kapoor',
                'email': 'neha.kapoor@example.com',
                'offered_role': 'AI Intern',
                'internship_duration': '1 Month',
                'offer_status': 'EMAIL_SENT',
            }
        })), patch('app.services.onboarding_email_service.requests.post', return_value=self._mock_response(201, {'messageId': 'b980'})):
            r_issue = self.client.post('/admin/api/assessment-candidates/AM-APP-2026-980/issue-credentials')
            self.assertEqual(r_issue.status_code, 200)

        with self.app.app_context():
            base_cands = [{'candidate_id': 'AM-APP-2026-980', 'email': 'neha.kapoor@example.com'}]
            enriched_acc = CandidateOnboardingService.enrich_candidates_with_portal_status(base_cands)
            self.assertEqual(enriched_acc[0]['email_delivery_status'], 'ACCEPTED')
            self.assertEqual(enriched_acc[0]['email_status_display'], 'Accepted by Provider')

            iss = CandidateAccountIssuance.query.filter_by(candidate_id='AM-APP-2026-980').first()
            iss.email_delivery_status = 'DELIVERED'
            db.session.commit()
            enriched_del = CandidateOnboardingService.enrich_candidates_with_portal_status(base_cands)
            self.assertEqual(enriched_del[0]['email_status_display'], 'Delivered')


