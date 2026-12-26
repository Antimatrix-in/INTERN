import os
import re
import time
from datetime import datetime
from flask import Blueprint, render_template, redirect, url_for, flash, request, abort, jsonify, current_app, send_file, session, g
from flask_login import login_required, current_user
from werkzeug.utils import secure_filename
from sqlalchemy.orm import joinedload
from app.extensions import db
from app.models import (
    User, Student, College, Department, Application, Internship, InternshipPlan, ProjectAssignment, WeeklyMilestone,
    WeeklyTask, WeeklySubmission, Meeting, Notification, Payment, IssuedDocument, CertificateVerification
)
from app.services.cashfree_service import CashfreeService
from app.services.document_service import DocumentService
from app.services.external_payment_service import ExternalPaymentService
from app.services.mentor_service import get_approved_mentors, APPROVED_MENTOR_EMAILS
from app.services.deadline_service import build_student_deadline_context, sync_deadline_notifications

student_bp = Blueprint('student', __name__)

GITHUB_URL_PATTERN = re.compile(r'^https?:\/\/(www\.)?github\.com\/[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+(\/.*)?$', re.IGNORECASE)


def allowed_video_file(filename):
    """Check if uploaded file has a permitted video extension."""
    if not filename or '.' not in filename:
        return False
    ext = filename.rsplit('.', 1)[1].lower()
    allowed = current_app.config.get('ALLOWED_VIDEO_EXTENSIONS', {'mp4', 'mov', 'webm'})
    return ext in allowed


def is_valid_github_url(url):
    """Validate that the provided string is a valid GitHub repository URL."""
    if not url:
        return False
    return bool(GITHUB_URL_PATTERN.match(url.strip()))


def is_valid_google_drive_url(url):
    """Validate that the provided string is a valid Google Drive URL."""
    if not url or not isinstance(url, str):
        return False
    url = url.strip()
    try:
        from urllib.parse import urlparse
        parsed = urlparse(url)
        if parsed.scheme not in ('http', 'https'):
            return False
        netloc = parsed.netloc.lower()
        if not (netloc == 'drive.google.com' or netloc.endswith('.drive.google.com') or
                netloc == 'docs.google.com' or netloc.endswith('.docs.google.com')):
            return False
        path = parsed.path
        query = parsed.query
        if re.search(r'\/file\/d\/[a-zA-Z0-9_-]+', path):
            return True
        if path.startswith('/open') or path.startswith('/uc'):
            if re.search(r'[?&]?id=[a-zA-Z0-9_-]+', query) or 'id=' in query:
                return True
        if re.search(r'\/drive\/folders\/[a-zA-Z0-9_-]+', path):
            return True
        if re.search(r'\/d\/[a-zA-Z0-9_-]+', path):
            return True
        return False
    except Exception:
        return False


ALLOWED_STUDENT_ROLES = {'student', 'employee', 'candidate', 'member', 'intern'}


def get_current_student():
    """Retrieve and validate student profile for current authenticated user."""
    if hasattr(g, 'current_student') and g.current_student:
        return g.current_student

    student = getattr(current_user, 'student_profile', None)
    if not student and current_user.is_authenticated:
        student = Student.query.options(
            joinedload(Student.college),
            joinedload(Student.department),
            joinedload(Student.user)
        ).filter_by(user_id=current_user.id).first()

    if not student and current_user.is_authenticated:
        # Auto-provision or link student profile for authenticated employee
        from app.auth.routes import _ensure_student_profile
        student = _ensure_student_profile(current_user)

    if not student:
        flash('No active employee/student profile linked to your account. Please contact Anti Matrix support.', 'danger')
        abort(403)

    g.current_student = student
    return student


@student_bp.before_request
@login_required
def check_student_role():
    # If authenticated in admin realm, redirect to admin dashboard to preserve strict isolation
    if session.get('auth_realm') == 'admin' and current_user.is_admin_or_staff:
        return redirect(url_for('admin.dashboard'))

    if session.get('auth_realm') == 'employee':
        return

    if current_user.role not in ALLOWED_STUDENT_ROLES:
        flash('Access restricted to enrolled internship employees.', 'danger')
        return redirect(url_for('auth.login'))

    # Establish active employee session realm
    session['auth_realm'] = 'employee'


# ─── Dashboard ────────────────────────────────────────────────────────────────

