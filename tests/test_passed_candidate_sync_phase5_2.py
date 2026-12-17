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
            'Last Sync',
        ):
            self.assertIn(expected, html)
