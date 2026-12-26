import json
import re
import unittest
from datetime import datetime

from app import create_app
from app.extensions import db
from app.models import Internship, Payment, Student
from app.seed import seed_initial_data
from app.services.document_service import DocumentService
from tests.test_config import TestConfig


class DocumentsCorporateUITestCase(unittest.TestCase):
    """Tests for the redesigned Corporate Document Centre (/documents)."""

    def setUp(self):
        self.app = create_app(TestConfig)
        self.app.config.update({
            'WTF_CSRF_ENABLED': False,
            'USE_EXTERNAL_PAYMENT_HANDOFF': False,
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

    def _login(self, uid):
        return self.client.post('/login', data={
            'employee_id': uid,
            'password': 'Student@2026Password!'
        }, follow_redirects=True)

    def test_unauthenticated_redirect(self):
        resp = self.client.get('/documents', follow_redirects=False)
        self.assertEqual(resp.status_code, 302)
        self.assertIn('/login', resp.location)

    def test_locked_in_progress_states_1m_and_3m(self):
        # 1-Month student (in progress)
        self._login('AM-INT-2026-001')
        resp1 = self.client.get('/documents')
        self.assertEqual(resp1.status_code, 200)
        html1 = resp1.get_data(as_text=True)

        self.assertIn('Internship Credentials & Documents', html1)
        self.assertIn('Access your official internship certificates, employment credentials, offer letters and joining documents.', html1)
        self.assertIn('Completion Verification Pending', html1)
        self.assertIn('Not Eligible', html1)
        self.assertIn('Locked', html1)
        # No old oval status-badge pills
        self.assertNotIn('class="status-badge', html1)
        # Real student record embedded in JSON payload
        m = re.search(r'<script id="docRecordPayload" type="application/json">\s*(.*?)\s*</script>', html1, re.DOTALL)
        self.assertIsNotNone(m)
        payload = json.loads(m.group(1))
        joined_text = json.dumps(payload)
        self.assertIn('AM-INT-2026-001', joined_text)
        self.assertIn('Praveen', joined_text)

        # Download blocked while locked
        self.assertEqual(self.client.get('/documents/download/certificate').status_code, 403)

    def test_eligible_unpaid_shows_exact_fee_and_blocks_download(self):
        with self.app.app_context():
            student = Student.query.filter_by(student_uid='AM-INT-2026-001').first()
            intern = student.active_internship
            for m in intern.assignments.first().weekly_milestones:
                m.status = 'COMPLETED'
            intern.update_progress()
            intern.admin_approval_status = 'APPROVED'
            intern.status = 'COMPLETED'
            db.session.commit()
            expected_fee = f"{intern.completion_fee_breakdown['total_amount']:.2f}"

        self._login('AM-INT-2026-001')
        resp = self.client.get('/documents')
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        self.assertIn('Pending Payment', html)
        self.assertIn(expected_fee, html)
        self.assertIn('/payment/claim-certificate', html)
        self.assertNotIn('Issued</span>', html)
        self.assertEqual(self.client.get('/documents/download/certificate').status_code, 403)

    def test_paid_and_issued_3m_unlocks_both_with_qr_verification(self):
        with self.app.app_context():
            student = Student.query.filter_by(student_uid='AM-INT-2026-002').first()
            intern = student.active_internship
            for m in intern.assignments.first().weekly_milestones:
                m.status = 'COMPLETED'
            intern.update_progress()
            intern.admin_approval_status = 'APPROVED'
            intern.status = 'COMPLETED'
            p = Payment(
                student_id=student.id,
                internship_id=intern.id,
                order_id='DOC_UI_3M_PAID',
                cashfree_order_id='DOC_UI_3M_PAID',
                transaction_id='CF_UI_3M',
                cf_payment_id='CF_UI_3M',
                amount=588.82,
                status='PAID',
                payment_status='paid',
                paid_at=datetime.utcnow()
            )
            db.session.add(p)
            db.session.flush()
            DocumentService.issue_all_eligible_documents(intern, student)
            db.session.commit()
            cert_no = intern.verification.certificate_no

        self._login('AM-INT-2026-002')
        resp = self.client.get('/documents')
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)

        self.assertIn('Payment Verified', html)
        self.assertIn('Issued</span>', html)
        self.assertIn(cert_no, html)
        self.assertIn(f'/verify/{cert_no}', html)
        self.assertIn('Download Certificate (PDF)', html)
        self.assertIn('Download Experience Letter (PDF)', html)

        # Verify PDF downloads & public QR verification endpoint work
        cert_pdf = self.client.get('/documents/download/certificate')
        self.assertEqual(cert_pdf.status_code, 200)
        self.assertEqual(cert_pdf.mimetype, 'application/pdf')

        exp_pdf = self.client.get('/documents/download/experience_letter')
        self.assertEqual(exp_pdf.status_code, 200)
        self.assertEqual(exp_pdf.mimetype, 'application/pdf')

        verify_resp = self.client.get(f'/verify/{cert_no}')
        self.assertEqual(verify_resp.status_code, 200)
        self.assertIn(cert_no.encode('utf-8'), verify_resp.data)


if __name__ == '__main__':
    unittest.main()