@student_bp.route('/dashboard')
@login_required
def dashboard():
    student = get_current_student()
    internship = student.active_internship

    # Ensure student has an active internship record
    if not internship:
        from app.services.career_integration import CareerIntegrationService
        app_record = student.applications.order_by(Application.id.desc()).first()
        duration_months = CareerIntegrationService.get_application_duration_months(app_record) if app_record else 1
        plan_code = '3_MONTH_PROFESSIONAL' if duration_months == 3 else '1_MONTH_PROJECT'
        plan = InternshipPlan.query.filter_by(plan_code=plan_code).first() or InternshipPlan.query.first()
        start_dt = datetime.utcnow().strftime('%d %b %Y')
        from dateutil.relativedelta import relativedelta
        from datetime import date
        end_dt = (date.today() + relativedelta(months=duration_months)).strftime('%d %b %Y')
        approved_mentors = get_approved_mentors()
        mentor = approved_mentors[0] if approved_mentors else None
        internship = Internship(
            internship_no=student.student_uid or current_user.employee_id or f"AM-INT-{student.id}",
            student_id=student.id,
            application_id=app_record.id if app_record else None,
            plan_id=plan.id if plan else 1,
            status='ACTIVE',
            start_date=start_dt,
            end_date=end_dt,
            progress_percent=0,
            current_stage='Week 1 Understanding & Setup',
            mentor_id=mentor.id if mentor else None
        )
        db.session.add(internship)
        db.session.commit()

    # Ensure student has an active project assignment (auto-allocate if none exists)
    assignment = internship.active_assignment if internship else None
    if internship and not assignment:
        from app.services.problem_allocation_service import ProblemAllocationService
        duration_months = internship.plan.duration_months if (internship.plan and internship.plan.duration_months) else 1
        app_record = student.applications.first()
        domain = app_record.applied_role if app_record and app_record.applied_role else None
        try:
            allocated_problem, err = ProblemAllocationService.allocate_random_problem(
                college_id=student.college_id,
                duration_months=duration_months,
                domain=domain,
                exclude_student_id=student.id
            )
            if allocated_problem:
                ProblemAllocationService.assign_problem_to_internship(
                    internship=internship,
                    project=allocated_problem
                )
                db.session.commit()
                assignment = internship.active_assignment
        except Exception:
            db.session.rollback()

    milestones = []
    current_milestone = None
    project = None

    if assignment:
        project = assignment.project
        milestones = assignment.weekly_milestones.all()
        current_milestone = assignment.current_milestone

        if milestones:
            m_ids = [m.id for m in milestones]
            all_tasks = WeeklyTask.query.filter(WeeklyTask.milestone_id.in_(m_ids)).all()
            totals = {}
            completed = {}
            for t in all_tasks:
                totals[t.milestone_id] = totals.get(t.milestone_id, 0) + 1
                if t.is_completed:
                    completed[t.milestone_id] = completed.get(t.milestone_id, 0) + 1
            for m in milestones:
                m._preloaded_total_tasks_count = totals.get(m.id, 0)
                m._preloaded_completed_tasks_count = completed.get(m.id, 0)

    upcoming_meeting = Meeting.query.filter_by(
        student_id=student.id,
        status='SCHEDULED'
    ).order_by(Meeting.id.asc()).first()

    deadline_ctx = build_student_deadline_context(
        student=student,
        internship=internship,
        assignment=assignment,
        milestones=milestones
    )
    try:
        sync_deadline_notifications(current_user, deadline_ctx)
    except Exception:
        db.session.rollback()

    notifications = current_user.notifications.limit(5).all()
    progress_percent = assignment.progress_percent if assignment else 0

    is_eligible = internship.is_eligible_for_payment if internship else False
    is_paid = internship.is_payment_verified if internship else False
    fee_breakdown = internship.completion_fee_breakdown if internship else None
    fee = fee_breakdown['total_amount'] if fee_breakdown else 234.82
    payment_status = internship.payment_status_state if internship else 'NOT_ELIGIBLE'
    latest_payment = internship.latest_payment_record if internship else None

    return render_template(
        'student/dashboard.html',
        student=student,
        internship=internship,
        assignment=assignment,
        project=project,
        milestones=milestones,
        current_milestone=current_milestone,
        upcoming_meeting=upcoming_meeting,
        notifications=notifications,
        progress_percent=progress_percent,
        is_eligible=is_eligible,
        is_paid=is_paid,
        fee=fee,
        fee_breakdown=fee_breakdown,
        payment_status=payment_status,
        latest_payment=latest_payment,
        deadline_ctx=deadline_ctx
    )


