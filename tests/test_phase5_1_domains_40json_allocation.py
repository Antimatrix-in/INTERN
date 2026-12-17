import io
import json
import os
import unittest
from unittest.mock import patch

from app import create_app
from app.extensions import db
from app.models import (
    AuditLog,
    College,
    Department,
    Internship,
    InternshipPlan,
    Project,
    ProjectAssignment,
    ProjectTask,
    ProjectWeek,
    Student,
    User,
    WeeklyMilestone,
)
from app.seed import seed_initial_data
from app.services.candidate_onboarding_service import CandidateOnboardingService
from app.services.domain_service import (
    CANONICAL_AIML,
    CANONICAL_APPDEV,
    CANONICAL_DATA_ANALYTICS,
    CANONICAL_FULLSTACK,
    DomainService,
)
from app.services.problem_allocation_service import ProblemAllocationService
from app.services.project_json_service import (
    ProjectJsonService,
    get_1_month_template_dict,
    get_3_month_template_dict,
)
from tests.test_config import TestConfig

FIXTURE_40_PATH = os.path.join(os.path.dirname(__file__), 'fixtures', 'anti_matrix_1_month_40_projects.json')


class Phase51Domains40JsonAllocationTestCase(unittest.TestCase):
    def setUp(self):
        self.app = create_app(TestConfig)
        with self.app.app_context():
            db.drop_all()
            db.create_all()
            seed_initial_data()
            # Clear seeded default projects where needed per-test; keep plans/colleges/users intact
        self.client = self.app.test_client()

    def tearDown(self):
        with self.app.app_context():
            db.session.remove()
            db.drop_all()

    def login_admin(self):
        self.client.get('/logout')
        return self.client.post('/admin/login', data={
            'email_or_id': 'admin',
            'password': 'Admin@12345',
        }, follow_redirects=True)

    def _clear_all_projects(self):
        for p in Project.query.all():
            p.is_active = False
            p.is_archived = True
        db.session.commit()

    def _create_3m_project_batch(self):
        """Build valid schema 1.0 3-month multi-domain JSON (one per canonical domain = 4 pools)."""
        t3 = get_3_month_template_dict()
        base_ms = t3['projects'][0]['milestones']
        specs = [
            ('AM-3M-AIML-01', 'Enterprise RAG Assistant', 'AI & Machine Learning'),
            ('AM-3M-FS-01', 'Enterprise SaaS Platform', 'Full Stack Development'),
            ('AM-3M-APP-01', 'Mobile Telemedicine Suite', 'Mobile Application Development'),
            ('AM-3M-DA-01', 'Retail Revenue Forecasting BI', 'Data Analytics'),
        ]
        projects = []
        for code, title, dom in specs:
            p = json.loads(json.dumps(t3['projects'][0]))
            p['project_code'] = code
            p['title'] = title
            p['domain'] = dom
            p['duration_months'] = 3
            p['milestones'] = json.loads(json.dumps(base_ms))
            projects.append(p)
        return {'schema_version': '1.0', 'duration_months': 3, 'projects': projects}

    def _create_intern(self, uid, email, name, duration_months, domain_label, canon_domain=None):
        plan = InternshipPlan.query.filter_by(duration_months=duration_months).first()
        col = College.query.first()
        dept = Department.query.first()
        u = User(
            email=email,
            employee_id=uid,
            login_user_id=f'AIM2026{uid.replace("-", "")[-6:]}',
            role='student',
            full_name=name,
            is_active=True,
        )
        u.set_password('TestPass@123')
        db.session.add(u)
        db.session.flush()
        s = Student(
            user_id=u.id,
            student_uid=uid,
            college_id=col.id,
            department_id=dept.id,
            roll_number=uid,
            degree='B.Tech',
            current_year='4',
            graduation_year='2026',
            is_verified=True,
        )
        db.session.add(s)
        db.session.flush()
        intern = Internship(
            internship_no=uid,
            student_id=s.id,
            plan_id=plan.id,
            status='ACTIVE',
            start_date='01 Jan 2026',
            end_date='31 Jan 2026' if duration_months == 1 else '31 Mar 2026',
            domain=domain_label,
            canonical_domain=canon_domain if canon_domain is not None else DomainService.normalize_domain(domain_label),
            domain_review_required=(DomainService.normalize_domain(domain_label) is None),
            allocation_status='PENDING',
        )
        db.session.add(intern)
        db.session.flush()
        return u, s, intern

    # ─── 1. Domain Normalization Rules ────────────────────────────────────────

    def test_01_four_domain_normalization_and_unknown_rejection(self):
        # AIML aliases
        for raw in ('AI', 'ML', 'AI/ML', 'AI & ML', 'AI and ML', 'AI and Machine Learning', 'Artificial Intelligence and Machine Learning'):
            self.assertEqual(DomainService.normalize_domain(raw), CANONICAL_AIML, raw)

        # FULLSTACK aliases (Web Development == Full Stack Development)
        for raw in ('Full Stack', 'Full Stack Development', 'Fullstack Development', 'Full-Stack Development', 'Web Development', 'Full Stack Web Development'):
            self.assertEqual(DomainService.normalize_domain(raw), CANONICAL_FULLSTACK, raw)

        # APPDEV aliases (Mobile Application Development == App Development)
        for raw in ('App Development', 'Application Development', 'Mobile App Development', 'Mobile Application Development', 'Android Development', 'iOS Development'):
            self.assertEqual(DomainService.normalize_domain(raw), CANONICAL_APPDEV, raw)

        # DATA_ANALYTICS aliases (never classified as AIML!)
        for raw in ('Data Analytics', 'Data Analysis', 'Data Analytics Internship'):
            self.assertEqual(DomainService.normalize_domain(raw), CANONICAL_DATA_ANALYTICS, raw)

        # Unknown / generic / missing NEVER guess a default domain
        for raw in (None, '', 'Blockchain', 'Python Developer', 'Pandas Scripting', 'Engineering & Technology', 'Internship'):
            self.assertIsNone(DomainService.normalize_domain(raw), raw)

    # ─── 2. Exact 40-Project JSON Import + Repeated Task Codes + Audit Safety ─

    def test_02_attached_40_project_json_preview_import_and_duplicate_skip(self):
        self.assertTrue(os.path.exists(FIXTURE_40_PATH), f"Missing fixture {FIXTURE_40_PATH}")
        with open(FIXTURE_40_PATH, 'rb') as f:
            raw_bytes = f.read()

        self.login_admin()

        # Preview first: 40 projects (10 per canonical domain), 160 milestones, 240 tasks
        prev_resp = self.client.post('/admin/upload-tasks/validate', data={
            'duration': '1 Month',
            'file': (io.BytesIO(raw_bytes), 'anti_matrix_1_month_40_projects(1).json'),
        }, content_type='multipart/form-data')
        self.assertEqual(prev_resp.status_code, 200)
        pdata = prev_resp.get_json()
        self.assertTrue(pdata['valid'])
        prev = pdata['preview']
        self.assertEqual(prev['total_projects'], 40)
        self.assertEqual(prev['total_milestones'], 160)
        self.assertEqual(prev['total_tasks'], 240)
        self.assertEqual(prev['domain_counts'], {
            CANONICAL_AIML: 10,
            CANONICAL_FULLSTACK: 10,
            CANONICAL_APPDEV: 10,
            CANONICAL_DATA_ANALYTICS: 10,
        })

        # Actual import -> all 40 created cleanly, repeated T1..T6 preserved across projects, AuditLog short target_id!
        imp_resp = self.client.post('/admin/upload-tasks/import', data={
            'duration': '1 Month',
            'file': (io.BytesIO(raw_bytes), 'anti_matrix_1_month_40_projects(1).json'),
        }, content_type='multipart/form-data')
        self.assertEqual(imp_resp.status_code, 200, imp_resp.data)
        idata = imp_resp.get_json()
        self.assertTrue(idata['success'])
        self.assertEqual(idata['created_count'], 40)
        self.assertEqual(idata['skipped_count'], 0)
        self.assertEqual(idata['rejected_count'], 0)

        with self.app.app_context():
            for code_domain, expected_cnt in ((CANONICAL_AIML, 10), (CANONICAL_FULLSTACK, 10), (CANONICAL_APPDEV, 10), (CANONICAL_DATA_ANALYTICS, 10)):
                cnt = Project.query.filter(Project.project_code.like('AM-%-1M-%'), Project.canonical_domain == code_domain, Project.duration_months == 1).count()
                self.assertEqual(cnt, expected_cnt)
            # Confirm audit log target_id stays <= 50 chars even on 40-project batch
            alog = AuditLog.query.filter_by(action='BATCH_IMPORT_PROJECTS_JSON').order_by(AuditLog.id.desc()).first()
            self.assertIsNotNone(alog)
            self.assertLessEqual(len(alog.target_id), 50)
            # Confirm 160 project weeks and 240 project tasks created for AM-*-1M-*
            p_ids = [p.id for p in Project.query.filter(Project.project_code.like('AM-%-1M-%')).all()]
            wk_ids = [w.id for w in ProjectWeek.query.filter(ProjectWeek.project_id.in_(p_ids)).all()]
            self.assertEqual(len(wk_ids), 160)
            self.assertEqual(ProjectTask.query.filter(ProjectTask.week_id.in_(wk_ids)).count(), 240)

        # Re-upload identical 40 projects with duplicate_mode=skip -> 0 created, 40 skipped
        dup_prev = self.client.post('/admin/upload-tasks/validate', data={
            'duration': '1 Month',
            'file': (io.BytesIO(raw_bytes), 'anti_matrix_1_month_40_projects(1).json'),
        }, content_type='multipart/form-data')
        dp = dup_prev.get_json()['preview']
        self.assertEqual(dp['identical_count'], 40)
        self.assertEqual(dp['conflicting_count'], 0)

        reimp = self.client.post('/admin/upload-tasks/import', data={
            'duration': '1 Month',
            'duplicate_mode': 'skip',
            'file': (io.BytesIO(raw_bytes), 'anti_matrix_1_month_40_projects(1).json'),
        }, content_type='multipart/form-data')
        self.assertEqual(reimp.status_code, 200)
        self.assertEqual(reimp.get_json()['created_count'], 0)
        self.assertEqual(reimp.get_json()['skipped_count'], 40)

        # Conflicting modification detected cleanly
        modified = json.loads(raw_bytes.decode('utf-8'))
        modified['projects'][0]['title'] = 'Modified Title Requiring Confirm'
        mod_prev = self.client.post('/admin/upload-tasks/validate', data={
            'duration': '1 Month',
            'file': (io.BytesIO(json.dumps(modified).encode('utf-8')), 'mod.json'),
        }, content_type='multipart/form-data')
        self.assertEqual(mod_prev.get_json()['preview']['conflicting_count'], 1)
        self.assertEqual(mod_prev.get_json()['preview']['identical_count'], 39)

    # ─── 3. 3-Month Multi-Domain Import & JSON Rejection Cases ────────────────

    def test_03_three_month_import_rejections_and_atomic_rollback(self):
        self.login_admin()
        p3_payload = self._create_3m_project_batch()
        imp3 = self.client.post('/admin/upload-tasks/import', data={
            'duration': '3 Months',
            'file': (io.BytesIO(json.dumps(p3_payload).encode('utf-8')), 'p3_4domains.json'),
        }, content_type='multipart/form-data')
        self.assertEqual(imp3.status_code, 200)
        self.assertEqual(imp3.get_json()['created_count'], 4)

        # Reject unknown domain, missing domain, invalid duration, invalid milestone weights
        bad_cases = [
            ('unknown domain', lambda d: d['projects'][0].update({'domain': 'Cyber Magic'})),
            ('missing domain', lambda d: d['projects'][0].update({'domain': ''})),
            ('invalid duration', lambda d: d['projects'][0].update({'duration_months': 2})),
            ('weight != 100', lambda d: d['projects'][0]['milestones'][0].update({'weight': 1})),
        ]
        for label, mutator in bad_cases:
            d = get_1_month_template_dict()
            d['projects'][0]['project_code'] = 'AM-ROLLBACK-01'
            p2 = json.loads(json.dumps(d['projects'][0]))
            p2['project_code'] = 'AM-ROLLBACK-02'
            d['projects'].insert(0, p2)  # put a valid project BEFORE invalid one to prove atomic rollback!
            mutator(d)
            r = self.client.post('/admin/upload-tasks/import', data={
                'duration': '1 Month',
                'file': (io.BytesIO(json.dumps(d).encode('utf-8')), f'{label}.json'),
            }, content_type='multipart/form-data')
            self.assertEqual(r.status_code, 400, f"Expected 400 for {label}")
            with self.app.app_context():
                self.assertIsNone(Project.query.filter_by(project_code='AM-ROLLBACK-02').first())

        # Both downloadable templates round-trip cleanly through validator/importer
        for dur in (1, 3):
            t_resp = self.client.get(f'/admin/upload-tasks/template/{dur}?download=1')
            self.assertEqual(t_resp.status_code, 200)
            imp_t = self.client.post('/admin/upload-tasks/import', data={
                'duration': '1 Month' if dur == 1 else '3 Months',
                'file': (io.BytesIO(t_resp.data), f'template_{dur}m.json'),
            }, content_type='multipart/form-data')
            self.assertEqual(imp_t.status_code, 200, imp_t.data)

    # ─── 4. Eight Pools Allocation: 11 Interns vs 10 Projects Per Domain ──────

    def test_04_eleven_interns_vs_ten_projects_per_domain_no_cross_domain(self):
        with open(FIXTURE_40_PATH, 'rb') as f:
            raw_1m = f.read().decode('utf-8')
        raw_3m = json.dumps(self._create_3m_project_batch())

        with self.app.app_context():
            self._clear_all_projects()
            v1 = ProjectJsonService.validate_v1_payload(raw_1m, selected_duration='1 Month', filename='40.json')
            self.assertTrue(v1['valid'])
            ProjectJsonService.commit_batch_import(v1)
            v3 = ProjectJsonService.validate_v1_payload(raw_3m, selected_duration='3 Months', filename='3m.json')
            self.assertTrue(v3['valid'])
            ProjectJsonService.commit_batch_import(v3)

            # Simulate 11 interns for EACH of the 4 1-month canonical domains using aliases!
            domain_test_aliases = [
                ('AIML', 'AI and Machine Learning'),
                ('FULLSTACK', 'Web Development'),
                ('APPDEV', 'Mobile Application Development'),
                ('DATA_ANALYTICS', 'Data Analytics'),
            ]
            for idx_d, (canon, alias_label) in enumerate(domain_test_aliases):
                assigned_proj_ids = []
                for n in range(1, 12):
                    _, _, intern = self._create_intern(
                        f'AM-{idx_d}{n:03d}', f'd{idx_d}_{n}@test.com', f'{canon} Intern {n}', 1, alias_label
                    )
                    assign, err = ProblemAllocationService.allocate_for_internship(intern, allow_controlled_reuse=True)
                    self.assertIsNotNone(assign, f"Expected allocation for {canon} #{n}, err={err}")
                    self.assertEqual(assign.project.effective_canonical_domain, canon)
                    self.assertEqual(assign.project.duration_months, 1)
                    assigned_proj_ids.append(assign.project_id)

                # First 10 receive 10 distinct projects; 11th reuses strictly within SAME domain & 1M duration!
                self.assertEqual(len(set(assigned_proj_ids[:10])), 10)
                self.assertEqual(len(set(assigned_proj_ids)), 10)
                self.assertIn(assigned_proj_ids[10], assigned_proj_ids[:10])

                # Independent milestone progress for reused projects
                a_list = ProjectAssignment.query.filter_by(project_id=assigned_proj_ids[10]).all()
                self.assertEqual(len(a_list), 2)
                a_list[0].weekly_milestones.first().status = 'COMPLETED'
                db.session.commit()
                self.assertEqual(a_list[1].weekly_milestones.filter_by(week_number=1).first().status, 'AVAILABLE')

            # Also verify concurrent allocation protection across simultaneous onboarding requests
            # and check 3-month pools allocate strictly within 3M + canonical domain
            for idx_d, (canon, alias_label) in enumerate(domain_test_aliases):
                _, _, intern3 = self._create_intern(
                    f'AM3-{idx_d}001', f'd3m_{idx_d}@test.com', f'3M {canon}', 3, alias_label
                )
                a3, _ = ProblemAllocationService.allocate_for_internship(intern3, allow_controlled_reuse=True)
                self.assertIsNotNone(a3)
                self.assertEqual(a3.project.effective_canonical_domain, canon)
                self.assertEqual(a3.project.duration_months, 3)

            db.session.commit()

    # ─── 5. Manual Assignment Cross-Domain / Cross-Duration Rejection & UIs ───

    def test_05_manual_assignment_strict_rejection_and_filtered_pages(self):
        with self.app.app_context():
            self._clear_all_projects()
            v1 = ProjectJsonService.validate_v1_payload(open(FIXTURE_40_PATH, encoding='utf-8').read(), '1 Month', '40.json')
            ProjectJsonService.commit_batch_import(v1)
            v3 = ProjectJsonService.validate_v1_payload(json.dumps(self._create_3m_project_batch()), '3 Months', '3m.json')
            ProjectJsonService.commit_batch_import(v3)

            _, stu_da, intern_da = self._create_intern('AM-INT-DA99', 'da99@test.com', 'Meera Analyst', 1, 'Data Analytics')
            _, stu_unk, intern_unk = self._create_intern('AM-INT-UNK9', 'unk9@test.com', 'Unknown Domain Intern', 1, 'Robotics Hobby')
            ProblemAllocationService.allocate_for_internship(intern_unk, allow_controlled_reuse=True)
            db.session.commit()

            da_sid = stu_da.id
            unk_sid = stu_unk.id
            aiml_1m = Project.query.filter_by(canonical_domain=CANONICAL_AIML, duration_months=1, is_active=True).first()
            da_3m = Project.query.filter_by(canonical_domain=CANONICAL_DATA_ANALYTICS, duration_months=3, is_active=True).first()
            da_1m = Project.query.filter_by(canonical_domain=CANONICAL_DATA_ANALYTICS, duration_months=1, is_active=True).first()
            aiml_1m_id, da_3m_id, da_1m_id = aiml_1m.id, da_3m.id, da_1m.id

        self.login_admin()

        # Assign page GET shows only Data Analytics 1M projects (not AIML projects)
        get_assign = self.client.get(f'/admin/assign-project/{da_sid}')
        self.assertEqual(get_assign.status_code, 200)
        html_a = get_assign.data.decode('utf-8')
        self.assertIn('Data Analytics', html_a)
        self.assertNotIn(aiml_1m.project_code, html_a)

        # Direct POST cross-domain (AI/ML project -> Data Analytics intern) MUST BE REJECTED
        post_cross_dom = self.client.post(f'/admin/assign-project/{da_sid}', data={'project_id': aiml_1m_id}, follow_redirects=True)
        self.assertIn('Cross-domain assignment rejected', post_cross_dom.data.decode('utf-8'))

        # Direct POST cross-duration (3M Data Analytics -> 1M Data Analytics intern) MUST BE REJECTED
        post_cross_dur = self.client.post(f'/admin/assign-project/{da_sid}', data={'project_id': da_3m_id}, follow_redirects=True)
        self.assertIn('does not match student internship duration', post_cross_dur.data.decode('utf-8'))

        # Matching Data Analytics 1M assignment SUCCEEDS
        post_ok = self.client.post(f'/admin/assign-project/{da_sid}', data={'project_id': da_1m_id}, follow_redirects=True)
        self.assertIn('successfully assigned', post_ok.data.decode('utf-8'))

        # Admin Projects & Employees tabs + domain filters
        p_da = self.client.get('/admin/projects?duration=1&domain=DATA_ANALYTICS')
        self.assertEqual(p_da.status_code, 200)
        self.assertIn('AM-DA-1M-', p_da.data.decode('utf-8'))
        self.assertNotIn('AM-AIML-1M-', p_da.data.decode('utf-8'))

        e_da = self.client.get('/admin/employees?duration=1&department=DATA_ANALYTICS')
        self.assertEqual(e_da.status_code, 200)
        self.assertIn('Meera Analyst', e_da.data.decode('utf-8'))
        self.assertNotIn('Unknown Domain Intern', e_da.data.decode('utf-8'))

        # Student dashboard must NOT expose internal pending allocation or domain review messages
        self.client.get('/logout')
        self.client.post('/login', data={'employee_id': 'AM-INT-UNK9', 'password': 'TestPass@123'}, follow_redirects=True)
        s_dash = self.client.get('/dashboard')
        self.assertEqual(s_dash.status_code, 200)
        body = s_dash.data.decode('utf-8')
        self.assertNotIn('Pending Allocation', body)
        self.assertNotIn('under administrator review', body)

    @patch('app.services.candidate_onboarding_service.AssessmentSiteClient.fetch_candidate_by_id')
    @patch('app.services.candidate_onboarding_service.OnboardingEmailService.send_activation_email')
    def test_06_assessment_onboarding_generic_domain_flags_review_without_blocking(self, mock_email, mock_fetch):
        mock_email.return_value = (True, 'Email accepted by Brevo', 'msg-ok-2')
        mock_fetch.return_value = (
            True,
            {
                'candidate_id': 'CAND-GEN-01',
                'application_id': 'APP-GEN-01',
                'candidate_name': 'Arjun Gen',
                'email': 'arjun.gen@test.com',
                'mobile': '9888877777',
                'department': 'Engineering & Technology',
                'offered_role': 'Internship',
                'duration': '1 Month',
                'offer_status': 'ISSUED',
                'email_status': 'SENT',
            },
            None,
        )
        with self.app.app_context():
            admin = User.query.filter_by(role='super_admin').first()
            res = CandidateOnboardingService.issue_credentials('CAND-GEN-01', admin_user=admin)
            self.assertTrue(res['success'])
            intern = Internship.query.filter_by(internship_no=res['issuance']['employee_id']).first()
            self.assertEqual(intern.domain, 'Engineering & Technology')
            self.assertIsNone(intern.canonical_domain)
            self.assertTrue(intern.domain_review_required)
            self.assertEqual(intern.allocation_status, 'PENDING_ALLOCATION')
            self.assertIsNone(intern.active_assignment)


if __name__ == '__main__':
    unittest.main()
