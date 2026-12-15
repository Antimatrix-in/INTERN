import io
import json
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

from app import create_app
from app.extensions import db
from app.models import (
    Application,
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
    WeeklySubmission,
    WeeklyTask,
)
from app.seed import seed_initial_data
from app.services.candidate_onboarding_service import CandidateOnboardingService
from app.services.problem_allocation_service import ProblemAllocationService
from app.services.project_json_service import (
    ProjectJsonService,
    get_1_month_template_dict,
    get_3_month_template_dict,
)
from tests.test_config import TestConfig


class Phase5ManagementAllocationJsonTestCase(unittest.TestCase):
    def setUp(self):
        self.app = create_app(TestConfig)
        with self.app.app_context():
            db.drop_all()
            db.create_all()
            seed_initial_data()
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

    def _create_project(self, code, title, domain='AI/ML', duration_months=1, difficulty='Intermediate'):
        weeks = 4 if duration_months == 1 else 12
        proj = Project(
            project_code=code,
            title=title,
            domain=domain,
            description=f'Description for {title}',
            problem_statement=f'Problem statement for {title}',
            expected_outcome='Deliver working solution',
            objectives_json=json.dumps(['Objective 1', 'Objective 2']),
            tech_stack_json=json.dumps(['Python', 'Flask']),
            prerequisites_json=json.dumps(['Python Basics']),
            expected_deliverables_json=json.dumps(['Source Code', 'Demo']),
            duration_weeks=weeks,
            duration_months=duration_months,
            difficulty=difficulty,
            is_active=True,
            is_archived=False,
            version=1,
        )
        db.session.add(proj)
        db.session.flush()
        for w in range(1, weeks + 1):
            pw = ProjectWeek(
                project_id=proj.id,
                week_number=w,
                title=f'Milestone {w}',
                description=f'Milestone {w} description',
                objective=f'Week {w} objective',
                start_week=w,
                end_week=w,
                weight=25 if weeks == 4 else (9 if w <= 4 else 8),
            )
            db.session.add(pw)
            db.session.flush()
            pt = ProjectTask(
                week_id=pw.id,
                task_code=f'T{w}',
                title=f'Task {w} for {code}',
                description=f'Complete task {w}',
                estimated_hours=6,
                deliverables_json=json.dumps([f'Deliverable {w}']),
                priority='Medium',
                order_num=w,
            )
            db.session.add(pt)
        db.session.flush()
        return proj

    def _create_employee(self, uid, aim_id, name, email, duration_months=1, domain='AI/ML', assign_project=None):
        plan = InternshipPlan.query.filter_by(duration_months=duration_months).first()
        col = College.query.first()
        dept = Department.query.first()
        u = User(
            email=email,
            employee_id=uid,
            login_user_id=aim_id,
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
            current_year='Final Year',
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
            progress_percent=0,
            domain=domain,
            allocation_status='PENDING',
        )
        db.session.add(intern)
        db.session.flush()

        if assign_project is not None:
            ProblemAllocationService.assign_problem_to_internship(intern, assign_project)
        db.session.flush()
        return u, s, intern

    # ─── 1. Dashboard & Employee Directory Tests ──────────────────────────────

    def test_01_admin_dashboard_has_employees_and_projects_buttons(self):
        self.login_admin()
        resp = self.client.get('/admin/dashboard')
        self.assertEqual(resp.status_code, 200)
        html = resp.data.decode('utf-8')
        self.assertIn('/admin/employees', html)
        self.assertIn('/admin/projects', html)
        self.assertIn('Employees', html)
        self.assertIn('Projects', html)
        self.assertIn('Create Employee', html)
        self.assertIn('Upload Tasks', html)

    def test_02_employee_management_segregation_excludes_staff_and_accurate_progress(self):
        with self.app.app_context():
            # Ensure a mentor/admin is never listed or counted as an intern employee
            p1 = self._create_project('AM-1M-TST-01', 'Churn Model', domain='AI/ML', duration_months=1)
            p3 = self._create_project('AM-3M-TST-01', 'Cloud Platform', domain='Web Development', duration_months=3)
            _, s1, i1 = self._create_employee('AM-INT-9001', 'AIM20269001', 'Riya AI Intern', 'riya9001@test.com', 1, 'AI/ML', p1)
            _, s3, i3 = self._create_employee('AM-INT-9002', 'AIM20269002', 'Kabir Web Intern', 'kabir9002@test.com', 3, 'Web Development', p3)
            # Also verify an employee-linked mentor/admin account is excluded cleanly
            m_user = User(email='staffexcl@test.com', employee_id='AM-MTR-EXCL', role='mentor', full_name='Excluded Mentor Row', is_active=True)
            m_user.set_password('Pass@123')
            db.session.add(m_user)
            db.session.flush()
            col = College.query.first()
            dept = Department.query.first()
            m_stu = Student(user_id=m_user.id, student_uid='AM-MTR-EXCL', college_id=col.id, department_id=dept.id, roll_number='M1', degree='BE', current_year='4', graduation_year='2025')
            db.session.add(m_stu)
            db.session.flush()
            db.session.add(Internship(internship_no='AM-MTR-EXCL', student_id=m_stu.id, plan_id=i1.plan_id, status='ACTIVE', start_date='01 Jan', end_date='31 Jan'))

            # Complete 2/4 milestones on i1 cleanly (50%), leave 1 as UNDER_REVIEW (must NOT count!)
            ms = i1.active_assignment.weekly_milestones.order_by(WeeklyMilestone.week_number.asc()).all()
            ms[0].status = 'COMPLETED'
            ms[1].status = 'APPROVED'
            ms[2].status = 'UNDER_REVIEW'
            db.session.commit()

        self.login_admin()
        # 1-Month tab includes Riya, excludes Kabir & admin/mentor account rows
        r1 = self.client.get('/admin/employees?duration=1')
        self.assertEqual(r1.status_code, 200)
        h1 = r1.data.decode('utf-8')
        self.assertIn('Riya AI Intern', h1)
        self.assertIn('AIM20269001', h1)
        self.assertIn('2 / 4 Milestones', h1)
        self.assertIn('50%', h1)
        self.assertNotIn('Kabir Web Intern', h1)
        self.assertNotIn('Excluded Mentor Row', h1)

        # 3-Month tab includes Kabir, excludes Riya
        r3 = self.client.get('/admin/employees?duration=3')
        h3 = r3.data.decode('utf-8')
        self.assertIn('Kabir Web Intern', h3)
        self.assertIn('AIM20269002', h3)
        self.assertNotIn('Riya AI Intern', h3)

        # Search by AIM User ID
        rs = self.client.get('/admin/employees?q=AIM20269002')
        self.assertIn('Kabir Web Intern', rs.data.decode('utf-8'))
        self.assertNotIn('Riya AI Intern', rs.data.decode('utf-8'))

    def test_03_legacy_missing_duration_flagged_and_safe_reassignment_workflow(self):
        with self.app.app_context():
            bad_plan = InternshipPlan(
                plan_code='LEGACY_UNKNOWN',
                title='Legacy Plan',
                duration_months=6,
                fee=1.0,
                description='Legacy 6M plan',
                features_json='[]',
                is_active=True,
            )
            db.session.add(bad_plan)
            db.session.flush()
            u_leg = User(email='legacy@test.com', employee_id='AM-INT-LEG1', role='student', full_name='Legacy Intern', is_active=True)
            u_leg.set_password('Pass@123')
            db.session.add(u_leg)
            db.session.flush()
            col = College.query.first()
            dept = Department.query.first()
            s_leg = Student(user_id=u_leg.id, student_uid='AM-INT-LEG1', college_id=col.id, department_id=dept.id, roll_number='L1', degree='BE', current_year='4', graduation_year='2025')
            db.session.add(s_leg)
            db.session.flush()
            i_leg = Internship(internship_no='AM-INT-LEG1', student_id=s_leg.id, plan_id=bad_plan.id, status='ACTIVE', start_date='01 Jan', end_date='30 Jun')
            db.session.add(i_leg)

            p_old = self._create_project('AM-1M-OLD', 'Old AI Project', domain='AI/ML', duration_months=1)
            p_new = self._create_project('AM-1M-NEW', 'New AI Project', domain='AI/ML', duration_months=1)
            _, stu, intern = self._create_employee('AM-INT-RE1', 'AIM2026RE01', 'Reassign Intern', 're1@test.com', 1, 'AI/ML', p_old)

            # Simulate work started via submission on week 1
            w1 = intern.active_assignment.weekly_milestones.first()
            w1.status = 'UNDER_REVIEW'
            db.session.add(WeeklySubmission(
                milestone_id=w1.id, student_id=stu.id,
                github_url='https://github.com/example/repo',
                demo_video_url='https://drive.google.com/file/d/abc',
                submission_notes='Submitted week 1'
            ))
            db.session.commit()
            stu_id = stu.id
            old_assign_id = intern.active_assignment.id
            new_proj_id = p_new.id

        self.login_admin()
        # Data-quality exception section renders legacy student
        emp_resp = self.client.get('/admin/employees')
        self.assertIn('Data-Quality Exceptions', emp_resp.data.decode('utf-8'))
        self.assertIn('Legacy Intern', emp_resp.data.decode('utf-8'))

        # Ordinary reassignment blocked when work started
        block_resp = self.client.post(f'/admin/employees/{stu_id}/reassign-project', data={
            'project_id': new_proj_id,
            'reason': '',
        }, follow_redirects=True)
        self.assertIn('Work has already started', block_resp.data.decode('utf-8'))

        # Explicit confirmed reassignment with reason succeeds and preserves old assignment/submissions
        ok_resp = self.client.post(f'/admin/employees/{stu_id}/reassign-project', data={
            'project_id': new_proj_id,
            'reason': 'Scope updated by mentor',
            'force_if_started': 'true',
        }, follow_redirects=True)
        self.assertEqual(ok_resp.status_code, 200)
        self.assertIn('safely', ok_resp.data.decode('utf-8'))

        with self.app.app_context():
            old_a = db.session.get(ProjectAssignment, old_assign_id)
            self.assertEqual(old_a.status, 'REASSIGNED')
            self.assertFalse(old_a.is_active)
            self.assertEqual(old_a.weekly_milestones.first().submissions.count(), 1)
            stu_ref = db.session.get(Student, stu_id)
            self.assertEqual(stu_ref.active_internship.active_assignment.project.project_code, 'AM-1M-NEW')

    # ─── 2. Project Library, Detail, Versioning & Delete Safeguards ───────────

    def test_04_project_detail_archive_edit_versioning_and_delete_protection(self):
        with self.app.app_context():
            p = self._create_project('AM-1M-DET-01', 'Detailed AI System', domain='AI/ML', duration_months=1)
            _, stu, intern = self._create_employee('AM-INT-DET1', 'AIM2026DET1', 'Detail Tester', 'det1@test.com', 1, 'AI/ML', p)
            db.session.commit()
            pid = p.id
            aid = intern.active_assignment.id

        self.login_admin()
        # Project Detail view renders all sections & assigned employee
        det = self.client.get(f'/admin/projects/{pid}')
        self.assertEqual(det.status_code, 200)
        det_html = det.data.decode('utf-8')
        self.assertIn('Detailed AI System', det_html)
        self.assertIn('Problem statement for Detailed AI System', det_html)
        self.assertIn('Detail Tester', det_html)

        # Cannot permanently delete project with assignments
        del_resp = self.client.post(f'/admin/projects/{pid}/delete', follow_redirects=True)
        self.assertIn('Cannot permanently delete', del_resp.data.decode('utf-8'))

        # Editing master project increments version without mutating active assignment snapshot
        self.client.post(f'/admin/projects/{pid}/edit', data={
            'title': 'Renamed Master Project V2',
            'domain': 'AI/ML',
            'description': 'Updated master description',
            'difficulty': 'Advanced',
            'status': 'ACTIVE',
        }, follow_redirects=True)

        with self.app.app_context():
            p_ref = db.session.get(Project, pid)
            a_ref = db.session.get(ProjectAssignment, aid)
            self.assertEqual(p_ref.version, 2)
            self.assertEqual(p_ref.title, 'Renamed Master Project V2')
            snap = json.loads(a_ref.project_snapshot_json)
            self.assertEqual(snap['title'], 'Detailed AI System')
            self.assertEqual(a_ref.project_version, 1)

        # Archiving marks project archived safely without losing assignments
        arch_resp = self.client.post(f'/admin/projects/{pid}/archive', follow_redirects=True)
        self.assertEqual(arch_resp.status_code, 200)
        with self.app.app_context():
            p_ref = db.session.get(Project, pid)
            self.assertTrue(p_ref.is_archived)
            self.assertFalse(p_ref.is_active)

    # ─── 3. Intelligent Project Allocation Engine ─────────────────────────────

    def test_05_intelligent_allocation_10_unique_then_2_reuse_and_priority_rules(self):
        with self.app.app_context():
            # Deactivate seeded projects to test exact clean pool of 10 1-Month AI/ML projects
            for existing in Project.query.all():
                existing.is_active = False
            db.session.flush()

            pool = [self._create_project(f'AM-1M-POOL-{i:02d}', f'AI Pool Project {i}', domain='AI/ML', duration_months=1) for i in range(1, 11)]
            db.session.commit()

            assigned_codes = []
            for idx in range(1, 13):
                _, _, intern = self._create_employee(
                    f'AM-INT-P{idx:02d}', f'AIM2026P{idx:03d}', f'Intern {idx}', f'intern{idx}@test.com',
                    duration_months=1, domain='AI/ML'
                )
                assign, err = ProblemAllocationService.allocate_for_internship(
                    internship=intern,
                    allow_controlled_reuse=True,
                    require_tasks=True,
                )
                self.assertIsNotNone(assign, f"Expected project allocation for intern {idx}, err={err}")
                assigned_codes.append(assign.project.project_code)

            db.session.commit()

            # First 10 employees MUST have 10 strictly distinct projects
            self.assertEqual(len(set(assigned_codes[:10])), 10)
            # Remaining 2 reuse cleanly from the pool (total unique projects = 10, total assignments = 12)
            self.assertEqual(len(set(assigned_codes)), 10)
            self.assertTrue(all(code.startswith('AM-1M-POOL-') for code in assigned_codes))

            # Every employee owns independent WeeklyMilestones (4 each, no cross-contamination)
            all_assigns = ProjectAssignment.query.filter(
                ProjectAssignment.project_id.in_([p.id for p in pool])
            ).all()
            self.assertEqual(len(all_assigns), 12)
            # Complete Week 1 on Intern 1 -> must NOT affect Intern 11 even if sharing a project
            all_assigns[0].weekly_milestones.first().status = 'COMPLETED'
            db.session.commit()
            for other in all_assigns[1:]:
                self.assertEqual(other.weekly_milestones.filter_by(week_number=1).first().status, 'AVAILABLE')

    def test_06_strict_domain_duration_enforcement_and_empty_pool_awaiting_allocation(self):
        with self.app.app_context():
            for existing in Project.query.all():
                existing.is_active = False
            self._create_project('AM-1M-ONLY-AI', 'AI Only Project', domain='AI/ML', duration_months=1)
            db.session.commit()

            # 1) 3-Month AI employee must NOT get a 1-Month AI project
            _, _, intern_3m = self._create_employee('AM-INT-D3', 'AIM2026D003', 'Three Month AI', 'd3@test.com', duration_months=3, domain='AI/ML')
            assign_3m, _ = ProblemAllocationService.allocate_for_internship(intern_3m, allow_controlled_reuse=True)
            self.assertIsNone(assign_3m)
            self.assertEqual(intern_3m.allocation_status, 'AWAITING_ALLOCATION')

            # 2) 1-Month Android employee must NOT silently receive an AI/ML project
            _, _, intern_and = self._create_employee('AM-INT-AND', 'AIM2026AND1', 'Android Intern', 'and@test.com', duration_months=1, domain='Android')
            assign_and, _ = ProblemAllocationService.allocate_for_internship(intern_and, allow_controlled_reuse=True)
            self.assertIsNone(assign_and)
            self.assertEqual(intern_and.allocation_status, 'AWAITING_ALLOCATION')

            # 3) Single eligible project controlled reuse when 2 same-domain 1M interns enroll
            _, _, ai_1 = self._create_employee('AM-INT-AI1', 'AIM2026AI01', 'AI One', 'ai1@test.com', duration_months=1, domain='AI/ML')
            _, _, ai_2 = self._create_employee('AM-INT-AI2', 'AIM2026AI02', 'AI Two', 'ai2@test.com', duration_months=1, domain='AI/ML')
            a1, _ = ProblemAllocationService.allocate_for_internship(ai_1, allow_controlled_reuse=True)
            a2, _ = ProblemAllocationService.allocate_for_internship(ai_2, allow_controlled_reuse=True)
            self.assertEqual(a1.project.project_code, 'AM-1M-ONLY-AI')
            self.assertEqual(a2.project.project_code, 'AM-1M-ONLY-AI')
            self.assertNotEqual(a1.id, a2.id)

            # 4) Idempotency: calling allocate_for_internship again does not duplicate
            a1_again, _ = ProblemAllocationService.allocate_for_internship(ai_1, allow_controlled_reuse=True)
            self.assertEqual(a1_again.id, a1.id)
            self.assertEqual(ai_1.assignments.count(), 1)

    @patch('app.services.candidate_onboarding_service.AssessmentSiteClient.fetch_candidate_by_id')
    @patch('app.services.candidate_onboarding_service.OnboardingEmailService.send_activation_email')
    def test_07_onboarding_issue_with_empty_pool_preserves_account_and_retry_never_reallocates(self, mock_email, mock_fetch):
        mock_email.return_value = (True, 'Email accepted by Brevo', 'msg-ok-1')
        mock_fetch.return_value = (
            True,
            {
                'candidate_id': 'CAND-UNIQ-1',
                'application_id': 'APP-UNIQ-1',
                'candidate_name': 'Neha Cloud',
                'email': 'neha.cloud@test.com',
                'mobile': '9999988888',
                'department': 'Blockchain',
                'offered_role': 'Blockchain Intern',
                'duration': '1 Month',
                'offer_status': 'ISSUED',
                'email_status': 'SENT',
            },
            None,
        )

        with self.app.app_context():
            admin = User.query.filter_by(role='super_admin').first()
            res = CandidateOnboardingService.issue_credentials('CAND-UNIQ-1', admin_user=admin)
            self.assertTrue(res['success'])

            intern = Internship.query.filter_by(internship_no=res['issuance']['employee_id']).first()
            self.assertIsNotNone(intern)
            self.assertEqual(intern.allocation_status, 'AWAITING_ALLOCATION')
            self.assertIsNone(intern.active_assignment)

            # Adding a Blockchain project later then running retry_activation_email must NOT allocate!
            self._create_project('AM-BC-1M-01', 'Smart Contract Audit', domain='Blockchain', duration_months=1)
            db.session.commit()

            retry_res = CandidateOnboardingService.retry_activation_email('CAND-UNIQ-1', admin_user=admin)
            self.assertTrue(retry_res['success'])
            db.session.refresh(intern)
            self.assertEqual(intern.allocation_status, 'AWAITING_ALLOCATION')
            self.assertIsNone(intern.active_assignment)

    # ─── 4. Downloadable JSON Templates & Multi-Project Validated Importer ───

    def test_08_json_templates_download_valid_and_not_auto_seeded(self):
        with self.app.app_context():
            # Ensure template sample codes are NOT pre-seeded automatically
            self.assertIsNone(Project.query.filter_by(project_code='AM-AIML-1M-001').first())
            self.assertIsNone(Project.query.filter_by(project_code='AM-WEB-3M-001').first())

        t1 = get_1_month_template_dict()
        t3 = get_3_month_template_dict()
        self.assertEqual(len(t1['projects'][0]['milestones']), 4)
        self.assertEqual(sum(m['weight'] for m in t1['projects'][0]['milestones']), 100)
        self.assertEqual(len(t3['projects'][0]['milestones']), 12)
        self.assertEqual(sum(m['weight'] for m in t3['projects'][0]['milestones']), 100)

        self.login_admin()
        r1 = self.client.get('/admin/upload-tasks/template/1?download=1')
        self.assertEqual(r1.status_code, 200)
        self.assertIn('anti_matrix_1_month_project_template.json', r1.headers.get('Content-Disposition', ''))
        d1 = json.loads(r1.data.decode('utf-8'))
        self.assertEqual(d1['schema_version'], '1.0')
        self.assertEqual(d1['duration_months'], 1)

        r3 = self.client.get('/admin/upload-tasks/template/3?download=1')
        self.assertEqual(r3.status_code, 200)
        self.assertIn('anti_matrix_3_month_project_template.json', r3.headers.get('Content-Disposition', ''))
        d3 = json.loads(r3.data.decode('utf-8'))
        self.assertEqual(d3['schema_version'], '1.0')
        self.assertEqual(d3['duration_months'], 3)

    def test_09_json_validation_error_cases_and_atomic_batch_rollback(self):
        self.login_admin()

        # 1) Weight != 100 rejected
        bad_weight = get_1_month_template_dict()
        bad_weight['projects'][0]['milestones'][0]['weight'] = 10
        r_bw = self.client.post('/admin/upload-tasks/validate', data={
            'duration': '1 Month',
            'file': (io.BytesIO(json.dumps(bad_weight).encode('utf-8')), 'bad_weight.json'),
        }, content_type='multipart/form-data')
        self.assertEqual(r_bw.status_code, 400)
        self.assertIn('weights must equal 100', ' '.join(r_bw.get_json()['errors']))

        # 2) Duration mismatch (1-Month JSON uploaded to 3-Month track)
        r_dm = self.client.post('/admin/upload-tasks/validate', data={
            'duration': '3 Months',
            'file': (io.BytesIO(json.dumps(get_1_month_template_dict()).encode('utf-8')), 'mismatch.json'),
        }, content_type='multipart/form-data')
        self.assertEqual(r_dm.status_code, 400)
        self.assertIn('Duration mismatch', ' '.join(r_dm.get_json()['errors']))

        # 3) Batch with 1 valid + 1 invalid fails & rolls back without inserting partial valid project
        batch_bad = get_1_month_template_dict()
        p2_bad = json.loads(json.dumps(batch_bad['projects'][0]))
        p2_bad['project_code'] = 'AM-AIML-1M-BAD2'
        p2_bad['milestones'][0]['tasks'] = []  # empty tasks invalid
        batch_bad['projects'].append(p2_bad)
        r_bb = self.client.post('/admin/upload-tasks/import', data={
            'duration': '1 Month',
            'file': (io.BytesIO(json.dumps(batch_bad).encode('utf-8')), 'batch_bad.json'),
        }, content_type='multipart/form-data')
        self.assertEqual(r_bb.status_code, 400)
        with self.app.app_context():
            self.assertIsNone(Project.query.filter_by(project_code='AM-AIML-1M-001').first())
            self.assertIsNone(Project.query.filter_by(project_code='AM-AIML-1M-BAD2').first())

    def test_10_json_multi_project_batch_import_and_skip_duplicate_mode(self):
        self.login_admin()

        # Preview first -> must NOT mutate DB
        batch_ok = get_1_month_template_dict()
        p2 = json.loads(json.dumps(batch_ok['projects'][0]))
        p2['project_code'] = 'AM-AIML-1M-002'
        p2['title'] = 'Credit Risk Scoring'
        batch_ok['projects'].append(p2)

        prev = self.client.post('/admin/upload-tasks/validate', data={
            'duration': '1 Month',
            'file': (io.BytesIO(json.dumps(batch_ok).encode('utf-8')), 'batch_2.json'),
        }, content_type='multipart/form-data')
        self.assertEqual(prev.status_code, 200)
        pdata = prev.get_json()
        self.assertTrue(pdata['valid'])
        self.assertEqual(pdata['preview']['total_projects'], 2)
        self.assertEqual(pdata['preview']['valid_count'], 2)

        with self.app.app_context():
            self.assertIsNone(Project.query.filter_by(project_code='AM-AIML-1M-001').first())

        # Import both cleanly
        imp = self.client.post('/admin/upload-tasks/import', data={
            'duration': '1 Month',
            'file': (io.BytesIO(json.dumps(batch_ok).encode('utf-8')), 'batch_2.json'),
        }, content_type='multipart/form-data')
        self.assertEqual(imp.status_code, 200)
        self.assertEqual(imp.get_json()['imported_count'], 2)

        # Now upload a file with 1 duplicate (AM-AIML-1M-001) + 1 new (AM-AIML-1M-003) using duplicate_mode=skip
        batch_skip = get_1_month_template_dict()
        p3 = json.loads(json.dumps(batch_skip['projects'][0]))
        p3['project_code'] = 'AM-AIML-1M-003'
        p3['title'] = 'Fraud Detection Pipeline'
        batch_skip['projects'].append(p3)

        imp_skip = self.client.post('/admin/upload-tasks/import', data={
            'duration': '1 Month',
            'duplicate_mode': 'skip',
            'file': (io.BytesIO(json.dumps(batch_skip).encode('utf-8')), 'batch_skip.json'),
        }, content_type='multipart/form-data')
        self.assertEqual(imp_skip.status_code, 200)

        with self.app.app_context():
            self.assertIsNotNone(Project.query.filter_by(project_code='AM-AIML-1M-001').first())
            self.assertIsNotNone(Project.query.filter_by(project_code='AM-AIML-1M-002').first())
            self.assertIsNotNone(Project.query.filter_by(project_code='AM-AIML-1M-003').first())


if __name__ == '__main__':
    unittest.main()