# ─── Project Detail ───────────────────────────────────────────────────────────

@student_bp.route('/project')
@student_bp.route('/project/<int:assignment_id>')
@login_required
def project_detail(assignment_id=None):
    student = get_current_student()
    internship = student.active_internship

    if not internship or not internship.active_assignment:
        flash('No active project has been assigned to your profile yet.', 'warning')
        return redirect(url_for('student.dashboard'))

    assignment = internship.active_assignment

    # IDOR check if explicit assignment_id is passed in URL
    if assignment_id is not None and assignment_id != assignment.id:
        requested = ProjectAssignment.query.get_or_404(assignment_id)
        if requested.internship.student_id != student.id:
            abort(403)
        assignment = requested

    milestones = assignment.weekly_milestones.all()
    if milestones:
        m_ids = [m.id for m in milestones]
        all_tasks = WeeklyTask.query.filter(WeeklyTask.milestone_id.in_(m_ids)).all()
        totals = {}
        completed = {}
        for t in all_tasks:
            totals[t.milestone_id] = totals.get(t.milestone_id, 0) + 1
            if t.is_completed:
                completed[t.milestone_id] = completed.get(t.milestone_id, 0) + 1
        for m in milestones:
            m._preloaded_total_tasks_count = totals.get(m.id, 0)
            m._preloaded_completed_tasks_count = completed.get(m.id, 0)

    return render_template(
        'student/project_detail.html',
        student=student,
        internship=internship,
        assignment=assignment,
        project=assignment.project,
        milestones=milestones
    )


# ─── Weekly Progress ──────────────────────────────────────────────────────────

@student_bp.route('/weekly-progress')
@login_required
def weekly_progress():
    student = get_current_student()
    internship = student.active_internship

    if not internship or not internship.active_assignment:
        flash('No active project roadmap found.', 'warning')
        return redirect(url_for('student.dashboard'))

    assignment = internship.active_assignment
    milestones = assignment.weekly_milestones.all() if assignment else []

    if milestones:
        m_ids = [m.id for m in milestones]
        all_tasks = WeeklyTask.query.filter(WeeklyTask.milestone_id.in_(m_ids)).all()
        totals = {}
        completed = {}
        for t in all_tasks:
            totals[t.milestone_id] = totals.get(t.milestone_id, 0) + 1
            if t.is_completed:
                completed[t.milestone_id] = completed.get(t.milestone_id, 0) + 1
        for m in milestones:
            m._preloaded_total_tasks_count = totals.get(m.id, 0)
            m._preloaded_completed_tasks_count = completed.get(m.id, 0)

    deadline_ctx = build_student_deadline_context(
        student=student,
        internship=internship,
        assignment=assignment,
        milestones=milestones
    )

    return render_template(
        'student/weekly_progress.html',
        student=student,
        internship=internship,
        assignment=assignment,
        milestones=milestones,
        deadline_ctx=deadline_ctx
    )


# ─── Week Detail & Tasks ──────────────────────────────────────────────────────

@student_bp.route('/week/<int:milestone_id>')
@login_required
def week_detail(milestone_id):
    student = get_current_student()
    milestone = WeeklyMilestone.query.get_or_404(milestone_id)

    # Strict IDOR ownership check
    if milestone.assignment.internship.student_id != student.id:
        abort(403)

    tasks = milestone.tasks.all()
    submissions = milestone.submissions.order_by(WeeklySubmission.id.desc()).all()
    latest_submission = milestone.latest_submission
    meeting = Meeting.query.filter_by(milestone_id=milestone.id).first()

    return render_template(
        'student/week_detail.html',
        student=student,
        internship=milestone.assignment.internship,
        assignment=milestone.assignment,
        project=milestone.assignment.project,
        milestone=milestone,
        tasks=tasks,
        submissions=submissions,
        latest_submission=latest_submission,
        meeting=meeting
    )


