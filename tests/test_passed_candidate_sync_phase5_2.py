"""Phase 5.2 Tests: Passed Candidate Sync, Multi-Page Merge, Filters, Offer Lock, and 4-Domain Allocation."""

import json
import unittest
from unittest.mock import MagicMock, patch

import requests

from app import create_app
from app.extensions import db
from app.models import CandidateAccountIssuance, Project, User
from app.seed import seed_initial_data
from tests.test_config import TestConfig


class PassedCandidateSyncPhase52TestCase(unittest.TestCase):
    def setUp(self):
        self.app = create_app(TestConfig)
        self.app.config.update({
            'WTF_CSRF_ENABLED': False,
            'ASSESSMENT_SITE_URL': 'https://assesment.antimatrix.co.in',
            'ASSESSMENT_SYNC_SECRET': 'test-sync-secret',
            'BREVO_API_KEY': 'test-brevo-key',
            'BREVO_SENDER_EMAIL': 'info@antimatrix.co.in',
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

    @staticmethod
    def _mock_resp(status_code=200, json_data=None):
        resp = MagicMock(spec=requests.Response)
        resp.status_code = status_code
        resp.text = json.dumps(json_data or {})
        resp.json.return_value = json_data
        return resp

    def test_01_all_passed_candidates_across_pages_merged_without_side_effects(self):
        self._login_admin()

        page1 = {
            'success': True,
            'data': [
                {
                    'candidate_id': 'AM-APP-000625',
                    'application_id': 'AM-APP-000625',
                    'full_name': 'N BAHULI NAIDU',
                    'email': 'n.naidu.ug24@nsut.ac.in',
                    'phone': '7898375037',
                    'internship_domain': 'ARTIFICIAL INTELLIGENCE & MACHINE LEARNING',
                    'internship_role': 'AI/ML INTERN',
                    'internship_duration': '3_months',
                    'assessment_score': 95.0,
                    'assessment_completion_status': 'COMPLETED',
                    'pass_fail_status': 'PASSED',
                    'passed': True,
                    'offer_issued': False,
                    'offer_status': 'NOT_ISSUED',
                },
                {
                    'candidate_id': 'AM-APP-000624',
                    'application_id': 'AM-APP-000624',
                    'full_name': 'RIDHIMA GOEL',
                    'email': 'ridhima.goel.ug24@nsut.ac.in',
                    'phone': '8510005587',
                    'internship_domain': 'ARTIFICIAL INTELLIGENCE & MACHINE LEARNING',
                    'internship_role': 'AI/ML INTERN',
                    'internship_duration': '3_months',
                    'assessment_score': 100.0,
                    'assessment_completion_status': 'COMPLETED',
                    'pass_fail_status': 'PASSED',
                    'passed': True,
                    'offer_issued': False,
                    'offer_status': 'NOT_ISSUED',
                },
                {
                    'candidate_id': 'AM-APP-000611',
                    'application_id': 'AM-APP-000611',
                    'full_name': 'Failed Should Exclude',
                    'email': 'failed@example.com',
                    'assessment_score': 10.0,
                    'assessment_completion_status': 'COMPLETED',
                    'pass_fail_status': 'FAILED',
                    'passed': False,
                    'offer_status': 'NOT_ISSUED',
                },
            ],
            'pagination': {'page': 1, 'per_page': 100, 'total': 5, 'pages': 2},
        }
        page2 = {
            'success': True,
            'data': [
                {
                    'candidate_id': 'AM-APP-000619',
                    'application_id': 'AM-APP-000619',
                    'full_name': 'Seyed Ahmed LH',
                    'email': 'seyed@example.com',
                    'internship_domain': 'WEB DEVELOPMENT',
                    'internship_role': 'WEB DEVELOPMENT INTERN',
                    'internship_duration': '3_months',
                    'assessment_score': 40.0,
                    'assessment_completion_status': 'COMPLETED',
                    'pass_fail_status': 'PASSED',
                    'passed': True,
                    'offer_issued': True,
                    'offer_status': 'EMAIL_SENT',
                    'email_status': 'ACCEPTED',
                },
                {
                    'candidate_id': 'AM-APP-000601',
                    'application_id': 'AM-APP-000601',
                    'full_name': 'PRAVEEN',
                    'email': 'praveen@example.com',
                    'internship_domain': 'DATA ANALYTICS',
                    'internship_role': 'DATA ANALYTICS INTERN',
                    'internship_duration': '1_month',
                    'assessment_score': 100.0,
                    'assessment_completion_status': 'COMPLETED',
                    'pass_fail_status': 'PASSED',
                    'passed': True,
                    'offer_issued': True,
                    'offer_status': 'EMAIL_SENT',
                    'email_status': 'ACCEPTED',
                },
            ],
            'pagination': {'page': 2, 'per_page': 100, 'total': 5, 'pages': 2},
        }

        with self.app.app_context():
            initial_users = User.query.count()

        with patch(
            'app.services.assessment_client.requests.get',
            side_effect=[self._mock_resp(200, page1), self._mock_resp(200, page2)],
        ), patch('app.services.onboarding_email_service.requests.post') as mock_mail:
            r = self.client.get('/admin/api/assessment-candidates')
            self.assertEqual(r.status_code, 200)
            body = r.get_json()
            self.assertTrue(body['success'])
            ids = {c['application_id'] for c in body['candidates']}
            self.assertEqual(ids, {'AM-APP-000625', 'AM-APP-000624', 'AM-APP-000619', 'AM-APP-000601'})
            self.assertNotIn('AM-APP-000611', ids)
            self.assertEqual(body['summary']['total_passed'], 4)
            self.assertEqual(body['summary']['offer_issued'], 2)
            self.assertEqual(body['summary']['offer_pending'], 2)
            self.assertIsNotNone(body.get('synced_at'))

            by_id = {c['application_id']: c for c in body['candidates']}
            self.assertEqual(by_id['AM-APP-000625']['assessment_score'], 95.0)
            self.assertEqual(by_id['AM-APP-000625']['canonical_domain'], 'AIML')
            self.assertFalse(by_id['AM-APP-000625']['offer_issued'])
            self.assertTrue(by_id['AM-APP-000625']['offer_pending_lock'])
            self.assertFalse(by_id['AM-APP-000625']['can_issue'])
            self.assertEqual(by_id['AM-APP-000619']['canonical_domain'], 'FULLSTACK')
            self.assertTrue(by_id['AM-APP-000619']['offer_issued'])
            self.assertTrue(by_id['AM-APP-000619']['can_issue'])
            mock_mail.assert_not_called()

        with self.app.app_context():
            self.assertEqual(User.query.count(), initial_users)

    def test_02_filters_offer_domain_duration_and_email_failed_and_pending_offer_lock(self):
        self._login_admin()

        with self.app.app_context():
            db.session.add(CandidateAccountIssuance(
                candidate_id='AM-APP-000622',
                application_id='AM-APP-000622',
                candidate_name='Shaik Samiulla',
                candidate_email='shaik@example.com',
                user_id=1,
                employee_id='AM-INT-0007',
                login_user_id='AIM20260005',
                issuance_status='EMAIL_FAILED',
                email_delivery_status='FAILED',
                account_creation_status='CREATED',
            ))
            db.session.commit()

        all_mock = {
            'success': True,
            'data': [
                {
                    'candidate_id': 'AM-APP-000625',
                    'full_name': 'N BAHULI NAIDU',
                    'email': 'n.naidu.ug24@nsut.ac.in',
                    'internship_domain': 'ARTIFICIAL INTELLIGENCE & MACHINE LEARNING',
                    'internship_duration': '3_months',
                    'assessment_score': 95.0,
                    'passed': True,
                    'offer_status': 'NOT_ISSUED',
                },
                {
                    'candidate_id': 'AM-APP-000619',
                    'full_name': 'Seyed Ahmed LH',
                    'email': 'seyed@example.com',
                    'internship_domain': 'WEB DEVELOPMENT',
                    'internship_duration': '3_months',
                    'assessment_score': 40.0,
                    'passed': True,
                    'offer_status': 'EMAIL_SENT',
                    'email_status': 'ACCEPTED',
                },
                {
                    'candidate_id': 'AM-APP-000601',
                    'full_name': 'PRAVEEN',
                    'email': 'praveen@example.com',
                    'internship_domain': 'DATA ANALYTICS',
                    'internship_duration': '1_month',
                    'assessment_score': 100.0,
                    'passed': True,
                    'offer_status': 'EMAIL_SENT',
                    'email_status': 'ACCEPTED',
                },
                {
                    'candidate_id': 'AM-APP-000622',
                    'full_name': 'Shaik Samiulla',
                    'email': 'shaik@example.com',
                    'internship_domain': 'ARTIFICIAL INTELLIGENCE & MACHINE LEARNING',
                    'internship_duration': '3_months',
                    'assessment_score': 96.0,
                    'passed': True,
                    'offer_status': 'EMAIL_SENT',
                    'email_status': 'ACCEPTED',
                },
            ],
            'pagination': {'page': 1, 'per_page': 100, 'total': 4, 'pages': 1},
        }

        with patch('app.services.assessment_client.requests.get', return_value=self._mock_resp(200, all_mock)):
            r_pending = self.client.get('/admin/api/assessment-candidates?status_filter=offer_pending')
            self.assertEqual([c['application_id'] for c in r_pending.get_json()['candidates']], ['AM-APP-000625'])

            r_fs = self.client.get('/admin/api/assessment-candidates?domain=FULLSTACK')
            self.assertEqual([c['application_id'] for c in r_fs.get_json()['candidates']], ['AM-APP-000619'])

            r_1m = self.client.get('/admin/api/assessment-candidates?duration=1')
            self.assertEqual([c['application_id'] for c in r_1m.get_json()['candidates']], ['AM-APP-000601'])

            r_fail = self.client.get('/admin/api/assessment-candidates?status_filter=email_failed')
            self.assertEqual([c['application_id'] for c in r_fail.get_json()['candidates']], ['AM-APP-000622'])

        # Pending offer cannot silently bypass offer approval policy
        unissued_detail = {
            'success': False,
            'error': 'Candidate not found or offer letter has not been issued.',
        }
        with patch('app.services.assessment_client.requests.get', return_value=self._mock_resp(404, unissued_detail)):
            r_block = self.client.post('/admin/api/assessment-candidates/AM-APP-000625/issue-credentials')
            self.assertEqual(r_block.status_code, 400)
            self.assertIn('offer', r_block.get_json()['error'].lower())

    def test_03_unauthenticated_rejected_and_create_employee_page_renders_columns(self):
        unauth = self.client.get('/admin/api/assessment-candidates')
        self.assertIn(unauth.status_code, (401, 302))

        self._login_admin()
        page = self.client.get('/admin/employees/create')
        self.assertEqual(page.status_code, 200)
        html = page.data.decode('utf-8')
        for expected in (
            'Passed Candidates (Assessment Portal Sync)',
            'Assessment Score',
            'Assessment Status',
            'Internship Domain',
            'Offer Pending',
            'Email Failed',
            'Send Offer',
            'Confirm Offer Letter Issuance',
            'Last Sync',
        ):
            self.assertIn(expected, html)

    def test_04_send_offer_button_modal_workflow_and_existing_employee_protection(self):
        """
        Send Offer invokes Assessment Portal POST /issue-offer with HMAC signing, updates row so
        Issue Credentials becomes available, handles 409 approval gate and 502 email failure cleanly,
        and never touches existing onboarded employees.
        """
        self._login_admin()

        # Existing onboarded employee must not be recreated or re-emailed
        with self.app.app_context():
            db.session.add(CandidateAccountIssuance(
                candidate_id='AM-APP-000601',
                application_id='AM-APP-000601',
                candidate_name='PRAVEEN',
                candidate_email='praveensekar@example.com',
                user_id=1,
                employee_id='AM-INT-0003',
                login_user_id='AIM20260001',
                issuance_status='CREDENTIALS_SENT',
                email_delivery_status='ACCEPTED',
                account_creation_status='CREATED',
            ))
            db.session.commit()

        with patch('app.services.assessment_client.requests.post') as mock_post:
            r_existing = self.client.post(
                '/admin/api/assessment-candidates/AM-APP-000601/send-offer',
                json={'confirm_approval': True},
            )
            self.assertEqual(r_existing.status_code, 409)
            self.assertEqual(r_existing.get_json()['error_code'], 'ACCOUNT_ALREADY_EXISTS')
            mock_post.assert_not_called()

        # 409 APPROVAL_REQUIRED handling
        approval_req_body = {
            'success': False,
            'error_code': 'APPROVAL_REQUIRED',
            'approval_required': True,
            'approval_url': 'https://assesment.antimatrix.co.in/admin/offer-letters/7/review',
            'error': 'Offer letter is Pending Approval.',
        }
        with patch('app.services.assessment_client.requests.post', return_value=self._mock_resp(409, approval_req_body)):
            r_req = self.client.post(
                '/admin/api/assessment-candidates/AM-APP-000625/send-offer',
                json={'confirm_approval': False},
            )
            self.assertEqual(r_req.status_code, 409)
            self.assertTrue(r_req.get_json()['approval_required'])
            self.assertIn('/review', r_req.get_json()['approval_url'])

        # 502 EMAIL_FAILED handling
        fail_body = {
            'success': False,
            'error_code': 'EMAIL_FAILED',
            'offer_status': 'EMAIL_FAILED',
            'email_status': 'FAILED',
            'error': 'Email delivery failed: Brevo 500',
            'candidate': {
                'candidate_id': 'AM-APP-000625',
                'application_id': 'AM-APP-000625',
                'full_name': 'N BAHULI NAIDU',
                'email': 'n.naidu.ug24@nsut.ac.in',
                'internship_domain': 'ARTIFICIAL INTELLIGENCE & MACHINE LEARNING',
                'internship_duration': '3 Months',
                'assessment_score': 95.0,
                'passed': True,
                'offer_issued': False,
                'offer_status': 'EMAIL_FAILED',
                'email_status': 'FAILED',
            },
        }
        with patch('app.services.assessment_client.requests.post', return_value=self._mock_resp(502, fail_body)):
            r_fail = self.client.post(
                '/admin/api/assessment-candidates/AM-APP-000625/send-offer',
                json={'confirm_approval': True},
            )
            self.assertEqual(r_fail.status_code, 502)
            self.assertFalse(r_fail.get_json()['candidate']['offer_issued'])
            self.assertFalse(r_fail.get_json()['candidate']['can_issue'])

        # 200 OK -> refreshes candidate so Issue Credentials is now unlocked
        ok_body = {
            'success': True,
            'offer_issued': True,
            'offer_letter_number': 'AM-OFFER-2026-000015',
            'offer_status': 'EMAIL_SENT',
            'email_status': 'ACCEPTED',
            'message': 'Offer letter AM-OFFER-2026-000015 generated, approved, and sent.',
            'candidate': {
                'candidate_id': 'AM-APP-000625',
                'application_id': 'AM-APP-000625',
                'full_name': 'N BAHULI NAIDU',
                'email': 'n.naidu.ug24@nsut.ac.in',
                'internship_domain': 'ARTIFICIAL INTELLIGENCE & MACHINE LEARNING',
                'internship_role': 'AI/ML Intern',
                'internship_duration': '3 Months',
                'assessment_score': 95.0,
                'passed': True,
                'offer_issued': True,
                'offer_status': 'EMAIL_SENT',
                'email_status': 'ACCEPTED',
                'offer_letter_number': 'AM-OFFER-2026-000015',
            },
        }
        with patch('app.services.assessment_client.requests.post', return_value=self._mock_resp(200, ok_body)) as mock_post:
            r_ok = self.client.post(
                '/admin/api/assessment-candidates/AM-APP-000625/send-offer',
                json={'confirm_approval': True, 'joining_date': '2026-12-28'},
            )
            self.assertEqual(r_ok.status_code, 200)
            body_ok = r_ok.get_json()
            self.assertTrue(body_ok['success'])
            self.assertTrue(body_ok['candidate']['offer_issued'])
            self.assertTrue(body_ok['candidate']['can_issue'])
            self.assertFalse(body_ok['candidate']['offer_pending_lock'])
            called_headers = mock_post.call_args.kwargs['headers']
            self.assertIn('X-Sync-Timestamp', called_headers)
            self.assertIn('X-Sync-Signature', called_headers)

    def test_05_official_onboarding_email_logo_table_and_normalization(self):
        """
        Verify official logo header on white background, no hyphenated plain-text details,
        aligned two-column presentation table, normalized 1 Month / 3 Months duration,
        authoritative role resolution, CTA button, footer, and Template preview route.
        """
        from app.services.onboarding_email_service import OnboardingEmailService

        with self.app.app_context():
            subj, txt, html_body = OnboardingEmailService.build_onboarding_email(
                candidate_name='N Bahuli Naidu',
                offered_role='Internship',
                department='ARTIFICIAL INTELLIGENCE & MACHINE LEARNING',
                internship_duration='3_months',
                candidate_id='AM-APP-000625',
                employee_id='AM-INT-0009',
                user_id='AIM20260007',
                username='n.naidu.ug24@nsut.ac.in',
                activation_url='https://intern.antimatrix.co.in/activate/sample-token-xyz',
            )
            self.assertIn('Welcome to Anti-Matrix', subj)
            self.assertIn('https://intern.antimatrix.co.in/static/img/official_logo.png', html_body)
            self.assertIn('alt="Anti-Matrix Official Logo"', html_body)
            self.assertIn('background-color:#ffffff', html_body)
            self.assertIn('INTERNSHIP PORTAL ONBOARDING', html_body)
            self.assertIn('Activate My Account', html_body)
            self.assertIn('48 hours', html_body)
            self.assertIn('Anti-Matrix Internship Team', html_body)
            self.assertIn('info@antimatrix.co.in', html_body)
            self.assertIn('https://antimatrix.co.in', html_body)
            self.assertIn('3 Months', html_body)
            self.assertIn('AI &amp; ML Intern', html_body)
            self.assertIn('width="42%"', html_body)
            self.assertIn('width="58%"', html_body)
            # Hyphen-prefixed list must NOT appear
            self.assertNotIn('- Candidate Name:', html_body)
            self.assertNotIn('- Candidate Name:', txt)
            self.assertNotIn('- Login User ID:', txt)

            _, _, html_1m = OnboardingEmailService.build_onboarding_email(
                candidate_name='PRAVEEN',
                offered_role='Internship',
                department='DATA ANALYTICS',
                internship_duration='1_month',
                candidate_id='AM-APP-000601',
                employee_id='AM-INT-0003',
                user_id='AIM20260001',
                activation_url='https://intern.antimatrix.co.in/activate/tok1m',
            )
            self.assertIn('1 Month', html_1m)
            self.assertIn('Data Analytics Intern', html_1m)

        # Admin Templates page preview renders updated official design cleanly
        self._login_admin()
        t_resp = self.client.get('/admin/templates')
        self.assertEqual(t_resp.status_code, 200)
        t_html = t_resp.data.decode('utf-8')
        self.assertIn('official_logo.png', t_html)
        self.assertIn('Activate My Account', t_html)
