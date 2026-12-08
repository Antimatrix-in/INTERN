import unittest
from datetime import date, datetime, timedelta

from app import create_app, db
from app.models import (
    User,
    Student,
    InternshipPlan,
    Internship,
    Project,
    ProjectAssignment,
    WeeklyMilestone,
    WeeklySubmission,
    Notification,
)
from app.services.deadline_service import (
    build_student_deadline_context,
    generate_weekly_periods,
    get_portal_today,
    parse_portal_date,
    sync_deadline_notifications,
    to_portal_date,
)


class WeeklyDeadlineCountdownTestCase(unittest.TestCase):
    def setUp(self):
        self.app = create_app()
        self.app.config['TESTING'] = True
        self.app.config['WTF_CSRF_ENABLED'] = False
        self.client = self.app.test_client()
        self.app_context = self.app.app_context()
        self.app_context.push()

    def tearDown(self):
        self.app_context.pop()

    def _login_student(self, user_id):
        with self.client.session_transaction() as sess:
            sess['_user_id'] = str(user_id)
            sess['auth_realm'] = 'employee'

    def _make_dummy_internship(self, start_str, end_str, duration_months=3, student_id=1):
        plan = type('Plan', (), {'duration_months': duration_months})()
        return type(
            'MockInternship',
            (),
            {
                'id': 999,
                'student_id': student_id,
                'start_date': start_str,
                'end_date': end_str,
                'created_at': datetime(2026, 9, 1),
                'plan': plan,
            },
        )()

    def _make_dummy_student(self, student_id=1):
        return type('MockStudent', (), {'id': student_id})()

    def _make_dummy_milestone(self, week_num, status='LOCKED', due_at=None, started_at=None, approved_at=None, sub_status=None, submitted_at=None):
        latest_sub = None
        if sub_status:
            latest_sub = type('Sub', (), {'status': sub_status, 'submitted_at': submitted_at or datetime(2026, 9, 5)})()
        return type(
            'MockMilestone',
            (),
            {
                'id': 100 + week_num,
                'week_number': week_num,
                'title': f'Week {week_num}: Milestone {week_num}',
                'status': status,
                'due_at': due_at,
                'started_at': started_at,
                'approved_at': approved_at,
                'latest_submission': latest_sub,
                'completed_tasks_count': 2 if status in ('APPROVED', 'COMPLETED') else 0,
                'total_tasks_count': 2,
            },
        )()

    def test_01_day1_day2_day7_and_approaching_countdowns(self):
        """Day 1 -> 7 days left, Day 2 -> 6 days left, Day 5 -> approaching (3d), Day 7 -> 1 day left, Day 8 -> Due Today."""
        student = self._make_dummy_student(1)
        start = date(2026, 9, 1)
        end = date(2026, 11, 30)
        internship = self._make_dummy_internship('01 Sep 2026', '30 Nov 2026', duration_months=3, student_id=1)
        milestones = [
            self._make_dummy_milestone(i, status='AVAILABLE' if i == 1 else 'LOCKED')
            for i in range(1, 13)
        ]

        # Day 1: 7 days remaining (normal)
        ctx1 = build_student_deadline_context(student, internship, milestones=milestones, today=start)
        self.assertEqual(ctx1['active_week']['week_number'], 1)
        self.assertEqual(ctx1['active_week']['days_remaining'], 7)
        self.assertEqual(ctx1['active_week']['countdown_text'], '7 days left')
        self.assertEqual(ctx1['active_week']['countdown_state'], 'normal')

        # Day 2: 6 days remaining (normal)
        ctx2 = build_student_deadline_context(student, internship, milestones=milestones, today=start + timedelta(days=1))
        self.assertEqual(ctx2['active_week']['days_remaining'], 6)
        self.assertEqual(ctx2['active_week']['countdown_text'], '6 days left')
        self.assertEqual(ctx2['active_week']['countdown_state'], 'normal')

        # Day 5: 3 days remaining (approaching)
        ctx5 = build_student_deadline_context(student, internship, milestones=milestones, today=start + timedelta(days=4))
        self.assertEqual(ctx5['active_week']['days_remaining'], 3)
        self.assertEqual(ctx5['active_week']['countdown_state'], 'approaching')
        self.assertEqual(ctx5['active_week']['reminder_kind'], 'approaching')

        # Day 7: 1 day remaining (urgent reminder)
        ctx7 = build_student_deadline_context(student, internship, milestones=milestones, today=start + timedelta(days=6))
        self.assertEqual(ctx7['active_week']['days_remaining'], 1)
        self.assertEqual(ctx7['active_week']['countdown_text'], '1 day left')
        self.assertEqual(ctx7['active_week']['countdown_state'], 'urgent')
        self.assertEqual(ctx7['active_week']['reminder_kind'], 'urgent')

        # Deadline day (start + 7d): Due Today
        ctx8 = build_student_deadline_context(student, internship, milestones=milestones, today=start + timedelta(days=7))
        self.assertEqual(ctx8['active_week']['days_remaining'], 0)
        self.assertEqual(ctx8['active_week']['countdown_text'], 'Due Today')
        self.assertEqual(ctx8['active_week']['countdown_state'], 'due_today')
        self.assertEqual(ctx8['active_week']['reminder_kind'], 'due_today')

    def test_02_next_period_starts_automatically_and_upcoming_not_premature(self):
        """After Week 1 completion/period boundary, Week 2 starts automatically; later weeks remain Upcoming."""
        student = self._make_dummy_student(1)
        start = date(2026, 9, 1)
        internship = self._make_dummy_internship('01 Sep 2026', '30 Nov 2026', duration_months=3, student_id=1)

        # Pure date-driven timeline without milestones transitions automatically on Day 8
        ctx_day8 = build_student_deadline_context(student, internship, milestones=[], today=start + timedelta(days=7))
        self.assertEqual(ctx_day8['active_week']['week_number'], 2)
        self.assertEqual(ctx_day8['active_week']['days_remaining'], 7)
        self.assertEqual(ctx_day8['active_week']['countdown_state'], 'normal')
        self.assertTrue(ctx_day8['timeline_weeks'][2]['is_upcoming'])

        # With Week 1 approved and Day 8 reached, Week 2 becomes active automatically even before manual unlock
        milestones = [
            self._make_dummy_milestone(1, status='COMPLETED', approved_at=datetime(2026, 9, 6)),
            self._make_dummy_milestone(2, status='LOCKED'),
            self._make_dummy_milestone(3, status='LOCKED'),
        ]
        ctx_m = build_student_deadline_context(student, internship, milestones=milestones, today=start + timedelta(days=7))
        self.assertEqual(ctx_m['active_week']['week_number'], 2)
        self.assertEqual(ctx_m['active_week']['days_remaining'], 7)
        self.assertEqual(ctx_m['active_week']['status_key'], 'IN_PROGRESS')
        self.assertTrue(ctx_m['timeline_weeks'][2]['is_upcoming'])
        self.assertEqual(ctx_m['timeline_weeks'][2]['status_key'], 'UPCOMING')

    def test_03_submitted_before_and_on_deadline_and_approved(self):
        """Submitted tasks stop showing pending/overdue; Approved tasks show Approved even after due date."""
        student = self._make_dummy_student(1)
        start = date(2026, 9, 1)
        internship = self._make_dummy_internship('01 Sep 2026', '30 Sep 2026', duration_months=1, student_id=1)

        # Submitted before deadline (Day 5, deadline Sep 8)
        m_sub_early = [
            self._make_dummy_milestone(1, status='UNDER_REVIEW', sub_status='UNDER_REVIEW', submitted_at=datetime(2026, 9, 5)),
            self._make_dummy_milestone(2, status='LOCKED'),
        ]
        ctx_early = build_student_deadline_context(student, internship, milestones=m_sub_early, today=date(2026, 9, 5))
        self.assertEqual(ctx_early['active_week']['status_key'], 'UNDER_REVIEW')
        self.assertFalse(ctx_early['active_week']['is_overdue'])
        self.assertEqual(ctx_early['active_week']['countdown_state'], 'submitted')
        self.assertEqual(ctx_early['active_week']['reminder_kind'], 'awaiting_review')

        # Submitted on the deadline day (Sep 8)
        m_sub_on_day = [
            self._make_dummy_milestone(1, status='SUBMITTED', sub_status='SUBMITTED', submitted_at=datetime(2026, 9, 8)),
            self._make_dummy_milestone(2, status='LOCKED'),
        ]
        ctx_on_day = build_student_deadline_context(student, internship, milestones=m_sub_on_day, today=date(2026, 9, 8))
        self.assertEqual(ctx_on_day['active_week']['status_key'], 'SUBMITTED')
        self.assertFalse(ctx_on_day['active_week']['is_overdue'])
        self.assertNotEqual(ctx_on_day['active_week']['countdown_state'], 'due_today')

        # Approved by mentor (checked weeks after deadline)
        m_approved = [
            self._make_dummy_milestone(1, status='APPROVED', approved_at=datetime(2026, 9, 7)),
        ]
        ctx_app = build_student_deadline_context(student, internship, milestones=m_approved, today=date(2026, 9, 25))
        self.assertEqual(ctx_app['active_week']['status_key'], 'APPROVED')
        self.assertTrue(ctx_app['active_week']['is_approved'])
        self.assertFalse(ctx_app['active_week']['is_overdue'])

    def test_04_overdue_never_auto_completes(self):
        """Deadline passed and not submitted -> Overdue with exact overdue day count."""
        student = self._make_dummy_student(1)
        internship = self._make_dummy_internship('01 Sep 2026', '30 Sep 2026', duration_months=1, student_id=1)
        milestones = [
            self._make_dummy_milestone(1, status='AVAILABLE'),
            self._make_dummy_milestone(2, status='LOCKED'),
            self._make_dummy_milestone(3, status='LOCKED'),
        ]
        # Deadline is Sep 8; check on Sep 12 -> W1 is 4 days overdue, W2 (Sep 8-15) is active, W3 (Sep 15-22) is Upcoming
        ctx = build_student_deadline_context(student, internship, milestones=milestones, today=date(2026, 9, 12))
        aw = ctx['active_week']
        self.assertEqual(aw['status_key'], 'OVERDUE')
        self.assertEqual(aw['status_label'], 'Overdue')
        self.assertTrue(aw['is_overdue'])
        self.assertFalse(aw['is_approved'])
        self.assertEqual(aw['overdue_days'], 4)
        self.assertIn('4 days', aw['countdown_text'])
        self.assertEqual(aw['reminder_kind'], 'overdue')
        self.assertFalse(ctx['timeline_weeks'][1]['is_upcoming'])
        self.assertEqual(ctx['timeline_weeks'][1]['days_remaining'], 3)
        self.assertTrue(ctx['timeline_weeks'][2]['is_upcoming'])

    def test_05_durations_1m_2m_3m_midmonth_and_leap_year(self):
        """Support 1-month, 2-month, 3-month, mid-month starts, month boundaries, and leap years."""
        # 1-month with 4 milestones -> final week adjusted to Sep 30
        p1 = generate_weekly_periods(date(2026, 9, 1), date(2026, 9, 30), num_weeks=4)
        self.assertEqual(len(p1), 4)
        self.assertEqual(p1[0]['end_date'], date(2026, 9, 8))
        self.assertEqual(p1[-1]['end_date'], date(2026, 9, 30))

        # 2-month mid-month without milestones -> consecutive 7-day blocks ending on Nov 15
        p2 = generate_weekly_periods(date(2026, 9, 15), date(2026, 11, 15))
        self.assertEqual(p2[0]['start_date'], date(2026, 9, 15))
        self.assertEqual(p2[0]['end_date'], date(2026, 9, 22))
        self.assertEqual(p2[-1]['end_date'], date(2026, 11, 15))
        self.assertEqual(len(p2), 9)

        # 3-month with 12 milestones -> 12 weeks ending Nov 30
        p3 = generate_weekly_periods(date(2026, 9, 1), date(2026, 11, 30), num_weeks=12)
        self.assertEqual(len(p3), 12)
        self.assertEqual(p3[-1]['end_date'], date(2026, 11, 30))

        # Leap year Feb 2024 boundary check (includes Feb 29, 2024)
        p_leap = generate_weekly_periods(date(2024, 2, 26), date(2024, 3, 26))
        self.assertEqual(p_leap[0]['end_date'], date(2024, 3, 4))
        self.assertEqual(p_leap[-1]['end_date'], date(2024, 3, 26))

        # Non-leap year Feb 2025 boundary check
        p_nonleap = generate_weekly_periods(date(2025, 2, 26), date(2025, 3, 26))
        self.assertEqual(p_nonleap[0]['end_date'], date(2025, 3, 5))

    def test_06_custom_admin_deadline_and_ownership_isolation(self):
        """Custom milestone.due_at overrides fallback dates; students cannot view another student's timeline."""
        s1 = self._make_dummy_student(1)
        s2 = self._make_dummy_student(2)
        i1 = self._make_dummy_internship('10 Sep 2026', '10 Oct 2026', duration_months=1, student_id=1)
        i2 = self._make_dummy_internship('20 Sep 2026', '20 Dec 2026', duration_months=3, student_id=2)

        # Custom mentor-assigned deadline on Week 1 (Sep 21 instead of Sep 17)
        m1 = [self._make_dummy_milestone(1, status='AVAILABLE', due_at=datetime(2026, 9, 21, 12, 0))]
        m2 = [self._make_dummy_milestone(1, status='AVAILABLE')]

        ctx1 = build_student_deadline_context(s1, i1, milestones=m1, today=date(2026, 9, 12))
        ctx2 = build_student_deadline_context(s2, i2, milestones=m2, today=date(2026, 9, 22))

        self.assertEqual(ctx1['active_week']['deadline_date'], date(2026, 9, 21))
        self.assertTrue(ctx1['active_week']['is_custom_deadline'])
        self.assertEqual(ctx1['active_week']['days_remaining'], 9)

        self.assertEqual(ctx2['active_week']['deadline_date'], date(2026, 9, 27))
        self.assertFalse(ctx2['active_week']['is_custom_deadline'])
        self.assertEqual(ctx2['active_week']['days_remaining'], 5)

        # Ownership enforcement
        with self.assertRaises(PermissionError):
            build_student_deadline_context(s1, i2, milestones=m2, today=date(2026, 9, 22))

    def test_07_dashboard_refresh_idempotent_and_deduplicated_notifications(self):
        """Refreshing dashboard repeatedly does not reset countdown or create duplicate notifications."""
        student = Student.query.filter_by(student_uid='AM-INT-2026-001').first()
        self.assertIsNotNone(student)
        user = student.user
        assignment = student.active_internship.active_assignment
        w1 = assignment.weekly_milestones.filter_by(week_number=1).first()

        # Save original due_at & status to restore cleanly
        orig_due = w1.due_at
        orig_status = w1.status
        try:
            # Set deadline to tomorrow so urgent reminder triggers
            w1.status = 'AVAILABLE'
            w1.due_at = datetime.utcnow() + timedelta(days=1)
            Notification.query.filter_by(user_id=user.id).filter(
                Notification.title.like('Week 1 Assignment Due Tomorrow%')
            ).delete(synchronize_session=False)
            db.session.commit()

            self._login_student(user.id)

            # Hit dashboard 3 times (simulating repeated page refreshes)
            html_1 = self.client.get('/dashboard').get_data(as_text=True)
            html_2 = self.client.get('/dashboard').get_data(as_text=True)
            html_3 = self.client.get('/dashboard').get_data(as_text=True)

            # Placement check: below analytics-grid, above Project section
            idx_analytics = html_1.find('class="analytics-grid"')
            idx_countdown = html_1.find('id="weekly-deadline-countdown"')
            idx_project = html_1.find('View Project')
            self.assertGreater(idx_analytics, -1)
            self.assertGreater(idx_countdown, idx_analytics)
            self.assertGreater(idx_project, idx_countdown)
            self.assertIn('WEEKLY DEADLINE', html_1)

            # Content & countdown stability across refreshes
            self.assertIn('1', html_1)
            self.assertIn('Due Tomorrow', html_1)
            self.assertIn('INTERNSHIP WEEKLY TIMELINE', html_1)
            self.assertEqual(html_1.find('Due Tomorrow') > 0, html_3.find('Due Tomorrow') > 0)

            # Exactly 1 notification created across 3 refreshes
            notif_count = Notification.query.filter_by(
                user_id=user.id,
                title='Week 1 Assignment Due Tomorrow',
            ).count()
            self.assertEqual(notif_count, 1)
        finally:
            w1.due_at = orig_due
            w1.status = orig_status
            Notification.query.filter_by(user_id=user.id).filter(
                Notification.title.like('Week 1 Assignment Due Tomorrow%')
            ).delete(synchronize_session=False)
            db.session.commit()

    def test_08_past_internship_all_unsubmitted_weeks_show_overdue_not_upcoming(self):
        """
        Scenario from bug report: Start 20 Sep 2026, End 20 Oct 2026, W1 due 27 Sep 2026, today 07 Dec 2026.
        Weeks 1, 2, 3, and 4 are all past deadline and unsubmitted -> all MUST display Overdue, NOT Upcoming.
        """
        student = self._make_dummy_student(1)
        internship = self._make_dummy_internship('20 Sep 2026', '20 Oct 2026', duration_months=1, student_id=1)
        milestones = [
            self._make_dummy_milestone(1, status='AVAILABLE', due_at=datetime(2026, 9, 27, 0, 0)),
            self._make_dummy_milestone(2, status='LOCKED'),
            self._make_dummy_milestone(3, status='LOCKED'),
            self._make_dummy_milestone(4, status='LOCKED'),
        ]
        today_dec = date(2026, 12, 7)
        ctx = build_student_deadline_context(student, internship, milestones=milestones, today=today_dec)

        self.assertEqual(ctx['timeline_progress_percent'], 100)
        expected_overdue = [(1, 71), (2, 64), (3, 57), (4, 48)]
        for week_entry, (exp_w, exp_days) in zip(ctx['timeline_weeks'], expected_overdue):
            self.assertEqual(week_entry['week_number'], exp_w)
            self.assertEqual(week_entry['status_key'], 'OVERDUE', f"Week {exp_w} should be OVERDUE")
            self.assertEqual(week_entry['status_label'], 'Overdue')
            self.assertFalse(week_entry['is_upcoming'], f"Week {exp_w} must not be Upcoming")
            self.assertFalse(week_entry['is_approved'])
            self.assertEqual(week_entry['overdue_days'], exp_days)

    def test_09_mixed_statuses_and_distinguished_progress_metrics(self):
        """Mixed past statuses (Approved, Under Review, Submitted, Overdue) and separated metrics."""
        student = self._make_dummy_student(1)
        internship = self._make_dummy_internship('20 Sep 2026', '20 Oct 2026', duration_months=1, student_id=1)
        m1 = self._make_dummy_milestone(1, status='APPROVED', approved_at=datetime(2026, 9, 26))
        m2 = self._make_dummy_milestone(2, status='UNDER_REVIEW', sub_status='UNDER_REVIEW', submitted_at=datetime(2026, 10, 3))
        m3 = self._make_dummy_milestone(3, status='SUBMITTED', sub_status='SUBMITTED', submitted_at=datetime(2026, 10, 10))
        m4 = self._make_dummy_milestone(4, status='LOCKED')
        m4.completed_tasks_count = 1
        m4.total_tasks_count = 4
        mock_assignment = type('Assignment', (), {'internship_id': 999, 'progress_percent': 25})()

        ctx = build_student_deadline_context(
            student, internship, assignment=mock_assignment, milestones=[m1, m2, m3, m4], today=date(2026, 12, 7)
        )
        statuses = [w['status_key'] for w in ctx['timeline_weeks']]
        self.assertEqual(statuses, ['APPROVED', 'UNDER_REVIEW', 'SUBMITTED', 'OVERDUE'])
        # Three metrics stay distinct: Timeline Elapsed (100%) != Overall Internship Progress (25%) != W4 Tasks (25%)
        self.assertEqual(ctx['timeline_progress_percent'], 100)
        self.assertEqual(ctx['overall_progress_percent'], 25)
        self.assertEqual(ctx['timeline_weeks'][3]['task_progress_percent'], 25)

    def test_10_timezone_boundary_consistency(self):
        """UTC naive due_at timestamps convert consistently into configured APP_TIMEZONE."""
        # 2026-12-07 20:00 UTC is 2026-12-08 01:30 in Asia/Kolkata
        ref_utc = datetime(2026, 12, 7, 20, 0, 0)
        due_utc = ref_utc + timedelta(days=7)  # 2026-12-14 20:00 UTC (2026-12-15 01:30 IST)

        today_utc = get_portal_today(tz_name='UTC', reference_dt=ref_utc)
        due_date_utc = to_portal_date(due_utc, tz_name='UTC')
        self.assertEqual((due_date_utc - today_utc).days, 7)

        today_ist = get_portal_today(tz_name='Asia/Kolkata', reference_dt=ref_utc)
        due_date_ist = to_portal_date(due_utc, tz_name='Asia/Kolkata')
        self.assertEqual(today_ist, date(2026, 12, 8))
        self.assertEqual(due_date_ist, date(2026, 12, 15))
        self.assertEqual((due_date_ist - today_ist).days, 7)

    def test_11_dashboard_and_weekly_progress_render_synchronized_overdue_statuses(self):
        """Both /dashboard and /weekly-progress show Overdue (never Upcoming) for past unsubmitted weeks."""
        student = Student.query.filter_by(student_uid='AM-INT-2026-001').first()
        internship = student.active_internship
        assignment = internship.active_assignment
        milestones = assignment.weekly_milestones.order_by(WeeklyMilestone.week_number.asc()).all()

        orig_start, orig_end = internship.start_date, internship.end_date
        orig_w1_due, orig_w1_status = milestones[0].due_at, milestones[0].status
        try:
            internship.start_date = '01 Sep 2026'
            internship.end_date = '30 Sep 2026'
            milestones[0].status = 'AVAILABLE'
            milestones[0].due_at = datetime(2026, 9, 8, 0, 0)
            db.session.commit()

            self._login_student(student.user_id)
            dash_html = self.client.get('/dashboard').get_data(as_text=True)
            wp_html = self.client.get('/weekly-progress').get_data(as_text=True)

            # Neither dashboard timeline/roadmap nor weekly-progress should label past Sep 2026 weeks as Upcoming
            timeline_block = dash_html.split('INTERNSHIP WEEKLY TIMELINE')[1].split('<!-- 4. Overall Internship Progress -->')[0]
            self.assertNotIn('Upcoming', timeline_block)
            self.assertIn('Overdue', timeline_block)

            roadmap_block = dash_html.split('WEEKLY ROADMAP')[1].split('<style>')[0]
            self.assertNotIn('Upcoming', roadmap_block)
            self.assertIn('OVERDUE', roadmap_block)

            self.assertNotIn('Upcoming 🔒', wp_html)
            self.assertIn('Overdue •', wp_html)
        finally:
            internship.start_date, internship.end_date = orig_start, orig_end
            milestones[0].due_at, milestones[0].status = orig_w1_due, orig_w1_status
            db.session.commit()

    def test_12_right_side_countdown_two_column_layout_and_states(self):
        """Two-column layout places project/roadmap in left col and compact countdown panel in right col across states."""
        student = Student.query.filter_by(student_uid='AM-INT-2026-001').first()
        internship = student.active_internship
        assignment = internship.active_assignment
        milestones = assignment.weekly_milestones.order_by(WeeklyMilestone.week_number.asc()).all()

        orig_start, orig_end = internship.start_date, internship.end_date
        orig_states = [(m.status, m.due_at, m.started_at, m.approved_at) for m in milestones]
        try:
            self._login_student(student.user_id)

            # 1) Approaching state (3 days remaining)
            today_d = get_portal_today()
            internship.start_date = (today_d - timedelta(days=4)).strftime('%d %b %Y')
            internship.end_date = (today_d + timedelta(days=26)).strftime('%d %b %Y')
            milestones[0].status = 'AVAILABLE'
            milestones[0].due_at = datetime.combine(today_d + timedelta(days=3), datetime.min.time())
            db.session.commit()

            html_app = self.client.get('/dashboard').get_data(as_text=True)
            self.assertIn('class="dashboard-main-grid', html_app)
            self.assertIn('class="dashboard-right-col"', html_app)
            self.assertIn('class="dashboard-left-col"', html_app)
            self.assertIn('WEEKLY DEADLINE', html_app)
            self.assertIn('countdown-state-approaching', html_app)
            self.assertIn('Deadline Date', html_app)
            self.assertIn('Submission Status', html_app)
            self.assertIn('Task Progress', html_app)
            self.assertIn('Open Workspace', html_app)

            # 2) Upcoming state (future start date)
            internship.start_date = (today_d + timedelta(days=5)).strftime('%d %b %Y')
            internship.end_date = (today_d + timedelta(days=35)).strftime('%d %b %Y')
            milestones[0].status = 'LOCKED'
            milestones[0].due_at = None
            milestones[0].started_at = None
            db.session.commit()

            html_up = self.client.get('/dashboard').get_data(as_text=True)
            self.assertIn('countdown-state-upcoming', html_up)
            self.assertIn('Not Submitted', html_up)
            self.assertIn('Starts in 5 days', html_up)

            # 3) All Approved state
            for m in milestones:
                m.status = 'COMPLETED'
                m.approved_at = datetime.utcnow()
            db.session.commit()

            html_ok = self.client.get('/dashboard').get_data(as_text=True)
            self.assertIn('countdown-state-approved', html_ok)
            self.assertIn('Completed', html_ok)
            self.assertIn('Approved', html_ok)
            self.assertIn('View Completed Work', html_ok)
        finally:
            internship.start_date, internship.end_date = orig_start, orig_end
            for m, (st, due, st_at, app_at) in zip(milestones, orig_states):
                m.status, m.due_at, m.started_at, m.approved_at = st, due, st_at, app_at
            db.session.commit()

    def test_13_welcome_header_and_four_kpi_overview_cards(self):
        """Welcome header and four KPI cards display dynamic student data, durations, percentages, and statuses."""
        from app.models import WeeklyTask

        student = Student.query.filter_by(student_uid='AM-INT-2026-001').first()
        internship = student.active_internship
        assignment = internship.active_assignment
        milestones = assignment.weekly_milestones.order_by(WeeklyMilestone.week_number.asc()).all()
        w1_tasks = WeeklyTask.query.filter_by(milestone_id=milestones[0].id).order_by(WeeklyTask.id.asc()).all()

        orig_start, orig_end, orig_plan_id = internship.start_date, internship.end_date, internship.plan_id
        orig_w1 = (milestones[0].status, milestones[0].due_at, milestones[0].started_at)
        orig_task_states = [t.is_completed for t in w1_tasks]
        plan_3m = InternshipPlan.query.filter_by(duration_months=3).first()
        try:
            self._login_student(student.user_id)

            # Complete 2 of 5 tasks in Week 1 -> 40%, and set overdue date
            if len(w1_tasks) >= 5:
                for idx, t in enumerate(w1_tasks):
                    t.is_completed = idx < 2
            today_d = get_portal_today()
            internship.start_date = (today_d - timedelta(days=12)).strftime('%d %b %Y')
            internship.end_date = (today_d + timedelta(days=78)).strftime('%d %b %Y')
            if plan_3m:
                internship.plan_id = plan_3m.id
            milestones[0].status = 'AVAILABLE'
            milestones[0].started_at = datetime.combine(today_d - timedelta(days=12), datetime.min.time())
            milestones[0].due_at = datetime.combine(today_d - timedelta(days=5), datetime.min.time())
            db.session.commit()

            html = self.client.get('/dashboard').get_data(as_text=True)
            self.assertIn('welcome-overview-card', html)
            self.assertNotIn('facet-welcome-card', html)
            self.assertIn(f'Welcome, {student.user.full_name}', html)
            self.assertIn(student.student_uid, html)
            self.assertIn('CURRENT WEEK', html)
            self.assertIn('WEEKLY DEADLINE', html)
            self.assertIn('INTERNSHIP STARTED', html)
            self.assertIn('TASKS COMPLETED', html)
            if len(w1_tasks) >= 5:
                self.assertIn(f'2 / {len(w1_tasks)}', html)
                exp_pct = int(round((2 / len(w1_tasks)) * 100))
                self.assertIn(f'aria-valuenow="{exp_pct}"', html)
            if plan_3m:
                self.assertIn('3 Months Internship', html)
                self.assertIn('3M Track', html)
            self.assertIn('kpi-pill-overdue', html)
        finally:
            internship.start_date, internship.end_date, internship.plan_id = orig_start, orig_end, orig_plan_id
            milestones[0].status, milestones[0].due_at, milestones[0].started_at = orig_w1
            for t, prev in zip(w1_tasks, orig_task_states):
                t.is_completed = prev
            db.session.commit()

    def test_14_all_countdown_submission_task_and_cta_states(self):
        """Verify all submission, evaluation, task completion, and contextual CTA states in right countdown panel."""
        from app.models import WeeklyTask, Evaluation

        student = Student.query.filter_by(student_uid='AM-INT-2026-001').first()
        internship = student.active_internship
        assignment = internship.active_assignment
        milestones = assignment.weekly_milestones.order_by(WeeklyMilestone.week_number.asc()).all()
        w1 = milestones[0]
        w1_tasks = WeeklyTask.query.filter_by(milestone_id=w1.id).order_by(WeeklyTask.id.asc()).all()

        orig_start, orig_end = internship.start_date, internship.end_date
        orig_w1 = (w1.status, w1.due_at, w1.started_at, w1.approved_at)
        orig_task_states = [t.is_completed for t in w1_tasks]
        created_subs = []
        created_evals = []
        try:
            self._login_student(student.user_id)
            today_d = get_portal_today()
            internship.start_date = (today_d - timedelta(days=3)).strftime('%d %b %Y')
            internship.end_date = (today_d + timedelta(days=27)).strftime('%d %b %Y')

            # A) Zero task completion + Due Today -> Open Workspace
            for t in w1_tasks:
                t.is_completed = False
            w1.status = 'AVAILABLE'
            w1.started_at = datetime.combine(today_d - timedelta(days=3), datetime.min.time())
            w1.due_at = datetime.combine(today_d, datetime.min.time())
            db.session.commit()

            html_zero = self.client.get('/dashboard').get_data(as_text=True)
            self.assertIn('Due Today', html_zero)
            self.assertIn(f'0 / {len(w1_tasks)} tasks completed — 0%', html_zero)
            self.assertIn('Not Submitted', html_zero)
            self.assertIn('Open Workspace', html_zero)
            # Only ONE progress bar inside #weekly-deadline-countdown
            panel_zero = html_zero.split('id="weekly-deadline-countdown"')[1].split('</section>')[0]
            self.assertEqual(panel_zero.count('countdown-progress-track'), 1)

            # B) Full task completion + Not Submitted -> Submit Work
            for t in w1_tasks:
                t.is_completed = True
            w1.due_at = datetime.combine(today_d + timedelta(days=4), datetime.min.time())
            db.session.commit()

            html_full = self.client.get('/dashboard').get_data(as_text=True)
            self.assertIn(f'{len(w1_tasks)} / {len(w1_tasks)} tasks completed — 100%', html_full)
            self.assertIn('Submit Work', html_full)

            # C) Submitted -> View Submission + actual submission date
            sub = WeeklySubmission(
                milestone_id=w1.id,
                student_id=student.id,
                github_url='https://github.com/example/repo',
                status='SUBMITTED',
                submitted_at=datetime(2026, 12, 8, 9, 0),
            )
            db.session.add(sub)
            db.session.flush()
            created_subs.append(sub)
            w1.status = 'SUBMITTED'
            db.session.commit()

            html_sub = self.client.get('/dashboard').get_data(as_text=True)
            panel_sub = html_sub.split('id="weekly-deadline-countdown"')[1].split('</section>')[0]
            self.assertIn('In Review', panel_sub)
            self.assertIn('Submitted', panel_sub)
            self.assertIn('08 Dec 2026', panel_sub)
            self.assertIn('Pending Review', panel_sub)
            self.assertIn('View Submission', panel_sub)

            # D) Under Review -> View Submission
            sub.status = 'UNDER_REVIEW'
            w1.status = 'UNDER_REVIEW'
            db.session.commit()
            html_rev = self.client.get('/dashboard').get_data(as_text=True)
            panel_rev = html_rev.split('id="weekly-deadline-countdown"')[1].split('</section>')[0]
            self.assertIn('Evaluating', panel_rev)
            self.assertIn('Under Review', panel_rev)
            self.assertIn('In Mentor Review', panel_rev)
            self.assertIn('View Submission', panel_rev)

            # E) Revision Required -> Update Submission
            sub.status = 'REDO_REQUIRED'
            w1.status = 'REDO_REQUIRED'
            db.session.commit()
            html_redo = self.client.get('/dashboard').get_data(as_text=True)
            panel_redo = html_redo.split('id="weekly-deadline-countdown"')[1].split('</section>')[0]
            self.assertIn('Revision Required', panel_redo)
            self.assertIn('Changes Requested', panel_redo)
            self.assertIn('Update Submission', panel_redo)

            # F) Approved with Mentor Evaluation -> View Completed Work
            ev = Evaluation(
                assignment_id=assignment.id,
                submission_id=sub.id,
                milestone_id=w1.id,
                employee_id=student.id,
                action='VERIFY',
                total_score=92,
                result='PASSED',
            )
            db.session.add(ev)
            db.session.flush()
            created_evals.append(ev)
            sub.status = 'APPROVED'
            w1.status = 'APPROVED'
            w1.approved_at = datetime(2026, 12, 8, 10, 0)
            # Mark remaining weeks completed so active_week stays inspectable or verify W1 entry directly
            db.session.commit()
            ctx_app = build_student_deadline_context(student, internship, assignment=assignment, milestones=milestones)
            w1_entry = ctx_app['timeline_weeks'][0]
            self.assertEqual(w1_entry['header_badge_label'], 'Completed')
            self.assertEqual(w1_entry['submission_status_label'], 'Approved')
            self.assertEqual(w1_entry['mentor_eval_label'], 'Passed (92/100)')
        finally:
            for ev in created_evals:
                db.session.delete(ev)
            for s in created_subs:
                db.session.delete(s)
            internship.start_date, internship.end_date = orig_start, orig_end
            w1.status, w1.due_at, w1.started_at, w1.approved_at = orig_w1
            for t, prev in zip(w1_tasks, orig_task_states):
                t.is_completed = prev
            db.session.commit()


if __name__ == '__main__':
    unittest.main()