@student_bp.route('/week/<int:milestone_id>/task/<int:task_id>/toggle', methods=['POST'])
@login_required
def toggle_task(milestone_id, task_id):
    student = get_current_student()
    milestone = WeeklyMilestone.query.get_or_404(milestone_id)

    if milestone.assignment.internship.student_id != student.id:
        abort(403)

    task = WeeklyTask.query.filter_by(id=task_id, milestone_id=milestone.id).first_or_404()
    task.is_completed = not task.is_completed
    db.session.commit()

    if request.is_json or request.headers.get('Accept') == 'application/json' or request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        return jsonify({
            'success': True,
            'task_id': task.id,
            'is_completed': task.is_completed,
            'all_completed': milestone.all_tasks_completed,
            'completed_count': milestone.completed_tasks_count,
            'total_count': milestone.total_tasks_count
        })
    return redirect(url_for('student.week_detail', milestone_id=milestone.id))


# ─── Milestone Submission ────────────────────────────────────────────────────

@student_bp.route('/submissions/submit/<int:milestone_id>', methods=['POST'])
@login_required
def submit_milestone(milestone_id):
    student = get_current_student()
    milestone = WeeklyMilestone.query.get_or_404(milestone_id)

    # Strict IDOR check
    if milestone.assignment.internship.student_id != student.id:
        abort(403)

    # Verify milestone is active / unlocked
    if milestone.status in ['LOCKED', 'COMPLETED', 'APPROVED']:
        flash('This week is not in a submittable state.', 'danger')
        return redirect(url_for('student.week_detail', milestone_id=milestone.id))

    # Duplicate submission protection
    if milestone.status in ['UNDER_REVIEW', 'SUBMITTED']:
        flash('A submission is already currently under review for this week. Please await evaluation.', 'warning')
        return redirect(url_for('student.week_detail', milestone_id=milestone.id))

    # 1. Require all tasks to be completed
    if not milestone.all_tasks_completed:
        flash('Complete all required tasks before submitting your work.', 'danger')
        return redirect(url_for('student.week_detail', milestone_id=milestone.id))

    # 2. Validate GitHub URL
    github_url = request.form.get('github_url', '').strip() or request.form.get('repo_url', '').strip()
    if not github_url or not is_valid_github_url(github_url):
        flash('Please provide a valid GitHub repository URL (e.g. https://github.com/username/project).', 'danger')
        return redirect(url_for('student.week_detail', milestone_id=milestone.id))

    # 3. Validate Demo Video Google Drive URL
    demo_video_url = request.form.get('demo_video_url', '').strip() or request.form.get('demo_video', '').strip()
    if not demo_video_url:
        flash('Demo video Google Drive link is required.', 'danger')
        return redirect(url_for('student.week_detail', milestone_id=milestone.id))

    if not is_valid_google_drive_url(demo_video_url):
        flash('Please provide a valid Google Drive demo video link.', 'danger')
        return redirect(url_for('student.week_detail', milestone_id=milestone.id))

    submission_notes = request.form.get('submission_notes', '').strip()

    try:
        # Create submission record (preserving full history and reusing existing database fields)
        sub = WeeklySubmission(
            milestone_id=milestone.id,
            student_id=student.id,
            github_url=github_url,
            repo_url=github_url,
            demo_video_url=demo_video_url,
            demo_video_path=demo_video_url,
            file_path=demo_video_url,
            submission_notes=submission_notes,
            status='UNDER_REVIEW',
            submitted_at=datetime.utcnow()
        )
        db.session.add(sub)

        # Update milestone status
        milestone.status = 'UNDER_REVIEW'
        milestone.assignment.internship.update_progress()

        # Notification for student
        notif = Notification(
            user_id=current_user.id,
            title=f"Week {milestone.week_number} Submitted for Verification",
            message=f"Your deliverables for Week {milestone.week_number} ({milestone.title}) were submitted successfully and are under evaluation.",
            type='SUCCESS',
            link=url_for('student.week_detail', milestone_id=milestone.id)
        )
        db.session.add(notif)
        db.session.commit()

        flash(f'Week {milestone.week_number} submitted for verification successfully! Your submission is now UNDER REVIEW.', 'success')
    except Exception as e:
        db.session.rollback()
        flash(f'An error occurred while processing your submission: {str(e)}', 'danger')

    return redirect(url_for('student.week_detail', milestone_id=milestone.id))


# ─── Protected Video Stream ───────────────────────────────────────────────────

@student_bp.route('/employee/submission/<int:sub_id>/video')
@login_required
def stream_submission_video(sub_id):
    """Securely stream demo video for the owning employee only."""
    student = get_current_student()
    sub = WeeklySubmission.query.get_or_404(sub_id)

    # Strict ownership check (IDOR protection)
    if sub.student_id != student.id:
        abort(403)

    filename = sub.demo_video_url or sub.demo_video_path or sub.file_path
    if not filename:
        abort(404)

    # Redirect directly if Google Drive URL or HTTP URL
    if filename.startswith(('http://', 'https://')) or 'drive.google.com' in filename:
        return redirect(filename)

    upload_folder = current_app.config.get('VIDEO_UPLOAD_FOLDER')
    full_path = os.path.join(upload_folder, filename)

    if not os.path.exists(full_path):
        abort(404)

    # Determine mimetype
    ext = filename.rsplit('.', 1)[-1].lower() if '.' in filename else ''
    mimetype = 'video/mp4'
    if ext == 'webm':
        mimetype = 'video/webm'
    elif ext == 'mov':
        mimetype = 'video/quicktime'

    return send_file(full_path, mimetype=mimetype, conditional=True)


# ─── Other Student Views ──────────────────────────────────────────────────────

@student_bp.route('/submissions')
@login_required
def submissions():
    student = get_current_student()
    submissions_list = WeeklySubmission.query.filter_by(
        student_id=student.id
    ).order_by(WeeklySubmission.id.desc()).all()

    return render_template(
        'student/submissions.html',
        student=student,
        submissions=submissions_list
    )


@student_bp.route('/meetings')
@login_required
def meetings():
    student = get_current_student()
    meetings_list = Meeting.query.filter_by(
        student_id=student.id
    ).order_by(Meeting.id.desc()).all()

    return render_template(
        'student/meetings.html',
        student=student,
        meetings=meetings_list
    )


@student_bp.route('/notifications')
@login_required
def notifications():
    student = get_current_student()
    all_notifs = current_user.notifications.all()
    return render_template('student/notifications.html', student=student, notifications=all_notifs)


@student_bp.route('/notifications/mark-all-read', methods=['POST'])
@login_required
def mark_all_read():
    current_user.notifications.filter_by(is_read=False).update({'is_read': True})
    db.session.commit()
    flash('All notifications marked as read.', 'info')
    return redirect(url_for('student.notifications'))


@student_bp.route('/documents')
@login_required
def documents():
    student = get_current_student()
    internship = student.active_internship
    is_eligible = internship.is_eligible_for_payment if internship else False
    is_paid = internship.is_payment_verified if internship else False
    fee_breakdown = internship.completion_fee_breakdown if internship else None
    fee = fee_breakdown['total_amount'] if fee_breakdown else 234.82
    payment_status = internship.payment_status_state if internship else 'NOT_ELIGIBLE'
    latest_payment = internship.latest_payment_record if internship else None

    cert_verification = internship.verification if internship else None
    cert_issued_doc = (
        internship.issued_documents.filter_by(doc_type='CERTIFICATE').first()
        if internship else None
    )
    exp_issued_doc = (
        internship.issued_documents.filter_by(doc_type='EXPERIENCE_LETTER').first()
        if internship else None
    )
    offer_issuance = getattr(student.user, 'candidate_issuance', None) if student and student.user else None

    return render_template(
        'student/documents.html',
        student=student,
        internship=internship,
        is_eligible=is_eligible,
        is_paid=is_paid,
        fee=fee,
        fee_breakdown=fee_breakdown,
        payment_status=payment_status,
        latest_payment=latest_payment,
        cert_verification=cert_verification,
        cert_issued_doc=cert_issued_doc,
        exp_issued_doc=exp_issued_doc,
        offer_issuance=offer_issuance
    )


# ─── Post-Completion Payment Routes ──────────────────────────────────────────

@student_bp.route('/payment/claim-certificate', methods=['GET', 'POST'])
@login_required
def claim_certificate():
    """
    Secure Two-Application External Payment Handoff Initiator.
    Called when student clicks 'Claim Certificate'.
    Strictly verifies:
    1. Student is authenticated.
    2. Active internship exists.
    3. All milestones are 100% completed and reviewed.
    4. Admin has explicitly approved completion.
    5. If already paid, redirects directly to unlocked documents.
    Generates a cryptographically random, single-use, 10-minute handoff token
    and redirects the student to the approved payment domain (https://antimatrix.co.in).
    """
    student = get_current_student()
    internship = student.active_internship

    if not internship:
        if request.is_json or request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return jsonify({'success': False, 'error': 'No active internship record found.'}), 404
        flash('No active internship record found.', 'warning')
        return redirect(url_for('student.dashboard'))

    # If already verified paid, redirect directly to unlocked credentials
    if internship.is_payment_verified:
        if request.is_json or request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return jsonify({
                'success': True,
                'already_paid': True,
                'redirect_url': url_for('student.documents')
            })
        flash('Your completion fee has already been paid and verified. Your certificates are unlocked!', 'info')
        return redirect(url_for('student.documents'))

    # Strict payment eligibility guard
    if not internship.is_eligible_for_payment:
        msg = 'Certificate claim is not available. Completion payment becomes accessible only after all milestones are completed, reviewed, and explicitly approved by an administrator.'
        if request.is_json or request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return jsonify({'success': False, 'error': msg}), 403
        flash(msg, 'warning')
        return redirect(url_for('student.dashboard'))

    # Create cryptographic single-use handoff
    res = ExternalPaymentService.create_handoff(student=student, internship=internship)
    if not res.get('success'):
        err_msg = res.get('error', 'Unable to initiate payment handoff. Please try again.')
        if request.is_json or request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return jsonify(res), 400
        flash(err_msg, 'danger')
        return redirect(url_for('student.dashboard'))

    # Return JSON or redirect to antimatrix.co.in
    if request.is_json or request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        return jsonify(res), 200

    return redirect(res['redirect_url'])


@student_bp.route('/payment/return', methods=['GET'])
def payment_return():
    """
    Return landing URL after student completes or exits payment on https://antimatrix.co.in.
    Redirects student to documents page once authenticated.
    """
    if current_user.is_authenticated and getattr(current_user, 'role', '') == 'student':
        student = get_current_student()
        internship = student.active_internship if student else None
        if internship and internship.is_payment_verified:
            flash('Payment verified successfully! Your official certificate and credentials have been unlocked.', 'success')
        else:
            flash('Thank you. If your payment was completed, your credentials will unlock automatically once confirmed.', 'info')
        return redirect(url_for('student.documents'))

    flash('Payment process complete. Please sign in to access your issued credentials.', 'info')
    return redirect(url_for('auth.login', next=url_for('student.documents')))


@student_bp.route('/payment/checkout')
@login_required
def payment_checkout():
    """
    Hosted Cashfree Payment Checkout page.
    Strictly blocked until all 4 eligibility conditions are fulfilled.
    When two-application external handoff is active (production), never initializes
    Cashfree Web SDK on intern.antimatrix.co.in; redirects to claim_certificate.
    """
    student = get_current_student()
    internship = student.active_internship

    if not internship:
        flash('No active internship record found.', 'warning')
        return redirect(url_for('student.dashboard'))

    # Strict payment eligibility guard
    if not internship.is_eligible_for_payment:
        flash('Payment is not available. Completion payment becomes accessible only after all milestones are completed, reviewed, and explicitly approved by an administrator.', 'warning')
        return redirect(url_for('student.dashboard'))

    # If already verified paid, redirect directly to unlocked credentials
    if internship.is_payment_verified:
        flash('Your completion fee has already been paid and verified. Your certificates are unlocked!', 'info')
        return redirect(url_for('student.documents'))

    if current_app.config.get('USE_EXTERNAL_PAYMENT_HANDOFF', True):
        return redirect(url_for('student.claim_certificate'))

    fee_amount = internship.completion_fee
    latest_payment = internship.latest_payment_record
    cfg = CashfreeService.get_config()

    return render_template(
        'student/payment_checkout.html',
        student=student,
        internship=internship,
        fee_amount=fee_amount,
        latest_payment=latest_payment,
        cf_env='sandbox' if cfg['env'] != 'PROD' else 'production',
        is_simulated=not cfg['is_live_configured']
    )


@student_bp.route('/payment/create-order', methods=['POST'])
@login_required
def payment_create_order():
    """
    Server-side order creation.
    Disabled when external checkout on antimatrix.co.in is active.
    """
    if current_app.config.get('USE_EXTERNAL_PAYMENT_HANDOFF', True):
        return jsonify({
            'success': False,
            'error': 'Checkout must be completed via the authorized Anti-Matrix payment domain.',
            'redirect_url': url_for('student.claim_certificate')
        }), 403

    student = get_current_student()
    internship = student.active_internship

    if not internship:
        return jsonify({'success': False, 'error': 'No active internship found.'}), 404

    return_url = f"{url_for('student.payment_callback', _external=True)}?order_id={{order_id}}"
    res = CashfreeService.create_order(
        student=student,
        internship=internship,
        return_url=return_url
    )

    status_code = 200 if res.get('success') else (400 if not res.get('already_paid') else 200)
    return jsonify(res), status_code


@student_bp.route('/payment/callback')
@login_required
def payment_callback():
    """
    Redirect landing endpoint after Cashfree hosted checkout.
    Independently verifies payment status with Cashfree backend API before granting access.
    """
    student = get_current_student()
    order_id = request.args.get('order_id', '').strip()

    if not order_id:
        flash('Missing order reference from payment gateway.', 'danger')
        return redirect(url_for('student.dashboard'))

    # Independent backend verification
    res = CashfreeService.verify_order_payment(
        order_id=order_id,
        student_id=student.id,
        allow_simulated=True
    )

    if res.get('success') and res.get('payment_status') == 'paid':
        flash('Payment verified successfully! Your official certificate and credentials have been unlocked.', 'success')
        return redirect(url_for('student.documents'))
    else:
        err_msg = res.get('error', 'Payment verification was incomplete or unsuccessful.')
        flash(f'Payment outcome: {err_msg} You can retry payment when ready.', 'warning')
        return redirect(url_for('student.payment_checkout'))


@student_bp.route('/payment/verify/<order_id>', methods=['POST'])
@login_required
def payment_verify_api(order_id):
    """AJAX endpoint for asynchronous frontend checkout status polling."""
    student = get_current_student()
    res = CashfreeService.verify_order_payment(
        order_id=order_id,
        student_id=student.id,
        allow_simulated=True
    )
    if res.get('success') and res.get('payment_status') == 'paid':
        res['redirect_url'] = url_for('student.documents')
    return jsonify(res)


# ─── Certificate & Letter Protected Downloads ────────────────────────────────

@student_bp.route('/documents/download/<doc_type>')
@login_required
def download_document(doc_type):
    """
    Secure backend document download route.
    Strictly verifies payment status before generating or serving files:
    - Rejects unpaid students with 403 Forbidden.
    - Prevents direct URL tampering or bypassing payment.
    """
    student = get_current_student()
    internship = student.active_internship

    if not internship:
        flash('No active internship found.', 'danger')
        abort(404)

    # Strict backend payment protection
    if not internship.is_payment_verified:
        flash('Access Denied: Official certificate and experience credentials require verified completion payment.', 'danger')
        abort(403)

    doc_info = DocumentService.get_document_file_path(doc_type, student, internship)
    if not doc_info:
        flash(f'The requested document ({doc_type}) is not eligible for your internship track.', 'warning')
        abort(404)

    file_path, mimetype, download_name = doc_info
    if not os.path.exists(file_path):
        flash('Document file could not be located. Please contact support.', 'danger')
        abort(404)

    return send_file(
        file_path,
        mimetype=mimetype,
        as_attachment=True,
        download_name=download_name
    )


ALLOWED_PROFILE_YEARS = {'1st Year', '2nd Year', '3rd Year', '4th Year', 'Final Year', '4th Year / Final Year'}


@student_bp.route('/profile', methods=['GET', 'POST'])
@login_required
def profile():
    student = get_current_student()
    internship = student.active_internship
    assignment = internship.active_assignment if internship else None
    colleges = College.query.filter_by(is_active=True).options(joinedload(College.departments)).order_by(College.name).all()

    if request.method == 'POST':
        from sqlalchemy import func

        # 1. College (accepts typed name or selected ID)
        college = None
        college_id_raw = str(request.form.get('college_id', '')).strip()
        college_name = (request.form.get('college') or request.form.get('college_name') or '').strip()

        try:
            college_id = int(college_id_raw) if college_id_raw else 0
        except (ValueError, TypeError):
            college_id = 0

        if college_id > 0:
            college = db.session.get(College, college_id)

        if not college and college_name:
            college = College.query.filter(func.lower(College.name) == college_name.lower()).first()
            if not college:
                college = College.query.filter(College.name.ilike(f"%{college_name}%")).first()
            if not college:
                college = College.query.filter_by(code='OTHER-COLLEGE').first() or \
                          College.query.filter(College.name.ilike('%Other%')).first()

        if not college or not college.is_active:
            flash('Please select a valid College / Institution from the list.', 'danger')
            return render_template(
                'student/profile.html',
                student=student,
                internship=internship,
                assignment=assignment,
                colleges=colleges
            )

        # 2. Department (accepts typed name or selected ID)
        dept = None
        dept_id_raw = str(request.form.get('department_id', '')).strip()
        dept_name = (request.form.get('department') or request.form.get('department_name') or '').strip()

        try:
            department_id = int(dept_id_raw) if dept_id_raw else 0
        except (ValueError, TypeError):
            department_id = 0

        if department_id > 0:
            candidate_dept = db.session.get(Department, department_id)
            if candidate_dept and candidate_dept.college_id == college.id and candidate_dept.is_active:
                dept = candidate_dept

        if not dept and dept_name:
            dept = Department.query.filter_by(college_id=college.id).filter(
                func.lower(Department.name) == dept_name.lower()
            ).first()
            if not dept:
                dept = Department.query.filter(
                    Department.college_id == college.id,
                    Department.name.ilike(f"%{dept_name}%")
                ).first()
            if not dept:
                dept = Department.query.filter_by(college_id=college.id, name='Other').first() or \
                       Department.query.filter_by(college_id=college.id).first()

        if not dept or not dept.is_active or dept.college_id != college.id:
            flash('Please select a valid Academic Department for the selected college.', 'danger')
            return render_template(
                'student/profile.html',
                student=student,
                internship=internship,
                assignment=assignment,
                colleges=colleges
            )

        # 3. Current Year (accepts selection or typed value with normalization)
        current_year = request.form.get('current_year', '').strip()
        year_mapping = {
            '1': '1st Year', '1st': '1st Year', '1st year': '1st Year',
            '2': '2nd Year', '2nd': '2nd Year', '2nd year': '2nd Year',
            '3': '3rd Year', '3rd': '3rd Year', '3rd year': '3rd Year',
            '4': '4th Year', '4th': '4th Year', '4th year': '4th Year',
            'final': 'Final Year', 'final year': 'Final Year'
        }
        if current_year.lower() in year_mapping:
            current_year = year_mapping[current_year.lower()]

        if current_year not in ALLOWED_PROFILE_YEARS:
            flash('Please select a valid Current Year from the options.', 'danger')
            return render_template(
                'student/profile.html',
                student=student,
                internship=internship,
                assignment=assignment,
                colleges=colleges
            )

        # 4. Mobile Number
        raw_phone = request.form.get('mobile_number', '').strip()
        clean_phone = re.sub(r'[\s\-\(\)]', '', raw_phone)
        if not re.match(r'^\+?[0-9]{10,15}$', clean_phone):
            flash('Please enter a valid mobile number (10–15 digits, optional + prefix).', 'danger')
            return render_template(
                'student/profile.html',
                student=student,
                internship=internship,
                assignment=assignment,
                colleges=colleges
            )

        # Update ONLY the candidate's editable profile fields
        student.college_id = college.id
        student.department_id = dept.id
        student.current_year = current_year
        if student.user:
            student.user.phone = raw_phone
        current_user.phone = raw_phone
        student.profile_completed = True

        db.session.commit()
        flash('Profile updated successfully.', 'success')
        return redirect(url_for('student.profile'))

    return render_template(
        'student/profile.html',
        student=student,
        internship=internship,
        assignment=assignment,
        colleges=colleges
    )


@student_bp.route('/profile/skip-onboarding', methods=['POST'])
@login_required
def skip_profile_onboarding():
    """Dismisses the first-time profile prompt without modifying any profile records."""
    student = get_current_student()
    student.profile_completed = True
    db.session.commit()
    if request.is_json:
        return jsonify({'success': True})
    return redirect(url_for('student.dashboard'))

