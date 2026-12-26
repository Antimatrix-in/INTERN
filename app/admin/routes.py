import os
import json
import random
import string
import logging
from datetime import datetime, timedelta
from flask import Blueprint, render_template, redirect, url_for, flash, request, abort, jsonify, current_app, send_file, session
from flask_login import login_required, current_user
from sqlalchemy.orm import joinedload, contains_eager
from app.extensions import db
from app.models import (
    User, Student, Internship, Project, ProjectAssignment, ProjectWeek, ProjectTask,
    WeeklyMilestone, WeeklyTask, WeeklySubmission, Meeting, Notification,
    AuditLog, Application, Payment, College, Department, InternshipPlan, Evaluation,
    TaskImportHistory, Employee, CandidateAccountIssuance
)
from app.services.mentor_service import get_approved_mentors, is_approved_mentor, APPROVED_MENTOR_EMAILS

logger = logging.getLogger(__name__)

admin_bp = Blueprint('admin', __name__, url_prefix='/admin')


# ─── Helpers ──────────────────────────────────────────────────────────────────

def generate_next_employee_id():
    """Generate the next sequential AM-INT-XXXX employee ID."""
    users = User.query.filter(User.employee_id.like('AM-INT-%')).all()
    max_num = 0
    for u in users:
        try:
            num = int(u.employee_id.split('-')[-1])
            if num > max_num:
                max_num = num
        except (ValueError, IndexError):
            pass
    return f'AM-INT-{max_num + 1:04d}'


def generate_temp_password():
    """Generate a secure temporary password in format AM@XXXXXX."""
    chars = string.ascii_letters + string.digits
    suffix = ''.join(random.choices(chars, k=6))
    return f'AM@{suffix}'


def require_admin_role():
    """Check that the current user is admin/staff. Returns 403 response if not."""
    if not current_user.is_authenticated or not current_user.is_admin_or_staff or session.get('auth_realm') == 'employee':
        flash('Access restricted to ANTI MATRIX Administrators and Staff.', 'danger')
        abort(403)


# ─── Auth Guard ───────────────────────────────────────────────────────────────

@admin_bp.before_request
@login_required
def require_admin():
    # 1. Any session established through employee authentication is strictly denied
    if session.get('auth_realm') == 'employee':
        if (request.path.startswith('/admin/upload-tasks') or 
            request.path.startswith('/admin/api/') or
            request.is_json or 
            'application/json' in request.headers.get('Accept', '') or 
            request.headers.get('X-Requested-With') == 'XMLHttpRequest'):
            return jsonify({
                'success': False,
                'valid': False,
                'errors': ['Access restricted to ANTI MATRIX Administrators and Staff. Employees cannot access administrative areas.'],
                'error': 'Access restricted to ANTI MATRIX Administrators and Staff.'
            }), 403
        flash('Access restricted to ANTI MATRIX Administrators and Staff. Employees cannot access administrative areas.', 'danger')
        abort(403)

    # 2. Reject if user does not have administrator or staff privileges
    if not current_user.is_admin_or_staff:
        if (request.path.startswith('/admin/upload-tasks') or 
            request.path.startswith('/admin/api/') or
            request.is_json or 
            'application/json' in request.headers.get('Accept', '') or 
            request.headers.get('X-Requested-With') == 'XMLHttpRequest'):
            return jsonify({
                'success': False,
                'valid': False,
                'errors': ['Access restricted to ANTI MATRIX Administrators and Staff.'],
                'error': 'Access restricted to ANTI MATRIX Administrators and Staff.'
            }), 403
        flash('Access restricted to ANTI MATRIX Administrators and Staff.', 'danger')
        abort(403)

    # 3. Ensure active admin session realm
    if session.get('auth_realm') != 'admin':
        session['auth_realm'] = 'admin'


# ─── Dashboard ────────────────────────────────────────────────────────────────

@admin_bp.route('/dashboard')
@login_required
def dashboard():
    qa_emails = {'test.completion@antimatrix.co.in'}
    qa_uids = {'AM-TEST-0001'}
    total_employees = Student.query.join(User, Student.user_id == User.id).filter(
        ~Student.student_uid.in_(qa_uids),
        ~User.email.in_(qa_emails),
    ).count()
    active_interns = Internship.query.join(Student, Internship.student_id == Student.id).join(User, Student.user_id == User.id).filter(
        Internship.status == 'ACTIVE',
        ~Student.student_uid.in_(qa_uids),
        ~User.email.in_(qa_emails),
    ).count()
    total_projects = Project.query.count()
    assigned_projects = ProjectAssignment.query.count()
    pending_submissions = WeeklySubmission.query.filter_by(status='SUBMITTED').count()
    scheduled_meetings = Meeting.query.filter_by(status='SCHEDULED').count()

    recent_students = Student.query.options(
        joinedload(Student.user)
    ).order_by(Student.id.desc()).limit(8).all()
    
    if recent_students:
        recent_student_ids = [s.id for s in recent_students]
        internships = Internship.query.filter(
            Internship.student_id.in_(recent_student_ids),
            Internship.status == 'ACTIVE'
        ).order_by(Internship.id.desc()).all()
        intern_map = {}
        for intern in internships:
            if intern.student_id not in intern_map:
                intern_map[intern.student_id] = intern
        for s in recent_students:
            s._preloaded_active_internship = intern_map.get(s.id)

    pending_sub_list = WeeklySubmission.query.options(
        joinedload(WeeklySubmission.student).joinedload(Student.user),
        joinedload(WeeklySubmission.milestone).joinedload(WeeklyMilestone.assignment).joinedload(ProjectAssignment.project)
    ).filter_by(status='SUBMITTED').order_by(WeeklySubmission.id.desc()).limit(6).all()

    return render_template(
        'admin/dashboard.html',
        total_employees=total_employees,
        active_interns=active_interns,
        total_projects=total_projects,
        assigned_projects=assigned_projects,
        pending_submissions=pending_submissions,
        scheduled_meetings=scheduled_meetings,
        recent_students=recent_students,
        pending_sub_list=pending_sub_list
    )


# ─── Application ID Lookup API ────────────────────────────────────────────────

@admin_bp.route('/api/application/<app_id>')
@login_required
def api_application_lookup(app_id):
    """Server-side AJAX endpoint: look up a career application by its Application ID."""
    from app.services.career_integration import CareerIntegrationService
    from app.services.problem_allocation_service import ProblemAllocationService

    app = CareerIntegrationService.get_application_by_id(app_id)
    if not app:
        return jsonify({'success': False, 'error': 'Application ID not found.'}), 404

    # Validate application status
    app_status = (app.status or '').upper()
    if app_status in ['REJECTED', 'CANCELLED']:
        return jsonify({'success': False, 'error': 'Application has been rejected or cancelled.'}), 400

    # Validate payment status
    has_payment = False
    if app.payments.filter(
        (Payment.status.in_(['paid', 'PAID', 'SUCCESS', 'SUCCESSFUL', 'COMPLETED', 'completed'])) |
        (Payment.payment_status.in_(['paid', 'PAID', 'SUCCESS', 'SUCCESSFUL', 'COMPLETED', 'completed']))
    ).first():
        has_payment = True
    elif app_status in ['APPROVED', 'PAID', 'SUCCESS', 'VERIFIED']:
        has_payment = True

    if not has_payment:
        return jsonify({'success': False, 'error': 'Payment has not been completed for this application.'}), 400

    # Determine duration from application source of truth
    duration_months = CareerIntegrationService.get_application_duration_months(app)
    duration_str = f"{duration_months} Month{'s' if duration_months > 1 else ''}"
    plan_code = '3_MONTH_PROFESSIONAL' if duration_months == 3 else '1_MONTH_PROJECT'

    # College resolution
    college_obj = None
    if app.college_name:
        college_obj = College.query.filter(College.name.ilike(f"%{app.college_name.strip()}%")).first()
    if not college_obj:
        college_obj = College.query.filter_by(code='OTHER-COLLEGE').first() or College.query.first()

    # Check if already converted / employee exists
    student, user = CareerIntegrationService.get_employee_by_application_id(app.application_no)
    if app.is_converted_to_employee or student:
        emp_id = app.converted_employee_id or (user.employee_id if user else (student.student_uid if student else ''))
        username_val = user.email if user else (app.candidate_email or '')
        assigned_proj = student.active_internship.active_assignment.project if (student and student.active_internship and student.active_internship.active_assignment) else None

        return jsonify({
            'success': True,
            'already_exists': True,
            'message': 'Employee already exists.',
            'application_no': app.application_no,
            'candidate_name': app.candidate_name or (user.full_name if user else ''),
            'candidate_email': app.candidate_email or (user.email if user else ''),
            'candidate_phone': app.candidate_phone or '',
            'college_name': app.college_name or (student.college.name if student and student.college else ''),
            'department_name': app.department_name or (student.department.name if student and student.department else ''),
            'course': app.course or (student.degree if student else (app.department_name or 'Engineering')),
            'applied_role': app.applied_role or 'Intern',
            'duration': duration_str,
            'duration_months': duration_months,
            'duration_plan': plan_code,
            'payment_status': 'SUCCESS',
            'status': 'APPROVED',
            'employee_id': emp_id,
            'username': username_val,
            'student_id': student.id if student else None,
            'problem_id': assigned_proj.project_code if assigned_proj else None,
            'problem_title': assigned_proj.title if assigned_proj else None
        }), 200

    # Look up eligible problems for this college & duration pool
    eligible_problems = ProblemAllocationService.get_eligible_problems(
        college_id=college_obj.id if college_obj else 1,
        duration_months=duration_months,
        domain=app.applied_role
    )

    allocated_preview = None
    allocation_warning = None
    if eligible_problems:
        p_preview = eligible_problems[0]
        allocated_preview = {
            'problem_id': p_preview.project_code,
            'title': p_preview.title,
            'domain': p_preview.domain,
            'duration': f"{p_preview.duration_months} Month{'s' if p_preview.duration_months > 1 else ''}",
            'available_pool_count': len(eligible_problems)
        }
    else:
        allocation_warning = f"No available {duration_months} Month problem for {college_obj.name if college_obj else 'this college'}. Please upload another {duration_months} Month problem before creating this employee."

    username_val = app.candidate_email or ''
    return jsonify({
        'success': True,
        'already_exists': False,
        'application_no': app.application_no,
        'candidate_name': app.candidate_name or '',
        'candidate_email': app.candidate_email or '',
        'candidate_phone': app.candidate_phone or '',
        'candidate_dob': app.candidate_dob or '',
        'candidate_gender': app.candidate_gender or '',
        'college_name': app.college_name or (college_obj.name if college_obj else ''),
        'department_name': app.department_name or '',
        'course': app.course or (app.department_name or 'Engineering'),
        'year_of_study': app.year_of_study or '',
        'roll_number': app.roll_number or '',
        'applied_role': app.applied_role or 'Intern',
        'duration': duration_str,
        'duration_months': duration_months,
        'duration_plan': plan_code,
        'payment_status': 'SUCCESS',
        'status': 'APPROVED',
        'employee_id': app.converted_employee_id or 'Generated on Creation',
        'username': username_val,
        'city': app.city or '',
        'state': app.state or '',
        'aadhaar_masked': app.aadhaar_masked or '',
        'allocated_problem_preview': allocated_preview,
        'allocation_warning': allocation_warning
    })


# ─── Employee Directory ───────────────────────────────────────────────────────

@admin_bp.route('/employees')
@login_required
def employees_list():
    query = request.args.get('q', '').strip()
    duration = request.args.get('duration', '').strip()
    status_filter = request.args.get('status', '').strip().lower()
    department_filter = request.args.get('department', '').strip()
    project_status_filter = request.args.get('project_status', '').strip().lower()
    progress_filter = request.args.get('progress', '').strip()
    page = max(1, request.args.get('page', 1, type=int) or 1)
    per_page = min(100, max(5, request.args.get('per_page', 25, type=int) or 25))

    non_employee_roles = ['super_admin', 'admin', 'mentor', 'hr', 'evaluator']

    # Base employee query strictly excluding admin/mentor/staff accounts
    base_emp_query = Student.query.options(
        joinedload(Student.user),
        joinedload(Student.college),
        joinedload(Student.department)
    ).join(User, Student.user_id == User.id)\
        .filter(
            User.is_active == True,
            User.role.notin_(non_employee_roles)
        )

    students_query = base_emp_query\
        .join(Internship, Internship.student_id == Student.id)\
        .outerjoin(InternshipPlan, Internship.plan_id == InternshipPlan.id)

    if status_filter == 'active':
        students_query = students_query.filter(Internship.status == 'ACTIVE')
    elif status_filter == 'completed':
        students_query = students_query.filter(Internship.status == 'COMPLETED')
    elif status_filter == 'on_hold':
        students_query = students_query.filter(Internship.status == 'ON_HOLD')
    elif status_filter in ('awaiting_allocation', 'pending_allocation'):
        students_query = students_query.filter(Internship.allocation_status.in_(['PENDING_ALLOCATION', 'AWAITING_ALLOCATION']))
    else:
        students_query = students_query.filter(Internship.status.in_(['ACTIVE', 'COMPLETED', 'ON_HOLD']))

    if duration in ['1', '3']:
        students_query = students_query.filter(InternshipPlan.duration_months == int(duration))

    if query:
        search = f'%{query}%'
        students_query = students_query.join(College, Student.college_id == College.id, isouter=True)\
            .join(Application, Application.student_id == Student.id, isouter=True)\
            .filter(
                db.or_(
                    User.full_name.ilike(search),
                    User.email.ilike(search),
                    User.login_user_id.ilike(search),
                    User.employee_id.ilike(search),
                    Student.student_uid.ilike(search),
                    Student.roll_number.ilike(search),
                    College.name.ilike(search),
                    Application.application_no.ilike(search)
                )
            )

    all_matching_students = students_query.order_by(Student.id.desc()).all()

    # Deduplicate in case a student has multiple applications joined
    seen_sids = set()
    unique_students = []
    for s in all_matching_students:
        if s.id not in seen_sids:
            seen_sids.add(s.id)
            unique_students.append(s)

    # Batch-load internships, assignments, milestones, payments, applications, and issuances
    from app.models import CandidateAccountIssuance, WeeklyMilestone
    from app.services.problem_allocation_service import ProblemAllocationService

    department_options = set()
    if unique_students:
        student_ids = [s.id for s in unique_students]
        internships = Internship.query.options(
            joinedload(Internship.plan),
            joinedload(Internship.mentor),
        ).filter(
            Internship.student_id.in_(student_ids),
            Internship.status.in_(['ACTIVE', 'COMPLETED', 'ON_HOLD'])
        ).order_by(Internship.id.desc()).all()

        internship_map = {}
        for intern in internships:
            if intern.student_id not in internship_map:
                internship_map[intern.student_id] = intern

        internship_ids = [intern.id for intern in internship_map.values()]
        issuances = CandidateAccountIssuance.query.filter(
            CandidateAccountIssuance.student_id.in_(student_ids)
        ).all()
        issuance_by_student = {c.student_id: c for c in issuances}

        assignment_map = {}
        milestones_by_assign = {}
        payment_map = {}
        if internship_ids:
            assignments = ProjectAssignment.query.options(
                joinedload(ProjectAssignment.project)
            ).filter(
                ProjectAssignment.internship_id.in_(internship_ids),
                ProjectAssignment.status != 'REASSIGNED',
                db.or_(ProjectAssignment.is_active == True, ProjectAssignment.is_active.is_(None)),
            ).order_by(ProjectAssignment.id.desc()).all()

            for assign in assignments:
                if assign.internship_id not in assignment_map:
                    assignment_map[assign.internship_id] = assign

            assign_ids = [a.id for a in assignment_map.values()]
            if assign_ids:
                all_milestones = WeeklyMilestone.query.filter(
                    WeeklyMilestone.assignment_id.in_(assign_ids)
                ).all()
                for m in all_milestones:
                    milestones_by_assign.setdefault(m.assignment_id, []).append(m)

            payments = Payment.query.filter(
                Payment.internship_id.in_(internship_ids)
            ).order_by(Payment.id.desc()).all()
            for p in payments:
                if p.internship_id not in payment_map:
                    payment_map[p.internship_id] = p

            for intern in internship_map.values():
                assign = assignment_map.get(intern.id)
                intern._preloaded_active_assignment = assign
                intern._preloaded_latest_payment = payment_map.get(intern.id)
                ms = milestones_by_assign.get(assign.id, []) if assign else []
                completed_ms = sum(1 for m in ms if m.status in ['COMPLETED', 'APPROVED'])
                total_ms = len(ms)
                intern._completed_milestones = completed_ms
                intern._total_milestones = total_ms
                intern._calc_progress = int((completed_ms / total_ms) * 100) if total_ms else (intern.progress_percent or 0)
                intern._work_started = ProblemAllocationService.has_work_started(assign) if assign else False

        applications = Application.query.filter(
            Application.student_id.in_(student_ids)
        ).order_by(Application.id.desc()).all()
        app_map = {}
        for app_rec in applications:
            if app_rec.student_id not in app_map:
                app_map[app_rec.student_id] = app_rec

        for s in unique_students:
            s._preloaded_active_internship = internship_map.get(s.id)
            s._preloaded_application = app_map.get(s.id)
            s._issuance_rec = issuance_by_student.get(s.id)
            intern = s._preloaded_active_internship
            dom = (
                (intern.domain if intern and intern.domain else None)
                or (s._issuance_rec.department if s._issuance_rec and s._issuance_rec.department else None)
                or (s._preloaded_application.applied_role if s._preloaded_application and s._preloaded_application.applied_role else None)
                or (s.department.name if s.department else None)
                or 'General'
            )
            s._domain_label = dom
            s._role_label = (
                (s._issuance_rec.offered_role if s._issuance_rec and s._issuance_rec.offered_role else None)
                or (s._preloaded_application.applied_role if s._preloaded_application and s._preloaded_application.applied_role else None)
                or ('3-Month Professional Intern' if (intern and intern.effective_duration_months == 3) else '1-Month Project Intern')
            )
            department_options.add(dom)

    # Apply secondary filters (canonical domain / department, project assignment status, progress range)
    from app.services.domain_service import DomainService
    dept_filter_canon = DomainService.normalize_domain(department_filter) if department_filter else None

    filtered_students = []
    for s in unique_students:
        intern = s._preloaded_active_internship
        assign = intern._preloaded_active_assignment if intern else None
        pct = getattr(intern, '_calc_progress', 0) if intern else 0
        emp_canon = intern.effective_canonical_domain if intern else DomainService.normalize_domain(s._domain_label)
        s._canonical_domain = emp_canon
        s._canonical_domain_display = DomainService.get_display_name(emp_canon) if emp_canon else 'Review Required'

        if department_filter:
            if dept_filter_canon:
                if emp_canon != dept_filter_canon:
                    continue
            elif (s._domain_label or '').lower() != department_filter.lower():
                continue
        if project_status_filter == 'assigned' and not assign:
            continue
        if project_status_filter == 'unassigned' and assign:
            continue
        if progress_filter == '0' and pct != 0:
            continue
        if progress_filter == '1-49' and not (1 <= pct <= 49):
            continue
        if progress_filter == '50-99' and not (50 <= pct <= 99):
            continue
        if progress_filter == '100' and pct < 100:
            continue
        filtered_students.append(s)

    total_filtered = len(filtered_students)
    total_pages = max(1, (total_filtered + per_page - 1) // per_page)
    page = min(page, total_pages)
    paginated_students = filtered_students[(page - 1) * per_page: page * per_page]

    # Global authoritative summary metrics across non-admin/mentor, non-QA employees
    qa_emails = {'test.completion@antimatrix.co.in'}
    qa_uids = {'AM-TEST-0001'}
    all_emp_rows = db.session.query(
        Student, Internship, InternshipPlan
    ).join(User, Student.user_id == User.id)\
     .join(Internship, Internship.student_id == Student.id)\
     .outerjoin(InternshipPlan, Internship.plan_id == InternshipPlan.id)\
     .filter(
         User.is_active == True,
         User.role.notin_(non_employee_roles),
         ~Student.student_uid.in_(qa_uids),
         ~User.email.in_(qa_emails),
         Internship.status.in_(['ACTIVE', 'COMPLETED', 'ON_HOLD'])
     ).all()

    count_1m = 0
    count_3m = 0
    count_active = 0
    count_completed = 0
    count_without_projects = 0
    legacy_exception_students = []

    emp_intern_ids = [i.id for _, i, _ in all_emp_rows]
    assigned_intern_ids = set()
    if emp_intern_ids:
        assigned_intern_ids = {
            r[0] for r in db.session.query(ProjectAssignment.internship_id).filter(
                ProjectAssignment.internship_id.in_(emp_intern_ids),
                ProjectAssignment.status != 'REASSIGNED',
                db.or_(ProjectAssignment.is_active == True, ProjectAssignment.is_active.is_(None)),
            ).distinct().all()
        }

    seen_emp_summary = set()
    for s_row, i_row, p_row in all_emp_rows:
        if s_row.id in seen_emp_summary:
            continue
        seen_emp_summary.add(s_row.id)
        dur = p_row.duration_months if (p_row and p_row.duration_months in (1, 3)) else None
        if dur == 1:
            count_1m += 1
        elif dur == 3:
            count_3m += 1
        else:
            legacy_exception_students.append((s_row, i_row))
        if i_row.status == 'ACTIVE':
            count_active += 1
        elif i_row.status == 'COMPLETED':
            count_completed += 1
        if i_row.id not in assigned_intern_ids:
            count_without_projects += 1

    total_employees = count_1m + count_3m

    # Preload eligible active projects for safe quick-assign/reassign dropdowns
    active_projects_1m = Project.query.filter_by(duration_months=1, is_active=True).filter(
        db.or_(Project.is_archived == False, Project.is_archived.is_(None))
    ).order_by(Project.project_code.asc()).all()
    active_projects_3m = Project.query.filter_by(duration_months=3, is_active=True).filter(
        db.or_(Project.is_archived == False, Project.is_archived.is_(None))
    ).order_by(Project.project_code.asc()).all()

    return render_template(
        'admin/employees.html',
        students=paginated_students,
        search_query=query,
        current_duration=duration,
        current_status=status_filter,
        current_department=department_filter,
        current_domain_canon=dept_filter_canon,
        canonical_domains=DomainService.supported_domains_reference(),
        current_project_status=project_status_filter,
        current_progress=progress_filter,
        department_options=sorted(department_options),
        count_1m=count_1m,
        count_3m=count_3m,
        count_all=total_employees,
        total_employees=total_employees,
        count_active=count_active,
        count_completed=count_completed,
        count_without_projects=count_without_projects,
        legacy_exception_students=legacy_exception_students,
        active_projects_1m=active_projects_1m,
        active_projects_3m=active_projects_3m,
        page=page,
        per_page=per_page,
        total_filtered=total_filtered,
        total_pages=total_pages,
    )


@admin_bp.route('/employees/<int:student_id>/update-domain', methods=['POST'])
@login_required
def update_employee_domain(student_id):
    """Allow an authorized admin to classify an employee's missing/unknown domain cleanly into one of the 4 canonical domains."""
    require_admin_role()
    from app.services.domain_service import DomainService

    student = Student.query.get_or_404(student_id)
    internship = student.active_internship
    if not internship:
        flash('Employee has no active internship record.', 'danger')
        return redirect(request.referrer or url_for('admin.employees_list'))

    raw_domain = request.form.get('domain', '').strip()
    canon = DomainService.normalize_domain(raw_domain)
    if not canon:
        flash(f'Unsupported domain "{raw_domain}". Choose AI & ML, Full Stack Development, App Development, or Data Analytics.', 'danger')
        return redirect(request.referrer or url_for('admin.employees_list'))

    internship.canonical_domain = canon
    if not internship.domain:
        internship.domain = DomainService.get_display_name(canon)
    internship.domain_review_required = False
    assign = internship.active_assignment
    if assign and assign.project:
        internship.domain_mismatch_flag = (assign.project.effective_canonical_domain != canon)
    else:
        internship.domain_mismatch_flag = False
    db.session.commit()
    flash(f'Domain classified as {DomainService.get_display_name(canon)} ({canon}) for {student.user.full_name}.', 'success')
    return redirect(request.referrer or url_for('admin.employees_list'))


@admin_bp.route('/employees/<int:student_id>/reassign-project', methods=['POST'])
@login_required
def reassign_employee_project(student_id):
    require_admin_role()
    from app.services.problem_allocation_service import ProblemAllocationService

    student = Student.query.get_or_404(student_id)
    internship = student.active_internship
    if not internship:
        flash('Employee has no active internship record.', 'danger')
        return redirect(url_for('admin.employees_list'))

    project_id = request.form.get('project_id', type=int)
    reason = request.form.get('reason', '').strip()
    force_if_started = request.form.get('force_if_started', '').lower() in ('true', '1', 'yes', 'on')
    manual_override = request.form.get('manual_override', '').lower() in ('true', '1', 'yes', 'on')
    override_reason = request.form.get('override_reason', '').strip()

    if not project_id:
        flash('Please select a target project.', 'danger')
        return redirect(request.referrer or url_for('admin.employees_list'))

    new_project = Project.query.get_or_404(project_id)
    try:
        assignment = ProblemAllocationService.reassign_internship_project(
            internship=internship,
            new_project=new_project,
            admin_user=current_user,
            reason=reason,
            force_if_started=force_if_started,
            manual_override=manual_override,
            override_reason=override_reason,
        )
        db.session.commit()
        flash(
            f'Project {new_project.project_code} assigned to {student.user.full_name} safely (previous records preserved).',
            'success'
        )
    except ValueError as ve:
        db.session.rollback()
        flash(str(ve), 'danger')
    except Exception as exc:
        db.session.rollback()
        logger.exception("Error reassigning project for student %s", student_id)
        flash(f'Reassignment failed: {str(exc)}', 'danger')

    return redirect(request.referrer or url_for('admin.employees_list'))


@admin_bp.route('/employees/<int:student_id>/auto-allocate', methods=['POST'])
@login_required
def auto_allocate_employee_project(student_id):
    require_admin_role()
    from app.services.problem_allocation_service import ProblemAllocationService

    student = Student.query.get_or_404(student_id)
    internship = student.active_internship
    if not internship:
        flash('Employee has no active internship.', 'danger')
        return redirect(request.referrer or url_for('admin.employees_list'))

    assignment, err = ProblemAllocationService.allocate_for_internship(
        internship=internship,
        assigned_by_user=current_user,
        allow_controlled_reuse=True,
        require_tasks=True,
    )
    if assignment:
        db.session.commit()
        flash(f'Automatically allocated {assignment.project.project_code} ({assignment.project.title}) to {student.user.full_name}.', 'success')
    else:
        db.session.commit()
        flash(err or 'No eligible project found for automatic allocation.', 'warning')

    return redirect(request.referrer or url_for('admin.employees_list'))


@admin_bp.route('/employees/<int:student_id>')
@login_required
def employee_detail(student_id):
    student = Student.query.get_or_404(student_id)
    internship = student.active_internship
    assignment = internship.active_assignment if internship else None
    milestones = assignment.weekly_milestones.all() if assignment else []
    meetings = Meeting.query.filter_by(student_id=student.id).order_by(Meeting.id.desc()).all()
    submissions = WeeklySubmission.query.filter_by(student_id=student.id).order_by(WeeklySubmission.id.desc()).all()
    
    # Filter staff to ensure mentors are ONLY approved mentors
    approved_mentors = get_approved_mentors()
    approved_mentor_ids = {m.id for m in approved_mentors}
    all_staff = User.query.filter(User.role.in_(['super_admin', 'admin', 'evaluator'])).all()
    staff_members = all_staff + approved_mentors
    issuance = CandidateAccountIssuance.query.filter_by(user_id=student.user_id).first() if student.user_id else None

    return render_template(
        'admin/student_detail.html',
        student=student,
        internship=internship,
        assignment=assignment,
        milestones=milestones,
        meetings=meetings,
        submissions=submissions,
        staff_members=staff_members,
        approved_mentors=approved_mentors,
        issuance=issuance
    )


@admin_bp.route('/employees/<int:student_id>/assign-mentor', methods=['POST'])
@login_required
def assign_mentor(student_id):
    student = Student.query.get_or_404(student_id)
    internship = student.active_internship
    if not internship:
        flash(f'No active internship found for {student.user.full_name}.', 'danger')
        return redirect(url_for('admin.employee_detail', student_id=student.id))

    try:
        mentor_id = int(request.form.get('mentor_id', 0))
    except (ValueError, TypeError):
        mentor_id = 0

    mentor = User.query.get(mentor_id) if mentor_id else None
    if not mentor or not is_approved_mentor(mentor):
        flash('Invalid mentor selection. Only approved mentors (Praveen, Satish Kumar, Rohit, Bharat Babu) can be assigned.', 'danger')
        return redirect(url_for('admin.employee_detail', student_id=student.id))

    internship.mentor_id = mentor.id
    db.session.commit()
    flash(f'Assigned technical mentor successfully updated to {mentor.full_name}.', 'success')
    return redirect(url_for('admin.employee_detail', student_id=student.id))


# ─── Internship Completion Approval & Document Management ─────────────────────

@admin_bp.route('/internship/<int:internship_id>/approve-completion', methods=['POST'])
@login_required
def approve_internship_completion(internship_id):
    """
    Explicit Administrator Action: Approves internship completion.
    Only after this explicit approval will the post-internship verification fee (₹1)
    and checkout option become accessible to the student.
    """
    require_admin_role()
    internship = Internship.query.get_or_404(internship_id)
    student = internship.student

    # Verify requirements and submissions are met and reviewed
    if not internship.is_requirements_completed or not internship.is_submissions_reviewed:
        flash(
            f'Cannot approve completion: {student.user.full_name} has incomplete milestones or unreviewed submissions '
            f'(current progress: {internship.progress_percent}%).',
            'warning'
        )
        return redirect(url_for('admin.employee_detail', student_id=student.id))

    notes = request.form.get('notes', '').strip()
    internship.admin_approval_status = 'APPROVED'
    internship.completion_approved_at = datetime.utcnow()
    internship.completion_approved_by = current_user.id
    internship.completion_notes = notes or 'Internship completion officially approved by administration.'
    internship.status = 'COMPLETED'

    fee_amount = internship.completion_fee
    notif = Notification(
        user_id=student.user.id,
        title='Internship Completion Approved! 🎉',
        message=(
            f'Congratulations! Your internship completion has been formally approved by {current_user.full_name}. '
            f'Please complete the verification fee (₹{fee_amount:.2f}) on your student dashboard to unlock and download '
            f'your verified completion certificate and credentials.'
        ),
        type='SUCCESS',
        link=url_for('student.dashboard')
    )
    db.session.add(notif)
    db.session.commit()

    flash(
        f'Internship completion successfully APPROVED for {student.user.full_name}. '
        f'The student can now proceed with the ₹{fee_amount:.2f} verification payment.',
        'success'
    )
    return redirect(url_for('admin.employee_detail', student_id=student.id))


@admin_bp.route('/internship/<int:internship_id>/revoke-completion', methods=['POST'])
@login_required
def revoke_internship_completion(internship_id):
    """
    Revokes internship completion approval if payment has not yet been completed.
    Locks the payment gateway option on the student dashboard.
    """
    require_admin_role()
    internship = Internship.query.get_or_404(internship_id)
    student = internship.student

    if internship.is_payment_verified:
        flash(
            f'Cannot revoke completion: {student.user.full_name} has already completed payment and credentials '
            f'have been unlocked.',
            'danger'
        )
        return redirect(url_for('admin.employee_detail', student_id=student.id))

    internship.admin_approval_status = 'PENDING'
    internship.completion_approved_at = None
    internship.completion_approved_by = None
    internship.completion_notes = request.form.get('notes', '').strip() or 'Completion approval revoked by administrator.'
    db.session.commit()

    flash(f'Completion approval revoked for {student.user.full_name}. Payment is now locked.', 'info')
    return redirect(url_for('admin.employee_detail', student_id=student.id))


@admin_bp.route('/employees/<int:student_id>/documents/<doc_type>')
@login_required
def admin_download_document(student_id, doc_type):
    """
    Admin document inspection/download route:
    Allows administrators to preview or download generated completion certificates and experience letters.
    """
    require_admin_role()
    student = Student.query.get_or_404(student_id)
    internship = student.active_internship

    if not internship:
        flash('No internship record found for this employee.', 'warning')
        return redirect(url_for('admin.employee_detail', student_id=student.id))

    doc_type_upper = doc_type.upper()
    if doc_type_upper not in ['CERTIFICATE', 'EXPERIENCE_LETTER']:
        abort(404)

    if doc_type_upper == 'EXPERIENCE_LETTER' and (not internship.plan or internship.plan.duration_months < 3):
        flash('Experience Letter is only applicable for the 3-Month Internship Track.', 'warning')
        return redirect(url_for('admin.employee_detail', student_id=student.id))

    from app.services.document_service import DocumentService
    doc_info = DocumentService.get_document_file_path(doc_type_upper, student, internship)
    if not doc_info:
        flash('Document could not be located or generated.', 'danger')
        return redirect(url_for('admin.employee_detail', student_id=student.id))

    file_path, mimetype, download_name = doc_info
    return send_file(
        file_path,
        as_attachment=True,
        download_name=download_name,
        mimetype=mimetype
    )


# ─── Delete All Employees ─────────────────────────────────────────────────────

@admin_bp.route('/employees/delete-all', methods=['POST'])
@login_required
def delete_all_employees():
    """
    Destructive action: Deletes all eligible employee records from the Internship Portal.
    Requires admin authorization and exact case-sensitive confirmation phrase 'DELETE ALL EMPLOYEES'.
    Safely inspects dependencies: if historical submissions or evaluations exist, halts and rolls back.
    """
    # 1. Server-side Administrator Authorization
    if session.get('auth_realm') == 'employee':
        flash('Access restricted to ANTI MATRIX Administrators and Staff. Employees cannot access administrative actions.', 'danger')
        abort(403)

    if not current_user.is_authenticated or not current_user.is_admin_or_staff or not current_user.is_active:
        flash('Administrator authentication required to perform this action.', 'danger')
        abort(403)

    # 2. Strict case-sensitive phrase verification (no whitespace normalization)
    confirmation_phrase = request.form.get('confirmation_phrase', '')
    if confirmation_phrase != 'DELETE ALL EMPLOYEES':
        flash('Confirmation phrase did not match. Deletion aborted.', 'danger')
        return redirect(url_for('admin.employees_list'))

    # 3. Transactional Deletion
    try:
        # A. Query active directory students (strictly excluding admin/staff accounts)
        active_students = Student.query.join(User, Student.user_id == User.id)\
            .join(Internship, Internship.student_id == Student.id)\
            .filter(
                User.is_active == True,
                Internship.status == 'ACTIVE',
                User.role.notin_(['super_admin', 'admin', 'mentor', 'hr', 'evaluator'])
            ).all()

        target_student_ids = [s.id for s in active_students]

        # B. Dependency check: do any employees have protected historical records?
        has_submissions = False
        has_evaluations = False

        if target_student_ids:
            has_submissions = WeeklySubmission.query.filter(WeeklySubmission.student_id.in_(target_student_ids)).count() > 0
            has_evaluations = Evaluation.query.filter(Evaluation.employee_id.in_(target_student_ids)).count() > 0

        if has_submissions or has_evaluations:
            db.session.rollback()
            flash("Employees could not be deleted because related records require attention. No employee records were removed.", "danger")
            return redirect(url_for('admin.employees_list'))

        deleted_count = 0

        # C. Retrieve employee records directly from database and delete from employees table
        emp_records = Employee.query.all()
        for emp in emp_records:
            db.session.delete(emp)
            deleted_count += 1

        # D. Decommission active student internships and revoke student user access
        for s in active_students:
            for intern in s.internships:
                if intern.status == 'ACTIVE':
                    intern.status = 'TERMINATED'
                    deleted_count += 1

            if s.user and s.user.role == 'student':
                s.user.is_active = False

            if hasattr(s, 'applications') and s.applications:
                for app_rec in s.applications:
                    app_rec.is_converted_to_employee = False
                    app_rec.converted_employee_id = None

        # E. Clean up any active internship records for admin users in the directory without touching admin accounts
        admin_internships = Internship.query.join(Student, Internship.student_id == Student.id)\
            .join(User, Student.user_id == User.id)\
            .filter(
                Internship.status == 'ACTIVE',
                User.role.in_(['super_admin', 'admin'])
            ).all()
        for ai in admin_internships:
            ai.status = 'TERMINATED'
            deleted_count += 1

        # F. Record audit log
        audit = AuditLog(
            actor_id=current_user.id,
            actor_role=current_user.role,
            action='DELETE_ALL_EMPLOYEES',
            target_entity='employees',
            target_id='ALL',
            details_json=json.dumps({
                'action': 'DELETE_ALL_EMPLOYEES',
                'affected_count': deleted_count,
                'timestamp': datetime.utcnow().isoformat()
            }),
            ip_address=request.remote_addr
        )
        db.session.add(audit)

        db.session.commit()
        flash("All eligible employee records have been deleted successfully.", "success")

    except Exception as e:
        db.session.rollback()
        logger.error(f"Error deleting employees: {e}")
        flash("Employees could not be deleted because related records require attention. No employee records were removed.", "danger")

    return redirect(url_for('admin.employees_list'))


# ─── Assessment Site Offer-Issued Candidates Integration ──────────────────────

@admin_bp.route('/api/assessment-candidates', methods=['GET'])
@login_required
def api_assessment_candidates():
    """
    Server-side read-only endpoint fetching ALL officially passed candidates from the Assessment Site
    (across all API pages, both offer-issued and offer-pending), enriched with Internship Portal
    account creation & credential email status. Never creates accounts or sends emails.
    """
    from datetime import timezone
    from app.services.assessment_client import AssessmentSiteClient
    from app.services.candidate_onboarding_service import CandidateOnboardingService

    page = max(1, request.args.get('page', 1, type=int) or 1)
    per_page = min(100, max(1, request.args.get('per_page', 25, type=int) or 25))
    search = request.args.get('search', '').strip()
    account_status = request.args.get('account_status', '').strip().lower()
    offer_status = request.args.get('offer_status', '').strip().lower()
    domain_filter = request.args.get('domain', '').strip()
    duration_filter = request.args.get('duration', '').strip()
    view_filter = request.args.get('status_filter', '').strip().lower()

    # Translate unified quick filter pill if supplied
    if view_filter == 'offer_issued':
        offer_status = 'issued'
    elif view_filter == 'offer_pending':
        offer_status = 'pending'
    elif view_filter == 'credentials_pending':
        account_status = 'pending'
    elif view_filter == 'credentials_issued':
        account_status = 'created'
    elif view_filter == 'email_failed':
        account_status = 'email_failed'

    tracked_issuances = [
        r.to_dict()
        for r in CandidateAccountIssuance.query.order_by(CandidateAccountIssuance.updated_at.desc()).limit(50).all()
    ]

    res = AssessmentSiteClient.fetch_all_passed_candidates(search=search, per_page=100)
    if not res.get('success'):
        return jsonify({
            'success': False,
            'error': res.get('error', 'Failed to fetch candidates from Assessment Site.'),
            'error_code': res.get('error_code', 'UPSTREAM_ERROR'),
            'candidates': [],
            'tracked_issuances': tracked_issuances,
        }), res.get('status_code', 502)

    all_enriched = CandidateOnboardingService.enrich_candidates_with_portal_status(
        res.get('candidates', []),
    )

    # Deduplicate by uppercase candidate_id & compute live reconciliation summary across all passed candidates
    deduped_all = []
    seen_cids = set()
    for item in all_enriched:
        cid_key = (item.get('candidate_id') or '').strip().upper()
        if cid_key and cid_key in seen_cids:
            continue
        if cid_key:
            seen_cids.add(cid_key)
        deduped_all.append(item)

    summary = {
        'total_passed': len(deduped_all),
        'offer_issued': sum(1 for c in deduped_all if c.get('offer_issued')),
        'offer_pending': sum(1 for c in deduped_all if not c.get('offer_issued')),
        'credentials_issued': sum(1 for c in deduped_all if c.get('account_created')),
        'credentials_pending': sum(1 for c in deduped_all if not c.get('account_created')),
        'email_failed': sum(1 for c in deduped_all if (c.get('email_delivery_status') or '').upper() == 'FAILED'),
        'domain_review': sum(1 for c in deduped_all if c.get('domain_review_required')),
    }

    filtered = CandidateOnboardingService.filter_enriched_candidates(
        deduped_all,
        account_filter=account_status,
        offer_filter=offer_status,
        domain_filter=domain_filter,
        duration_filter=duration_filter,
    )

    total_filtered = len(filtered)
    total_pages = max(1, (total_filtered + per_page - 1) // per_page) if total_filtered > 0 else 1
    page = min(page, total_pages)
    offset = (page - 1) * per_page
    paged_candidates = filtered[offset:offset + per_page]

    return jsonify({
        'success': True,
        'candidates': paged_candidates,
        'pagination': {
            'page': page,
            'per_page': per_page,
            'total': total_filtered,
            'pages': total_pages,
        },
        'summary': summary,
        'source_endpoint': res.get('source_endpoint', 'passed_candidates'),
        'synced_at': datetime.now(timezone.utc).isoformat(),
        'tracked_issuances': tracked_issuances,
    }), 200


@admin_bp.route('/api/assessment-candidates/<candidate_id>/send-offer', methods=['POST'])
@login_required
def api_send_assessment_candidate_offer(candidate_id):
    """
    Invoke the Assessment Portal's offer generation, approval, and Brevo email delivery
    workflow for an officially passed candidate whose offer is pending.
    Strictly preserves existing employee accounts and rejects duplicate/recreation attempts.
    """
    from app.services.assessment_client import AssessmentSiteClient
    from app.services.candidate_onboarding_service import CandidateOnboardingService

    cid = str(candidate_id or '').strip().upper()
    if not cid:
        return jsonify({'success': False, 'error': 'Candidate ID is required.'}), 400

    # Protect already-onboarded employees (even if historical offer status looks inconsistent)
    existing_iss = CandidateAccountIssuance.query.filter(
        db.func.upper(CandidateAccountIssuance.candidate_id) == cid
    ).first()
    existing_app = Application.query.filter(
        db.func.upper(Application.application_no) == cid
    ).first()
    if (existing_iss and existing_iss.user_id) or (existing_app and existing_app.is_converted_to_employee):
        return jsonify({
            'success': False,
            'error_code': 'ACCOUNT_ALREADY_EXISTS',
            'error': 'An Internship Portal employee account already exists for this candidate. Existing employee records and offer history are preserved.',
        }), 409

    payload = request.get_json(silent=True) or {}
    if not isinstance(payload, dict):
        return jsonify({'success': False, 'error': 'Invalid JSON payload.'}), 400

    confirm_approval = bool(payload.get('confirm_approval', False))
    joining_date = (payload.get('joining_date') or '').strip() or None

    res = AssessmentSiteClient.issue_offer_for_candidate(
        cid,
        confirm_approval=confirm_approval,
        joining_date=joining_date,
    )

    enriched_candidate = None
    if isinstance(res.get('candidate'), dict):
        enriched_list = CandidateOnboardingService.enrich_candidates_with_portal_status([res['candidate']])
        enriched_candidate = enriched_list[0] if enriched_list else res['candidate']

    if res.get('success'):
        if admin_user := current_user:
            db.session.add(AuditLog(
                actor_id=admin_user.id,
                actor_role=admin_user.role,
                action='TRIGGER_ASSESSMENT_SEND_OFFER',
                target_entity='candidate_offer_letters',
                target_id=cid[:48],
                details_json=json.dumps({
                    'candidate_id': cid,
                    'offer_letter_number': res.get('offer_letter_number'),
                    'already_issued': bool(res.get('already_issued')),
                    'offer_status': res.get('offer_status'),
                }),
                ip_address=request.remote_addr,
            ))
            db.session.commit()

    out = dict(res)
    if enriched_candidate is not None:
        out['candidate'] = enriched_candidate
    status_code = int(res.get('status_code', 200 if res.get('success') else 400))
    return jsonify(out), status_code


@admin_bp.route('/api/assessment-candidates/<candidate_id>/issue-credentials', methods=['POST'])
@login_required
def api_issue_assessment_candidate_credentials(candidate_id):
    """
    Idempotently create an Internship Portal account and send an onboarding activation email
    after revalidating offer issuance on the Assessment Site.
    """
    from app.services.candidate_onboarding_service import CandidateOnboardingService

    res = CandidateOnboardingService.issue_credentials(
        candidate_id=candidate_id,
        admin_user=current_user,
        raw_ip=request.remote_addr,
    )
    status_code = int(res.get('status_code', 200 if res.get('success') else 400))
    return jsonify(res), status_code


@admin_bp.route('/api/assessment-candidates/<candidate_id>/retry-email', methods=['POST'])
@login_required
def api_retry_assessment_candidate_email(candidate_id):
    """
    Safely retry sending the onboarding activation email for an existing account
    when initial email delivery failed, without creating a duplicate account.
    """
    from app.services.candidate_onboarding_service import CandidateOnboardingService

    res = CandidateOnboardingService.retry_activation_email(
        candidate_id=candidate_id,
        admin_user=current_user,
        raw_ip=request.remote_addr,
    )
    status_code = int(res.get('status_code', 200 if res.get('success') else 400))
    return jsonify(res), status_code


# ─── Admin Onboarding Email Template Management ───────────────────────────────

def _require_onboarding_template_admin():
    """Ensure only authorized admin roles (super_admin, admin, hr) can edit templates."""
    if session.get('auth_realm') == 'employee' or not current_user.is_authenticated or current_user.role not in ('super_admin', 'admin', 'hr'):
        if request.is_json or 'application/json' in request.headers.get('Accept', ''):
            return jsonify({'success': False, 'error': 'Only authorized administrators can manage email templates.'}), 403
        flash('Only authorized administrators can manage onboarding email templates.', 'danger')
        abort(403)
    return None


@admin_bp.route('/templates', methods=['GET', 'POST'])
@login_required
def email_templates():
    """Admin -> Templates: Employee Onboarding Email Template editor and preview."""
    denied = _require_onboarding_template_admin()
    if denied is not None:
        return denied

    from app.services.onboarding_email_service import OnboardingEmailService, SUPPORTED_PLACEHOLDERS

    if request.method == 'POST':
        template_name = request.form.get('template_name', 'Employee Onboarding Email Template')
        subject = request.form.get('subject', '')
        body_template = request.form.get('body_template', '')
        action = request.form.get('action', 'save').strip().lower()

        if action == 'restore_default':
            ok, msg, tmpl = OnboardingEmailService.restore_default_template(
                admin_user=current_user,
                raw_ip=request.remote_addr,
            )
            flash(msg, 'success' if ok else 'danger')
            return redirect(url_for('admin.email_templates'))

        ok, msg, saved_tmpl = OnboardingEmailService.save_template(
            subject=subject,
            body_template=body_template,
            template_name=template_name,
            admin_user=current_user,
            raw_ip=request.remote_addr,
        )
        if ok:
            flash(msg, 'success')
            return redirect(url_for('admin.email_templates'))

        flash(msg, 'danger')
        _, _, preview_data = OnboardingEmailService.preview_template()
        draft_tmpl = OnboardingEmailService.get_active_template()
        draft_tmpl['name'] = template_name
        draft_tmpl['subject'] = subject
        draft_tmpl['body_template'] = body_template
        return render_template(
            'admin/onboarding_templates.html',
            template_data=draft_tmpl,
            placeholders=SUPPORTED_PLACEHOLDERS,
            preview=preview_data,
        ), 400

    active_tmpl = OnboardingEmailService.get_active_template()
    _, _, preview_data = OnboardingEmailService.preview_template()
    mcfg = OnboardingEmailService._get_mail_config()
    provider_summary = {
        'provider': 'Brevo API v3' if mcfg['brevo_api_key'] else ('SMTP Relay' if mcfg['smtp_server'] else 'Not Configured'),
        'configured': bool(mcfg['brevo_api_key'] or (mcfg['smtp_server'] and mcfg['smtp_user'] and mcfg['smtp_password'])),
        'sender_email': mcfg['sender_email'],
    }
    return render_template(
        'admin/onboarding_templates.html',
        template_data=active_tmpl,
        placeholders=SUPPORTED_PLACEHOLDERS,
        preview=preview_data,
        provider_summary=provider_summary,
    )


@admin_bp.route('/templates/preview', methods=['POST'])
@login_required
def preview_email_template():
    """AJAX live preview for Employee Onboarding Email Template without sending emails."""
    denied = _require_onboarding_template_admin()
    if denied is not None:
        return denied

    from app.services.onboarding_email_service import OnboardingEmailService

    data = request.get_json(silent=True) or request.form
    subject = data.get('subject', '')
    body_template = data.get('body_template', '')

    ok, err, preview_data = OnboardingEmailService.preview_template(
        subject=subject,
        body_template=body_template,
    )
    if not ok:
        return jsonify({'success': False, 'error': err}), 400

    return jsonify({'success': True, 'preview': preview_data}), 200


@admin_bp.route('/templates/restore-default', methods=['POST'])
@login_required
def restore_default_email_template():
    """Restore the built-in default Employee Onboarding Email Template."""
    denied = _require_onboarding_template_admin()
    if denied is not None:
        return denied

    from app.services.onboarding_email_service import OnboardingEmailService

    ok, msg, restored = OnboardingEmailService.restore_default_template(
        admin_user=current_user,
        raw_ip=request.remote_addr,
    )
    if request.is_json or 'application/json' in request.headers.get('Accept', ''):
        return jsonify({'success': ok, 'message': msg, 'template': restored}), 200
    flash(msg, 'success' if ok else 'danger')
    return redirect(url_for('admin.email_templates'))


@admin_bp.route('/templates/provider-status', methods=['GET'])
@login_required
def email_provider_status():
    """Read-only check verifying configured email provider connectivity and active sender."""
    denied = _require_onboarding_template_admin()
    if denied is not None:
        return denied

    from app.services.onboarding_email_service import OnboardingEmailService
    status = OnboardingEmailService.verify_provider_connection()
    return jsonify({'success': bool(status.get('connected')), 'status': status}), (200 if status.get('connected') else 503)


@admin_bp.route('/templates/send-test', methods=['POST'])
@login_required
def send_test_email_template():
    """Send a safe sample test email to an admin-specified recipient address."""
    denied = _require_onboarding_template_admin()
    if denied is not None:
        return denied

    from app.services.onboarding_email_service import OnboardingEmailService

    data = request.get_json(silent=True) or request.form
    recipient_email = (data.get('recipient_email') or '').strip()
    subject = data.get('subject')
    body_template = data.get('body_template')

    ok, msg, provider_id = OnboardingEmailService.send_test_email(
        recipient_email=recipient_email,
        subject=subject,
        body_template=body_template,
        admin_user=current_user,
        raw_ip=request.remote_addr,
    )
    if not ok:
        return jsonify({'success': False, 'error': msg}), 400

    return jsonify({
        'success': True,
        'message': f'Test email accepted by provider for {recipient_email}.',
        'provider_id': provider_id,
    }), 200


# ─── Create Employee ──────────────────────────────────────────────────────────

@admin_bp.route('/employees/create', methods=['GET', 'POST'])
@login_required
def create_employee():
    from app.services.career_integration import CareerIntegrationService
    plans = InternshipPlan.query.filter_by(is_active=True).all()
    recent_issuances = CandidateAccountIssuance.query.order_by(CandidateAccountIssuance.updated_at.desc()).limit(50).all()

    if request.method == 'POST':
        application_no = request.form.get('application_no', '').strip().upper()
        duration_plan = request.form.get('duration_plan', '1_MONTH_PROJECT').strip()

        # Validate application ID on server side
        app = CareerIntegrationService.get_application_by_id(application_no)
        if not app:
            flash(f'Application ID "{application_no}" not found in the system.', 'danger')
            return render_template('admin/create_employee.html', plans=plans, recent_issuances=recent_issuances)

        is_valid, err_msg, err_code = CareerIntegrationService.validate_application_for_onboarding(app)
        if not is_valid:
            if err_msg == 'Employee already exists.':
                flash(f'An employee account already exists for application {application_no}. Employee ID: {app.converted_employee_id}', 'warning')
            else:
                flash(err_msg, 'danger')
            return render_template('admin/create_employee.html', plans=plans, recent_issuances=recent_issuances)

        try:
            student, new_user, emp_id, temp_password, allocated_problem = CareerIntegrationService.create_or_link_employee_from_application(
                app=app,
                duration_plan=duration_plan,
                admin_user=current_user,
                raw_ip=request.remote_addr
            )

            problem_text = f" and assigned Problem {allocated_problem.project_code} ({allocated_problem.title})" if allocated_problem else ""
            flash(f'Employee {new_user.full_name} ({emp_id}) created successfully from Application {app.application_no}{problem_text}!', 'success')
            return render_template(
                'admin/create_employee.html',
                plans=plans,
                recent_issuances=recent_issuances,
                created=True,
                created_employee_id=emp_id,
                created_temp_password=temp_password,
                created_name=new_user.full_name,
                created_email=new_user.email,
                created_student_id=student.id,
                created_problem_id=allocated_problem.project_code if allocated_problem else None,
                created_problem_title=allocated_problem.title if allocated_problem else None,
                allocated_problem=allocated_problem
            )

        except Exception as e:
            db.session.rollback()
            flash(f'Failed to create employee: {str(e)}', 'danger')

    return render_template('admin/create_employee.html', plans=plans, recent_issuances=recent_issuances)


# ─── Students (legacy alias) ──────────────────────────────────────────────────

@admin_bp.route('/students')
@login_required
def students_list():
    return redirect(url_for('admin.employees_list'))


@admin_bp.route('/students/<int:student_id>')
@login_required
def student_detail(student_id):
    return redirect(url_for('admin.employee_detail', student_id=student_id))


# ─── Projects Directory / Project Database ────────────────────────────────────

@admin_bp.route('/projects')
@login_required
def projects_list():
    query = request.args.get('q', '').strip()
    duration = request.args.get('duration', '').strip()
    domain_filter = request.args.get('domain', '').strip()
    status_filter = request.args.get('status', '').strip().lower()
    page = max(1, request.args.get('page', 1, type=int) or 1)
    per_page = min(100, max(5, request.args.get('per_page', 25, type=int) or 25))

    projects_query = Project.query

    if status_filter == 'archived':
        projects_query = projects_query.filter(Project.is_archived == True)
    elif status_filter == 'inactive':
        projects_query = projects_query.filter(Project.is_active == False, db.or_(Project.is_archived == False, Project.is_archived.is_(None)))
    elif status_filter == 'active':
        projects_query = projects_query.filter(Project.is_active == True, db.or_(Project.is_archived == False, Project.is_archived.is_(None)))
    else:
        projects_query = projects_query.filter(db.or_(Project.is_archived == False, Project.is_archived.is_(None)))

    if duration in ['1', '3']:
        projects_query = projects_query.filter(Project.duration_months == int(duration))

    from app.services.domain_service import DomainService
    domain_filter_canon = DomainService.normalize_domain(domain_filter) if domain_filter else None

    if domain_filter:
        if domain_filter_canon:
            projects_query = projects_query.filter(
                db.or_(
                    Project.canonical_domain == domain_filter_canon,
                    Project.domain.ilike(f'%{domain_filter}%')
                )
            )
        else:
            projects_query = projects_query.filter(Project.domain.ilike(domain_filter))

    if query:
        search = f'%{query}%'
        projects_query = projects_query.filter(
            db.or_(
                Project.project_code.ilike(search),
                Project.title.ilike(search),
                Project.domain.ilike(search),
                Project.canonical_domain.ilike(search)
            )
        )

    filtered_projects = projects_query.order_by(Project.id.desc()).all()
    if domain_filter and domain_filter_canon:
        filtered_projects = [p for p in filtered_projects if p.effective_canonical_domain == domain_filter_canon]
    total_filtered = len(filtered_projects)
    total_pages = max(1, (total_filtered + per_page - 1) // per_page)
    page = min(page, total_pages)
    projects = filtered_projects[(page - 1) * per_page: page * per_page]

    # Batch-load metrics across all projects cleanly
    all_projects = Project.query.filter(db.or_(Project.is_archived == False, Project.is_archived.is_(None))).all()
    all_project_ids = [p.id for p in all_projects]

    college_counts_map = {}
    total_assign_map = {}
    active_assign_map = {}
    completed_assign_map = {}
    last_assigned_map = {}
    weeks_count_map = {}
    tasks_count_map = {}

    if all_project_ids:
        college_counts_map = dict(
            db.session.query(
                ProjectAssignment.project_id,
                db.func.count(db.func.distinct(Student.college_id))
            ).join(Internship, Internship.id == ProjectAssignment.internship_id)
             .join(Student, Student.id == Internship.student_id)
             .filter(
                 ProjectAssignment.project_id.in_(all_project_ids),
                 ProjectAssignment.status.in_(['ASSIGNED', 'IN_PROGRESS', 'SUBMITTED', 'REVISION_REQUIRED', 'UNDER_EVALUATION', 'ACTIVE']),
                 db.or_(ProjectAssignment.is_active == True, ProjectAssignment.is_active.is_(None)),
                 Internship.status == 'ACTIVE'
             ).group_by(ProjectAssignment.project_id).all()
        )

        total_assign_map = dict(
            db.session.query(
                ProjectAssignment.project_id,
                db.func.count(ProjectAssignment.id)
            ).filter(ProjectAssignment.project_id.in_(all_project_ids))
             .group_by(ProjectAssignment.project_id).all()
        )

        active_assign_map = dict(
            db.session.query(
                ProjectAssignment.project_id,
                db.func.count(ProjectAssignment.id)
            ).join(Internship, Internship.id == ProjectAssignment.internship_id)
             .filter(
                 ProjectAssignment.project_id.in_(all_project_ids),
                 ProjectAssignment.status.in_(['ASSIGNED', 'IN_PROGRESS', 'SUBMITTED', 'REVISION_REQUIRED', 'UNDER_EVALUATION', 'ACTIVE']),
                 db.or_(ProjectAssignment.is_active == True, ProjectAssignment.is_active.is_(None)),
                 Internship.status == 'ACTIVE'
             ).group_by(ProjectAssignment.project_id).all()
        )

        completed_assign_map = dict(
            db.session.query(
                ProjectAssignment.project_id,
                db.func.count(ProjectAssignment.id)
            ).filter(
                ProjectAssignment.project_id.in_(all_project_ids),
                ProjectAssignment.status.in_(['COMPLETED', 'PASSED'])
            ).group_by(ProjectAssignment.project_id).all()
        )

        last_assigned_map = dict(
            db.session.query(
                ProjectAssignment.project_id,
                db.func.max(ProjectAssignment.assigned_at)
            ).filter(ProjectAssignment.project_id.in_(all_project_ids))
             .group_by(ProjectAssignment.project_id).all()
        )

        weeks_count_map = dict(
            db.session.query(
                ProjectWeek.project_id,
                db.func.count(ProjectWeek.id)
            ).filter(ProjectWeek.project_id.in_(all_project_ids))
             .group_by(ProjectWeek.project_id).all()
        )

        tasks_count_map = dict(
            db.session.query(
                ProjectWeek.project_id,
                db.func.count(ProjectTask.id)
            ).join(ProjectTask, ProjectTask.week_id == ProjectWeek.id)
             .filter(ProjectWeek.project_id.in_(all_project_ids))
             .group_by(ProjectWeek.project_id).all()
        )

    for p in projects:
        p._preloaded_active_colleges_count = college_counts_map.get(p.id, 0)
        p._preloaded_total_assignments = total_assign_map.get(p.id, 0)
        p._preloaded_active_assignments = active_assign_map.get(p.id, 0)
        p._preloaded_completed_assignments = completed_assign_map.get(p.id, 0)
        p._preloaded_last_assigned_at = last_assigned_map.get(p.id)
        p._preloaded_weeks_count = weeks_count_map.get(p.id, p.duration_weeks or (4 if p.duration_months == 1 else 12))
        p._preloaded_tasks_count = tasks_count_map.get(p.id, 0)

    count_all = len(all_projects)
    count_1m = sum(1 for p in all_projects if p.duration_months == 1)
    count_3m = sum(1 for p in all_projects if p.duration_months == 3)
    count_never_assigned = sum(1 for p in all_projects if total_assign_map.get(p.id, 0) == 0)
    count_currently_assigned = sum(1 for p in all_projects if active_assign_map.get(p.id, 0) > 0)
    count_reused = sum(1 for p in all_projects if total_assign_map.get(p.id, 0) > 1 or active_assign_map.get(p.id, 0) > 1)
    count_available = sum(1 for p in all_projects if p.is_active)

    # Project Allocation Health vs active employees
    non_employee_roles = ['super_admin', 'admin', 'mentor', 'hr', 'evaluator']
    active_emp_rows = db.session.query(Internship.id, InternshipPlan.duration_months)\
        .join(Student, Internship.student_id == Student.id)\
        .join(User, Student.user_id == User.id)\
        .join(InternshipPlan, Internship.plan_id == InternshipPlan.id)\
        .filter(
            User.is_active == True,
            User.role.notin_(non_employee_roles),
            Internship.status == 'ACTIVE'
        ).all()
    emp_1m_demand = sum(1 for _, d in active_emp_rows if d == 1)
    emp_3m_demand = sum(1 for _, d in active_emp_rows if d == 3)
    active_1m_projects = sum(1 for p in all_projects if p.duration_months == 1 and p.is_active)
    active_3m_projects = sum(1 for p in all_projects if p.duration_months == 3 and p.is_active)
    awaiting_alloc_count = Internship.query.filter(
        Internship.allocation_status.in_(['PENDING_ALLOCATION', 'AWAITING_ALLOCATION']),
        Internship.status == 'ACTIVE'
    ).count()

    # 8 Independent Project Pools matrix (4 canonical domains x 2 durations)
    pool_matrix = []
    for d_ref in DomainService.supported_domains_reference():
        c_code = d_ref['canonical']
        p_1m = [p for p in all_projects if p.duration_months == 1 and p.effective_canonical_domain == c_code]
        p_3m = [p for p in all_projects if p.duration_months == 3 and p.effective_canonical_domain == c_code]
        pool_matrix.append({
            'canonical': c_code,
            'label': d_ref['display'],
            'count_1m': len(p_1m),
            'unused_1m': sum(1 for p in p_1m if total_assign_map.get(p.id, 0) == 0),
            'count_3m': len(p_3m),
            'unused_3m': sum(1 for p in p_3m if total_assign_map.get(p.id, 0) == 0),
        })

    allocation_health = {
        'emp_1m_demand': emp_1m_demand,
        'emp_3m_demand': emp_3m_demand,
        'active_1m_projects': active_1m_projects,
        'active_3m_projects': active_3m_projects,
        'awaiting_alloc_count': awaiting_alloc_count,
        'low_1m_inventory': emp_1m_demand > active_1m_projects,
        'low_3m_inventory': emp_3m_demand > active_3m_projects,
        'pool_matrix': pool_matrix,
    }
    domain_options = sorted({p.domain for p in all_projects if p.domain})

    return render_template(
        'admin/projects.html',
        projects=projects,
        search_query=query,
        current_duration=duration,
        current_domain=domain_filter,
        current_domain_canon=domain_filter_canon,
        canonical_domains=DomainService.supported_domains_reference(),
        current_status=status_filter,
        domain_options=domain_options,
        count_1m=count_1m,
        count_3m=count_3m,
        count_all=count_all,
        count_never_assigned=count_never_assigned,
        count_currently_assigned=count_currently_assigned,
        count_reused=count_reused,
        count_available=count_available,
        allocation_health=allocation_health,
        page=page,
        per_page=per_page,
        total_filtered=total_filtered,
        total_pages=total_pages,
    )


@admin_bp.route('/projects/<int:project_id>')
@login_required
def project_detail(project_id):
    project = Project.query.get_or_404(project_id)
    weeks = project.project_weeks.order_by(ProjectWeek.week_number.asc()).all()
    all_assignments = project.assignments.order_by(ProjectAssignment.assigned_at.desc()).all()
    active_assignments = [
        a for a in all_assignments
        if a.status in ['ASSIGNED', 'IN_PROGRESS', 'SUBMITTED', 'REVISION_REQUIRED', 'UNDER_EVALUATION', 'ACTIVE']
        and a.internship and a.internship.status == 'ACTIVE'
    ]
    return render_template(
        'admin/project_detail.html',
        project=project,
        weeks=weeks,
        active_assignments=active_assignments,
        allocation_history=all_assignments,
    )


@admin_bp.route('/projects/<int:project_id>/archive', methods=['POST'])
@login_required
def archive_project(project_id):
    require_admin_role()
    project = Project.query.get_or_404(project_id)
    project.is_archived = not getattr(project, 'is_archived', False)
    if project.is_archived:
        project.is_active = False
        action_label = 'ARCHIVE_PROJECT'
        msg = f'Project "{project.project_code}" has been archived safely (existing employee assignments preserved).'
    else:
        project.is_active = True
        action_label = 'UNARCHIVE_PROJECT'
        msg = f'Project "{project.project_code}" has been restored to Active inventory.'

    db.session.add(AuditLog(
        actor_id=current_user.id,
        actor_role=current_user.role,
        action=action_label,
        target_entity='projects',
        target_id=str(project.id),
        details_json=json.dumps({'project_code': project.project_code, 'is_archived': project.is_archived}),
    ))
    db.session.commit()
    flash(msg, 'info')
    return redirect(request.referrer or url_for('admin.projects_list'))


@admin_bp.route('/projects/<int:project_id>/delete', methods=['POST'])
@login_required
def delete_project(project_id):
    require_admin_role()
    project = Project.query.get_or_404(project_id)
    if project.assignments.count() > 0:
        flash(
            f'Cannot permanently delete project "{project.project_code}" because it has historical or active employee assignments. Archive it instead.',
            'danger'
        )
        return redirect(request.referrer or url_for('admin.projects_list'))

    code = project.project_code
    db.session.delete(project)
    db.session.commit()
    flash(f'Unassigned project "{code}" permanently deleted.', 'info')
    return redirect(url_for('admin.projects_list'))


# ─── Create Project ───────────────────────────────────────────────────────────

@admin_bp.route('/projects/create', methods=['GET', 'POST'])
@login_required
def create_project():
    if request.method == 'POST':
        project_code = request.form.get('project_code', '').strip().upper()
        title = request.form.get('title', '').strip()
        domain = request.form.get('domain', '').strip()
        description = request.form.get('description', '').strip()
        problem_statement = request.form.get('problem_statement', '').strip()
        expected_outcome = request.form.get('expected_outcome', '').strip()
        duration_months = int(request.form.get('duration_months', 1))
        difficulty = request.form.get('difficulty', 'Intermediate').strip()
        status_val = request.form.get('status', 'ACTIVE').strip().upper()
        is_active = (status_val == 'ACTIVE')
        tech_stack_raw = request.form.get('tech_stack', '').strip()
        objectives_raw = request.form.get('objectives', '').strip()

        if not title or not domain or not description:
            flash('Project Title, Domain / Category, and Description are required.', 'danger')
            return render_template('admin/create_project.html')

        duration_weeks = 4 if duration_months == 1 else 12

        # Generate or validate project code
        if not project_code:
            prefix = f'AM-{duration_months}M'
            count = Project.query.filter(Project.project_code.like(f'{prefix}-%')).count()
            project_code = f'{prefix}-{count + 1:03d}'
            while Project.query.filter_by(project_code=project_code).first():
                count += 1
                project_code = f'{prefix}-{count + 1:03d}'
        else:
            existing = Project.query.filter_by(project_code=project_code).first()
            if existing:
                flash(f'Project ID "{project_code}" already exists. Please choose a unique Project ID.', 'danger')
                return render_template('admin/create_project.html')

        tech_list = [t.strip() for t in tech_stack_raw.split(',') if t.strip()]
        obj_list = [o.strip() for o in objectives_raw.split('\n') if o.strip()]

        try:
            from app.services.domain_service import DomainService
            canon_domain = DomainService.normalize_domain(domain)
            project = Project(
                project_code=project_code,
                title=title,
                domain=DomainService.get_display_name(canon_domain) if canon_domain else domain,
                canonical_domain=canon_domain,
                description=description,
                problem_statement=problem_statement,
                expected_outcome=expected_outcome,
                objectives_json=json.dumps(obj_list),
                tech_stack_json=json.dumps(tech_list),
                requirements_json=json.dumps([]),
                instructions_md=f'Follow the {duration_weeks}-week structured milestone roadmap.',
                reference_links_json=json.dumps([]),
                duration_weeks=duration_weeks,
                duration_months=duration_months,
                difficulty=difficulty,
                is_active=is_active
            )
            db.session.add(project)
            db.session.flush()

            # Create ProjectWeek entries for each week (4 or 12 weeks)
            for w_num in range(1, duration_weeks + 1):
                week_title_raw = request.form.get(f'week_{w_num}_title', '').strip()
                week_title = week_title_raw or f'Week {w_num} Milestone'
                week_desc = request.form.get(f'week_{w_num}_description', '').strip()
                week_obj = request.form.get(f'week_{w_num}_objective', '').strip()
                week_instr = request.form.get(f'week_{w_num}_instructions', '').strip()

                pw = ProjectWeek(
                    project_id=project.id,
                    week_number=w_num,
                    title=week_title,
                    description=week_desc,
                    objective=week_obj,
                    instructions=week_instr,
                    deliverables_json=json.dumps([])
                )
                db.session.add(pw)
                db.session.flush()

                # Process tasks for this week
                tasks_raw = request.form.get(f'week_{w_num}_tasks', '[]')
                try:
                    tasks_data = json.loads(tasks_raw) if tasks_raw else []
                except (json.JSONDecodeError, ValueError):
                    tasks_data = []

                for t_data in tasks_data:
                    if not t_data.get('title'):
                        continue
                    pt = ProjectTask(
                        week_id=pw.id,
                        title=t_data.get('title', '').strip(),
                        description=t_data.get('description', '').strip(),
                        instructions=t_data.get('instructions', '').strip(),
                        expected_output=t_data.get('expected_output', '').strip(),
                        priority=t_data.get('priority', 'Medium'),
                        estimated_hours=float(t_data.get('estimated_hours') or 0) or None
                    )
                    db.session.add(pt)

            db.session.commit()
            flash(f'Project "{title}" ({project_code}) created successfully with {duration_weeks} weeks!', 'success')
            return redirect(url_for('admin.edit_project', project_id=project.id))

        except Exception as e:
            db.session.rollback()
            flash(f'Failed to create project: {str(e)}', 'danger')
            return render_template('admin/create_project.html')

    # Default suggested codes for GET
    p1_count = Project.query.filter(Project.project_code.like('AM-1M-%')).count()
    suggested_1m_code = f'AM-1M-{p1_count + 1:03d}'
    p3_count = Project.query.filter(Project.project_code.like('AM-3M-%')).count()
    suggested_3m_code = f'AM-3M-{p3_count + 1:03d}'

    return render_template(
        'admin/create_project.html',
        suggested_1m_code=suggested_1m_code,
        suggested_3m_code=suggested_3m_code
    )


# ─── Upload Tasks (JSON Import) ───────────────────────────────────────────────

@admin_bp.route('/upload-tasks')
@login_required
def upload_tasks():
    from app.services.domain_service import DomainService
    from app.services.project_json_service import render_template_json
    recent_imports = TaskImportHistory.query.order_by(TaskImportHistory.id.desc()).limit(25).all()
    total_projects = Project.query.count()
    return render_template(
        'admin/upload_tasks.html',
        recent_imports=recent_imports,
        total_projects=total_projects,
        template_1m_json=render_template_json(1),
        template_3m_json=render_template_json(3),
        supported_domains=DomainService.supported_domains_reference(),
    )


@admin_bp.route('/upload-tasks/template/<int:duration_months>')
@login_required
def download_project_json_template(duration_months):
    if duration_months not in (1, 3):
        abort(404)
    from flask import Response
    from app.services.project_json_service import render_template_json
    payload = render_template_json(duration_months)
    filename = (
        'anti_matrix_1_month_project_template.json'
        if duration_months == 1
        else 'anti_matrix_3_month_project_template.json'
    )
    as_download = request.args.get('download', '1') in ('1', 'true', 'yes')
    headers = {'Content-Type': 'application/json; charset=utf-8'}
    if as_download:
        headers['Content-Disposition'] = f'attachment; filename="{filename}"'
    return Response(payload, status=200, headers=headers)


@admin_bp.route('/upload-tasks/validate', methods=['POST'])
@login_required
def validate_task_upload():
    from app.services.task_import_service import TaskImportService
    selected_duration = request.form.get('duration', '1 Month').strip()

    if 'file' not in request.files:
        return jsonify({
            'success': False,
            'valid': False,
            'errors': ['No file uploaded. Please choose a JSON file.'],
            'warnings': [],
            'preview': None,
            'error': 'No file uploaded. Please choose a JSON file.'
        }), 400

    file = request.files['file']
    if not file or file.filename == '':
        return jsonify({
            'success': False,
            'valid': False,
            'errors': ['No file selected. Please choose a JSON file.'],
            'warnings': [],
            'preview': None,
            'error': 'No file selected. Please choose a JSON file.'
        }), 400

    if not file.filename.lower().endswith('.json'):
        return jsonify({
            'success': False,
            'valid': False,
            'errors': ['Invalid file type. Only .json files are permitted.'],
            'warnings': [],
            'preview': None,
            'error': 'Invalid file type. Only .json files are permitted.'
        }), 400

    try:
        content = file.read().decode('utf-8')
        if not content.strip():
            return jsonify({
                'success': False,
                'valid': False,
                'errors': ['Uploaded JSON file is empty.'],
                'warnings': [],
                'preview': None,
                'error': 'Uploaded JSON file is empty.'
            }), 400

        is_valid, err_msg, preview_data, parsed_payload = TaskImportService.validate_and_parse(
            json_content=content,
            selected_duration=selected_duration,
            filename=file.filename
        )
        if not is_valid:
            return jsonify({
                'success': False,
                'valid': False,
                'errors': preview_data.get('errors') if preview_data and preview_data.get('errors') else ([err_msg] if err_msg else ['Invalid task plan JSON format.']),
                'warnings': preview_data.get('warnings', []) if preview_data else [],
                'preview': preview_data,
                'error': err_msg
            }), 400

        is_dup = preview_data.get('is_duplicate', False)
        dup_code = preview_data.get('existing_project_code')
        warnings = []
        if is_dup:
            warnings.append(f"Problem ID '{dup_code or preview_data.get('problem_id')}' already exists in database. Final import will prompt to overwrite.")

        return jsonify({
            'success': True,
            'valid': True,
            'errors': [],
            'warnings': warnings,
            'preview': preview_data,
            'is_duplicate': is_dup,
            'existing_project_code': dup_code
        })
    except UnicodeDecodeError:
        return jsonify({
            'success': False,
            'valid': False,
            'errors': ['File encoding error: The file is not a valid UTF-8 encoded text file.'],
            'warnings': [],
            'preview': None,
            'error': 'File encoding error: The file is not a valid UTF-8 encoded text file.'
        }), 400
    except Exception as e:
        import uuid
        err_ref = f"ERR-VAL-{uuid.uuid4().hex[:8].upper()}"
        logger.exception("Error validating task plan JSON [%s]", err_ref)
        return jsonify({
            'success': False,
            'valid': False,
            'error_ref': err_ref,
            'errors': [f'Task plan validation failed due to a server error (Ref: {err_ref}).'],
            'warnings': [],
            'preview': None,
            'error': f'Task plan validation failed due to a server error (Ref: {err_ref}).'
        }), 500


@admin_bp.route('/upload-tasks/import', methods=['POST'])
@login_required
def import_task_upload():
    from app.services.task_import_service import TaskImportService
    selected_duration = request.form.get('duration', '1 Month').strip()
    overwrite = request.form.get('overwrite', 'false').lower() in ['true', '1', 'yes']
    duplicate_mode = request.form.get('duplicate_mode', '').strip().lower() or None

    if 'file' not in request.files:
        return jsonify({
            'success': False,
            'valid': False,
            'errors': ['No file uploaded. Please choose a JSON file.'],
            'error': 'No file uploaded. Please choose a JSON file.'
        }), 400

    file = request.files['file']
    if not file or not file.filename.lower().endswith('.json'):
        return jsonify({
            'success': False,
            'valid': False,
            'errors': ['Invalid file type. Only .json files are permitted.'],
            'error': 'Invalid file type. Only .json files are permitted.'
        }), 400

    try:
        content = file.read().decode('utf-8')
        if not content.strip():
            return jsonify({
                'success': False,
                'valid': False,
                'errors': ['Uploaded JSON file is empty.'],
                'error': 'Uploaded JSON file is empty.'
            }), 400

        is_valid, err_msg, preview_data, parsed_payload = TaskImportService.validate_and_parse(
            json_content=content,
            selected_duration=selected_duration,
            filename=file.filename
        )
        if not is_valid:
            return jsonify({
                'success': False,
                'valid': False,
                'errors': [err_msg] if err_msg else ['Invalid task plan JSON format.'],
                'error': err_msg
            }), 400

        project, action_type = TaskImportService.commit_import(
            parsed_payload=parsed_payload,
            admin_user=current_user,
            overwrite=overwrite,
            duplicate_mode=duplicate_mode
        )

        if action_type == 'CANCELLED':
            return jsonify({
                'success': True,
                'cancelled': True,
                'action': 'CANCELLED',
                'message': 'Import cancelled. No changes were written to the database.',
            })

        v1_val = parsed_payload.get('v1_validation', {}) if parsed_payload.get('is_v1_batch') else {}
        batch_commit = parsed_payload.get('batch_commit_result', {}) if parsed_payload.get('is_v1_batch') else {}
        created_cnt = batch_commit.get('created_count', 1 if project else 0)
        updated_cnt = batch_commit.get('updated_count', 0)
        skipped_cnt = batch_commit.get('skipped_count', 0)
        rejected_cnt = batch_commit.get('rejected_count', 0)
        imported_count = created_cnt + updated_cnt
        if parsed_payload.get('is_v1_batch'):
            flash(
                f'JSON Import Complete: {created_cnt} created, {updated_cnt} updated, {skipped_cnt} skipped, {rejected_cnt} rejected.',
                'success' if (created_cnt + updated_cnt) > 0 else 'info'
            )
        elif project:
            flash(f'Task plan "{project.title}" ({project.project_code}) {action_type.lower()} successfully!', 'success')
        else:
            flash('Duplicate projects skipped safely. No existing projects overwritten.', 'info')

        return jsonify({
            'success': True,
            'valid': True,
            'project_id': project.id if project else None,
            'project_code': project.project_code if project else None,
            'imported_count': imported_count,
            'created_count': created_cnt,
            'updated_count': updated_cnt,
            'skipped_count': skipped_cnt,
            'rejected_count': rejected_cnt,
            'action': action_type,
            'redirect_url': url_for('admin.projects_list')
        })
    except ValueError as ve:
        return jsonify({
            'success': False,
            'valid': False,
            'errors': [str(ve)],
            'error': str(ve),
            'is_duplicate': True
        }), 400
    except Exception as e:
        import uuid
        db.session.rollback()
        err_ref = f"ERR-IMP-{uuid.uuid4().hex[:8].upper()}"
        logger.exception("Error importing task plan JSON [%s]", err_ref)
        return jsonify({
            'success': False,
            'valid': False,
            'error_ref': err_ref,
            'errors': [f'Task plan could not be imported due to an internal server error (Reference ID: {err_ref}).'],
            'error': f'Task plan could not be imported (Reference ID: {err_ref}). No changes were made.'
        }), 500


@admin_bp.route('/task-imports')
@login_required
def task_imports_history():
    from app.services.domain_service import DomainService
    from app.services.project_json_service import render_template_json
    imports = TaskImportHistory.query.order_by(TaskImportHistory.id.desc()).all()
    return render_template(
        'admin/upload_tasks.html',
        recent_imports=imports,
        total_projects=Project.query.count(),
        template_1m_json=render_template_json(1),
        template_3m_json=render_template_json(3),
        supported_domains=DomainService.supported_domains_reference(),
    )


# ─── Edit Project ─────────────────────────────────────────────────────────────

@admin_bp.route('/projects/<int:project_id>/edit', methods=['GET', 'POST'])
@login_required
def edit_project(project_id):
    project = Project.query.get_or_404(project_id)

    if request.method == 'POST':
        from app.services.domain_service import DomainService
        # Project ID is immutable and cannot be changed!
        project.title = request.form.get('title', project.title).strip()
        raw_dom = request.form.get('domain', project.domain).strip()
        canon_dom = DomainService.normalize_domain(raw_dom)
        project.domain = DomainService.get_display_name(canon_dom) if canon_dom else raw_dom
        project.canonical_domain = canon_dom
        project.description = request.form.get('description', project.description).strip()
        project.problem_statement = request.form.get('problem_statement', project.problem_statement or '').strip()
        project.expected_outcome = request.form.get('expected_outcome', project.expected_outcome or '').strip()
        project.difficulty = request.form.get('difficulty', project.difficulty).strip()
        
        status_val = request.form.get('status', 'ACTIVE').strip().upper()
        project.is_active = (status_val == 'ACTIVE')

        tech_stack_raw = request.form.get('tech_stack', '').strip()
        if tech_stack_raw:
            project.tech_stack_json = json.dumps([t.strip() for t in tech_stack_raw.split(',') if t.strip()])

        objectives_raw = request.form.get('objectives', '').strip()
        if objectives_raw:
            project.objectives_json = json.dumps([o.strip() for o in objectives_raw.split('\n') if o.strip()])

        project.version = (getattr(project, 'version', 1) or 1) + 1
        db.session.commit()
        flash(f'Project "{project.title}" (v{project.version}) updated safely without affecting active employee assignments.', 'success')
        return redirect(url_for('admin.edit_project', project_id=project.id))

    weeks = project.project_weeks.all()
    return render_template('admin/edit_project.html', project=project, weeks=weeks)


@admin_bp.route('/projects/<int:project_id>/toggle-status', methods=['POST'])
@login_required
def toggle_project_status(project_id):
    project = Project.query.get_or_404(project_id)
    project.is_active = not project.is_active
    db.session.commit()
    new_status = 'ACTIVE' if project.is_active else 'INACTIVE'
    flash(f'Project "{project.project_code}" is now {new_status}.', 'info')
    return redirect(request.referrer or url_for('admin.projects_list'))


# ─── Week & Task Management ───────────────────────────────────────────────────

@admin_bp.route('/weeks/<int:week_id>/edit', methods=['POST'])
@login_required
def edit_week(week_id):
    week = ProjectWeek.query.get_or_404(week_id)
    week.title = request.form.get('title', week.title).strip()
    week.description = request.form.get('description', week.description or '').strip()
    week.objective = request.form.get('objective', week.objective or '').strip()
    week.instructions = request.form.get('instructions', week.instructions or '').strip()
    db.session.commit()
    flash(f'Week {week.week_number} details updated.', 'success')
    return redirect(url_for('admin.edit_project', project_id=week.project_id))


@admin_bp.route('/projects/<int:project_id>/weeks/<int:week_id>/tasks/add', methods=['POST'])
@login_required
def add_task(project_id, week_id):
    week = ProjectWeek.query.get_or_404(week_id)
    if week.project_id != project_id:
        abort(403)

    title = request.form.get('title', '').strip()
    if not title:
        flash('Task title is required.', 'danger')
        return redirect(url_for('admin.edit_project', project_id=project_id))

    task = ProjectTask(
        week_id=week_id,
        title=title,
        description=request.form.get('description', '').strip(),
        instructions=request.form.get('instructions', '').strip(),
        expected_output=request.form.get('expected_output', '').strip(),
        priority=request.form.get('priority', 'Medium'),
        estimated_hours=float(request.form.get('estimated_hours') or 0) or None
    )
    db.session.add(task)
    db.session.commit()
    flash(f'Task "{title}" added to Week {week.week_number}.', 'success')
    return redirect(url_for('admin.edit_project', project_id=project_id))


@admin_bp.route('/tasks/<int:task_id>/edit', methods=['POST'])
@login_required
def edit_task(task_id):
    task = ProjectTask.query.get_or_404(task_id)
    project_id = task.week.project_id

    task.title = request.form.get('title', task.title).strip()
    task.description = request.form.get('description', task.description or '').strip()
    task.instructions = request.form.get('instructions', task.instructions or '').strip()
    task.expected_output = request.form.get('expected_output', task.expected_output or '').strip()
    task.priority = request.form.get('priority', task.priority)
    eh = request.form.get('estimated_hours', '')
    task.estimated_hours = float(eh) if eh else None

    db.session.commit()
    flash(f'Task "{task.title}" updated.', 'success')
    return redirect(url_for('admin.edit_project', project_id=project_id))


@admin_bp.route('/tasks/<int:task_id>/delete', methods=['POST'])
@login_required
def delete_task(task_id):
    task = ProjectTask.query.get_or_404(task_id)
    project_id = task.week.project_id
    title = task.title
    db.session.delete(task)
    db.session.commit()
    flash(f'Task "{title}" deleted.', 'success')
    return redirect(url_for('admin.edit_project', project_id=project_id))


# ─── API: Get tasks for a project week ───────────────────────────────────────

@admin_bp.route('/api/project/<int:project_id>/weeks')
@login_required
def api_project_weeks(project_id):
    project = Project.query.get_or_404(project_id)
    weeks_data = []
    for week in project.project_weeks.all():
        tasks = []
        for task in week.tasks.all():
            tasks.append({
                'id': task.id,
                'title': task.title,
                'description': task.description or '',
                'priority': task.priority,
                'estimated_hours': task.estimated_hours,
            })
        weeks_data.append({
            'id': week.id,
            'week_number': week.week_number,
            'title': week.title,
            'objective': week.objective or '',
            'instructions': week.instructions or '',
            'tasks': tasks
        })
    return jsonify({'success': True, 'weeks': weeks_data})


# ─── Assign Project Page ──────────────────────────────────────────────────────

@admin_bp.route('/assign-project')
@admin_bp.route('/assign-tasks')
@login_required
def assign_tasks():
    query = request.args.get('q', '').strip()
    duration = request.args.get('duration', '').strip()

    students_query = Student.query.join(User, Student.user_id == User.id)\
        .join(Internship, Internship.student_id == Student.id)\
        .join(InternshipPlan, Internship.plan_id == InternshipPlan.id)\
        .filter(User.is_active == True, Internship.status == 'ACTIVE')

    if duration in ['1', '3']:
        students_query = students_query.filter(InternshipPlan.duration_months == int(duration))

    if query:
        search = f'%{query}%'
        students_query = students_query.join(College, Student.college_id == College.id, isouter=True)\
            .filter(
                db.or_(
                    User.full_name.ilike(search),
                    Student.student_uid.ilike(search),
                    College.name.ilike(search)
                )
            )

    students = students_query.order_by(Student.id.desc()).all()
    return render_template('admin/assign_tasks.html', students=students, search_query=query, current_duration=duration)


@admin_bp.route('/assign-project/<int:student_id>', methods=['GET', 'POST'])
@admin_bp.route('/assign-tasks/<int:student_id>', methods=['GET', 'POST'])
@admin_bp.route('/employees/<int:student_id>/assign-project', methods=['GET', 'POST'])
@login_required
def assign_project_to_student(student_id):
    from app.services.domain_service import DomainService
    student = Student.query.get_or_404(student_id)
    internship = student.active_internship

    if not internship:
        flash(f'{student.user.full_name} does not have an active internship.', 'danger')
        return redirect(url_for('admin.assign_tasks'))

    student_duration_months = internship.plan.duration_months if internship.plan else 1
    emp_raw_domain = internship.effective_domain
    emp_canon_domain = internship.effective_canonical_domain

    # Fetch active non-archived projects matching duration AND strict canonical domain
    base_projects = Project.query.filter(
        Project.duration_months == student_duration_months,
        Project.is_active == True,
        db.or_(Project.is_archived == False, Project.is_archived.is_(None)),
    ).order_by(Project.id.desc()).all()

    if emp_canon_domain:
        projects = [p for p in base_projects if p.effective_canonical_domain == emp_canon_domain]
    elif emp_raw_domain and emp_raw_domain.strip() and DomainService.normalize_domain(emp_raw_domain) is None and (internship.domain or internship.domain_review_required):
        projects = []
    else:
        projects = base_projects

    existing_assignment = internship.active_assignment

    # Calculate usage & availability for each eligible project
    for p in projects:
        conflict_assignment = db.session.query(ProjectAssignment)\
            .join(Internship, ProjectAssignment.internship_id == Internship.id)\
            .join(Student, Internship.student_id == Student.id)\
            .filter(
                ProjectAssignment.project_id == p.id,
                ProjectAssignment.status.in_(['ASSIGNED', 'IN_PROGRESS', 'SUBMITTED', 'REVISION_REQUIRED', 'UNDER_EVALUATION', 'ACTIVE']),
                Internship.status == 'ACTIVE',
                Student.college_id == student.college_id,
                Student.id != student.id
            ).first()

        if conflict_assignment:
            p.is_available_for_student = False
            p.unavailable_reason = f"Already assigned to another active student from {student.college.name}"
        else:
            p.is_available_for_student = True
            p.unavailable_reason = None

    if request.method == 'POST':
        project_id = request.form.get('project_id', type=int)
        deadline = request.form.get('deadline', '').strip()

        if not project_id:
            flash('Please select a project to assign.', 'danger')
            return render_template(
                'admin/assign_project_detail.html',
                student=student,
                internship=internship,
                projects=projects,
                existing_assignment=existing_assignment,
                approved_mentors=get_approved_mentors()
            )

        project = Project.query.get_or_404(project_id)

        # 1. Check if project is active & not archived
        if not project.is_active or getattr(project, 'is_archived', False):
            flash(f'Project "{project.title}" is currently inactive and cannot be assigned.', 'danger')
            return redirect(url_for('admin.assign_project_to_student', student_id=student.id))

        # 2. Check duration compatibility (unbypassable)
        if project.duration_months != student_duration_months:
            flash(f'Project duration ({project.duration_months} Month) does not match student internship duration ({student_duration_months} Month).', 'danger')
            return redirect(url_for('admin.assign_project_to_student', student_id=student.id))

        # 3. Check strict canonical domain compatibility (unbypassable, even for admins!)
        proj_canon = project.effective_canonical_domain
        if emp_canon_domain:
            if not proj_canon or proj_canon != emp_canon_domain:
                flash(
                    f'Cross-domain assignment rejected: Employee domain ({DomainService.get_display_name(emp_canon_domain)}) '
                    f'does not match project domain ({project.canonical_domain_display}).',
                    'danger'
                )
                return redirect(url_for('admin.assign_project_to_student', student_id=student.id))
        elif internship.domain or internship.domain_review_required:
            flash('Employee registered domain is unrecognized or missing. Resolve employee domain first.', 'danger')
            return redirect(url_for('admin.assign_project_to_student', student_id=student.id))

        # 4. CRITICAL VALIDATION: Project Uniqueness by College for Active Assignments
        conflict = db.session.query(ProjectAssignment)\
            .join(Internship, ProjectAssignment.internship_id == Internship.id)\
            .join(Student, Internship.student_id == Student.id)\
            .filter(
                ProjectAssignment.project_id == project.id,
                ProjectAssignment.status.in_(['ASSIGNED', 'IN_PROGRESS', 'SUBMITTED', 'REVISION_REQUIRED', 'UNDER_EVALUATION', 'ACTIVE']),
                Internship.status == 'ACTIVE',
                Student.college_id == student.college_id,
                Student.id != student.id
            ).first()

        if conflict:
            flash(f'Project {project.project_code} has already been assigned to another active student from {student.college.name}. Please select a different project.', 'danger')
            return redirect(url_for('admin.assign_project_to_student', student_id=student.id))

        try:
            if existing_assignment:
                existing_assignment.status = 'COMPLETED'

            # Optional mentor assignment
            mentor_id = request.form.get('mentor_id', type=int)
            if mentor_id:
                mentor = User.query.get(mentor_id)
                if mentor and is_approved_mentor(mentor):
                    internship.mentor_id = mentor.id

            # Create new ProjectAssignment
            from app.services.problem_allocation_service import ProblemAllocationService
            assignment = ProjectAssignment(
                internship_id=internship.id,
                project_id=project.id,
                assigned_by=current_user.id,
                deadline=deadline or internship.end_date,
                status='IN_PROGRESS',
                is_active=True,
                is_primary=True,
                project_version=getattr(project, 'version', 1) or 1,
                project_snapshot_json=ProblemAllocationService._build_project_snapshot(project),
                description=f'Project assigned by {current_user.full_name} on {datetime.utcnow().strftime("%d %b %Y")}'
            )
            db.session.add(assignment)
            db.session.flush()

            # Clone ProjectWeeks and ProjectTasks to WeeklyMilestones and WeeklyTasks
            weeks = project.project_weeks.all()
            now = datetime.utcnow()
            for pw in weeks:
                m_status = 'AVAILABLE' if pw.week_number == 1 else 'LOCKED'
                milestone = WeeklyMilestone(
                    assignment_id=assignment.id,
                    week_number=pw.week_number,
                    title=f'Week {pw.week_number}: {pw.title}',
                    objective=pw.objective or pw.title,
                    instructions=pw.instructions or '',
                    deliverables_json=pw.deliverables_json or '[]',
                    status=m_status,
                    started_at=now if m_status == 'AVAILABLE' else None,
                    due_at=(now + timedelta(days=7)) if m_status == 'AVAILABLE' else None,
                    unlocked_at=now if m_status == 'AVAILABLE' else None
                )
                db.session.add(milestone)
                db.session.flush()

                for pt in pw.tasks.all():
                    wt = WeeklyTask(
                        milestone_id=milestone.id,
                        task_text=pt.title,
                        is_completed=False,
                        order_num=pt.id
                    )
                    db.session.add(wt)

            # Notification
            notif = Notification(
                user_id=student.user.id,
                title=f'Project Assigned: {project.title}',
                message=f'You have been assigned the project "{project.title}" ({project.project_code}) by {current_user.full_name}. Week 1 is now available.',
                type='SUCCESS',
                link='/project'
            )
            db.session.add(notif)

            # Audit
            audit = AuditLog(
                actor_id=current_user.id,
                actor_role=current_user.role,
                action='ASSIGN_PROJECT',
                target_entity='project_assignments',
                target_id=str(assignment.id),
                details_json=json.dumps({
                    'project_id': project.id,
                    'project_code': project.project_code,
                    'student_id': student.id,
                    'college_id': student.college_id,
                    'college_name': student.college.name
                }),
                ip_address=request.remote_addr
            )
            db.session.add(audit)

            # Update internship stage & allocation integrity status
            internship.current_stage = 'Week 1 Requirement & Architecture'
            internship.progress_percent = 0
            internship.allocation_status = 'ALLOCATED'
            internship.domain_mismatch_flag = False
            internship.domain_review_required = False
            if project.effective_canonical_domain and not internship.canonical_domain:
                internship.canonical_domain = project.effective_canonical_domain

            db.session.commit()
            flash(f'Project "{project.title}" ({project.project_code}) successfully assigned to {student.user.full_name}. Week 1 is AVAILABLE.', 'success')
            return redirect(url_for('admin.employee_detail', student_id=student.id))

        except Exception as e:
            db.session.rollback()
            flash(f'Failed to assign project: {str(e)}', 'danger')
            return redirect(url_for('admin.assign_project_to_student', student_id=student.id))

    return render_template(
        'admin/assign_project_detail.html',
        student=student,
        internship=internship,
        projects=projects,
        existing_assignment=existing_assignment,
        approved_mentors=get_approved_mentors()
    )


# ─── Milestone Review ─────────────────────────────────────────────────────────

@admin_bp.route('/milestone/<int:milestone_id>/review', methods=['POST'])
@login_required
def review_milestone(milestone_id):
    milestone = WeeklyMilestone.query.get_or_404(milestone_id)
    action = request.form.get('action', 'approve')
    feedback = request.form.get('feedback', '').strip()
    student = milestone.assignment.internship.student

    if action == 'approve':
        milestone.status = 'COMPLETED'
        milestone.completed_at = db.func.now()
        milestone.approved_by = current_user.id
        milestone.approved_at = db.func.now()
        milestone.admin_notes = feedback or 'Milestone reviewed and approved.'

        latest_sub = milestone.latest_submission
        if latest_sub:
            latest_sub.status = 'APPROVED'
            latest_sub.review_feedback = feedback
            latest_sub.reviewed_by = current_user.id
            latest_sub.reviewed_at = db.func.now()

        next_milestone = WeeklyMilestone.query.filter_by(
            assignment_id=milestone.assignment_id,
            week_number=milestone.week_number + 1
        ).first()

        if next_milestone:
            next_milestone.status = 'AVAILABLE'
            next_milestone.unlocked_at = db.func.now()
            notif = Notification(
                user_id=student.user.id,
                title=f'Week {milestone.week_number} Approved — Week {next_milestone.week_number} Unlocked!',
                message=f'Your submission for Week {milestone.week_number} was approved by {current_user.full_name}. Week {next_milestone.week_number} is now available.',
                type='SUCCESS',
                link=url_for('student.week_detail', milestone_id=next_milestone.id)
            )
            db.session.add(notif)
            flash(f'Week {milestone.week_number} marked COMPLETED. Week {next_milestone.week_number} UNLOCKED for {student.user.full_name}.', 'success')
        else:
            milestone.assignment.status = 'COMPLETED'
            milestone.assignment.internship.status = 'COMPLETED'
            notif = Notification(
                user_id=student.user.id,
                title='All Internship Milestones Completed!',
                message=f'Congratulations! You have completed all weekly project milestones for {milestone.assignment.project.title}.',
                type='SUCCESS',
                link=url_for('student.project_detail')
            )
            db.session.add(notif)
            flash(f'Final Week {milestone.week_number} approved! Student has completed all milestones.', 'success')

    elif action == 'revision':
        milestone.status = 'REVISION_REQUIRED'
        milestone.admin_notes = feedback
        latest_sub = milestone.latest_submission
        if latest_sub:
            latest_sub.status = 'REVISION_REQUIRED'
            latest_sub.review_feedback = feedback
            latest_sub.reviewed_by = current_user.id
            latest_sub.reviewed_at = db.func.now()
        notif = Notification(
            user_id=student.user.id,
            title=f'Revision Requested: Week {milestone.week_number}',
            message=f'Your mentor reviewed Week {milestone.week_number} and requested revisions: {feedback}',
            type='WARNING',
            link=url_for('student.week_detail', milestone_id=milestone.id)
        )
        db.session.add(notif)
        flash(f'Revision request submitted for Week {milestone.week_number}.', 'warning')

    elif action == 'unlock':
        milestone.status = 'AVAILABLE'
        milestone.unlocked_at = db.func.now()
        notif = Notification(
            user_id=student.user.id,
            title=f'Week {milestone.week_number} Manually Unlocked',
            message=f'Administrator unlocked Week {milestone.week_number} ({milestone.title}) for your project.',
            type='INFO',
            link=url_for('student.week_detail', milestone_id=milestone.id)
        )
        db.session.add(notif)
        flash(f'Week {milestone.week_number} manually unlocked.', 'info')

    milestone.assignment.internship.update_progress()
    db.session.commit()
    return redirect(url_for('admin.employee_detail', student_id=student.id))


# ─── Schedule Meeting ─────────────────────────────────────────────────────────

@admin_bp.route('/meeting/schedule', methods=['POST'])
@login_required
def schedule_meeting():
    student_id = request.form.get('student_id', type=int)
    student = Student.query.get_or_404(student_id)
    internship = student.active_internship

    title = request.form.get('title', '').strip()
    meeting_date = request.form.get('meeting_date', '').strip()
    meeting_time = request.form.get('meeting_time', '').strip()
    meeting_link = request.form.get('meeting_link', '').strip()
    host_id = request.form.get('host_id', type=int) or current_user.id
    milestone_id = request.form.get('milestone_id', type=int) or None
    meeting_notes = request.form.get('meeting_notes', '').strip()

    meeting = Meeting(
        milestone_id=milestone_id,
        internship_id=internship.id if internship else 1,
        student_id=student.id,
        host_id=host_id,
        title=title,
        meeting_date=meeting_date,
        meeting_time=meeting_time,
        meeting_link=meeting_link,
        status='SCHEDULED',
        meeting_notes=meeting_notes
    )
    db.session.add(meeting)

    notif = Notification(
        user_id=student.user.id,
        title=f'Evaluation Meeting Scheduled: {title}',
        message=f'Your mentor scheduled an evaluation session on {meeting_date} at {meeting_time}. Meeting link: {meeting_link}',
        type='INFO',
        link=url_for('student.meetings')
    )
    db.session.add(notif)
    db.session.commit()

    flash(f"Meeting '{title}' scheduled successfully for {student.user.full_name}.", 'success')
    return redirect(url_for('admin.employee_detail', student_id=student.id))


# ─── Manage Employee Tasks Dashboard ──────────────────────────────────────────

@admin_bp.route('/employee-tasks')
@login_required
def employee_tasks():
    # Filter params
    duration_filter = request.args.get('duration', 'all').lower()
    status_filter = request.args.get('status', 'all').lower()
    search_query = request.args.get('q', '').strip()

    # Metrics
    now = datetime.utcnow()
    seven_days_ago = now - timedelta(days=7)
    pending_count = WeeklySubmission.query.filter(WeeklySubmission.status.in_(['SUBMITTED', 'UNDER_REVIEW'])).count()
    redo_count = WeeklySubmission.query.filter(WeeklySubmission.status.in_(['REDO_REQUIRED', 'REVISION_REQUIRED'])).count()
    approved_this_week_count = WeeklySubmission.query.filter(
        WeeklySubmission.status.in_(['APPROVED', 'COMPLETED']),
        WeeklySubmission.reviewed_at >= seven_days_ago
    ).count()
    completed_weeks_count = WeeklyMilestone.query.filter(WeeklyMilestone.status.in_(['COMPLETED', 'APPROVED'])).count()

    # Query for submissions with eager loaded joins
    query = WeeklySubmission.query.options(
        contains_eager(WeeklySubmission.student).contains_eager(Student.user),
        contains_eager(WeeklySubmission.student).contains_eager(Student.college),
        contains_eager(WeeklySubmission.milestone).contains_eager(WeeklyMilestone.assignment).contains_eager(ProjectAssignment.project)
    ).join(
        WeeklyMilestone, WeeklySubmission.milestone_id == WeeklyMilestone.id
    ).join(
        ProjectAssignment, WeeklyMilestone.assignment_id == ProjectAssignment.id
    ).join(
        Project, ProjectAssignment.project_id == Project.id
    ).join(
        Student, WeeklySubmission.student_id == Student.id
    ).join(
        User, Student.user_id == User.id
    ).join(
        College, Student.college_id == College.id
    )

    # Duration filter
    if duration_filter == '1m':
        query = query.filter((Project.duration_months == 1) | (Project.duration_weeks == 4))
    elif duration_filter == '3m':
        query = query.filter((Project.duration_months == 3) | (Project.duration_weeks == 12))

    # Status filter
    if status_filter in ['submitted', 'under_review']:
        query = query.filter(WeeklySubmission.status.in_(['SUBMITTED', 'UNDER_REVIEW']))
    elif status_filter in ['redo_required', 'redo']:
        query = query.filter(WeeklySubmission.status.in_(['REDO_REQUIRED', 'REVISION_REQUIRED']))
    elif status_filter == 'approved':
        query = query.filter(WeeklySubmission.status == 'APPROVED')
    elif status_filter == 'completed':
        query = query.filter(WeeklySubmission.status == 'COMPLETED')

    # Search filter
    if search_query:
        search_pattern = f'%{search_query}%'
        query = query.outerjoin(Application, Application.student_id == Student.id).filter(
            (User.full_name.ilike(search_pattern)) |
            (User.employee_id.ilike(search_pattern)) |
            (Student.student_uid.ilike(search_pattern)) |
            (College.name.ilike(search_pattern)) |
            (Project.project_code.ilike(search_pattern)) |
            (Project.title.ilike(search_pattern)) |
            (Application.application_no.ilike(search_pattern))
        )

    submissions_list = query.order_by(WeeklySubmission.id.desc()).all()

    return render_template(
        'admin/employee_tasks.html',
        submissions=submissions_list,
        pending_count=pending_count,
        redo_count=redo_count,
        approved_this_week_count=approved_this_week_count,
        completed_weeks_count=completed_weeks_count,
        duration_filter=duration_filter,
        status_filter=status_filter,
        search_query=search_query
    )


# ─── Submission Review Page ───────────────────────────────────────────────────

@admin_bp.route('/submissions/<int:submission_id>/review')
@login_required
def review_submission(submission_id):
    submission = WeeklySubmission.query.get_or_404(submission_id)
    milestone = submission.milestone
    assignment = milestone.assignment
    student = submission.student
    project = assignment.project

    tasks = milestone.tasks.all()
    submission_history = WeeklySubmission.query.filter_by(
        milestone_id=milestone.id
    ).order_by(WeeklySubmission.id.desc()).all()

    evaluations_list = Evaluation.query.filter_by(
        milestone_id=milestone.id
    ).order_by(Evaluation.id.desc()).all()

    return render_template(
        'admin/submission_review.html',
        submission=submission,
        milestone=milestone,
        assignment=assignment,
        student=student,
        project=project,
        tasks=tasks,
        submission_history=submission_history,
        evaluations=evaluations_list
    )


# ─── Admin Review Action: REDO ────────────────────────────────────────────────

@admin_bp.route('/submissions/<int:submission_id>/redo', methods=['POST'])
@login_required
def submission_action_redo(submission_id):
    submission = WeeklySubmission.query.get_or_404(submission_id)
    milestone = submission.milestone
    student = submission.student

    remarks = request.form.get('admin_remarks', '').strip() or request.form.get('remarks', '').strip()
    if not remarks:
        flash('Admin Remarks are required when requesting a REDO from the student.', 'danger')
        return redirect(url_for('admin.review_submission', submission_id=submission.id))

    try:
        now = datetime.utcnow()
        submission.status = 'REDO_REQUIRED'
        submission.review_feedback = remarks
        submission.reviewed_by = current_user.id
        submission.reviewed_at = now

        milestone.status = 'REDO_REQUIRED'
        milestone.admin_notes = remarks

        eval_log = Evaluation(
            submission_id=submission.id,
            milestone_id=milestone.id,
            assignment_id=milestone.assignment_id,
            employee_id=student.id,
            admin_id=current_user.id,
            evaluator_id=current_user.id,
            action='REDO',
            remarks=remarks,
            feedback=remarks,
            result='REDO_REQUIRED',
            evaluated_at=now
        )
        db.session.add(eval_log)

        notif = Notification(
            user_id=student.user.id,
            title=f'Redo Required: Week {milestone.week_number}',
            message=f'Your submission for Week {milestone.week_number} ({milestone.title}) requires changes. Mentor Remarks: "{remarks}"',
            type='WARNING',
            link=url_for('student.week_detail', milestone_id=milestone.id)
        )
        db.session.add(notif)

        audit = AuditLog(
            actor_id=current_user.id,
            actor_role=current_user.role,
            action='SUBMISSION_REDO',
            target_entity='weekly_submissions',
            target_id=str(submission.id),
            details_json=json.dumps({
                'milestone_id': milestone.id,
                'student_id': student.id,
                'remarks': remarks
            }),
            ip_address=request.remote_addr
        )
        db.session.add(audit)

        milestone.assignment.internship.update_progress()
        db.session.commit()

        flash(f'Submission marked REDO REQUIRED. Feedback transmitted to {student.user.full_name}.', 'warning')
    except Exception as e:
        db.session.rollback()
        flash(f'Failed to process REDO action: {str(e)}', 'danger')

    return redirect(url_for('admin.review_submission', submission_id=submission.id))


# ─── Admin Review Action: VERIFY ──────────────────────────────────────────────

@admin_bp.route('/submissions/<int:submission_id>/verify', methods=['POST'])
@login_required
def submission_action_verify(submission_id):
    submission = WeeklySubmission.query.get_or_404(submission_id)
    milestone = submission.milestone
    student = submission.student

    remarks = request.form.get('admin_remarks', '').strip() or request.form.get('remarks', '').strip() or 'Work verified and approved by evaluator.'

    try:
        now = datetime.utcnow()
        submission.status = 'APPROVED'
        submission.review_feedback = remarks
        submission.reviewed_by = current_user.id
        submission.reviewed_at = now

        milestone.status = 'APPROVED'
        milestone.admin_notes = remarks
        milestone.approved_by = current_user.id
        milestone.approved_at = now

        eval_log = Evaluation(
            submission_id=submission.id,
            milestone_id=milestone.id,
            assignment_id=milestone.assignment_id,
            employee_id=student.id,
            admin_id=current_user.id,
            evaluator_id=current_user.id,
            action='VERIFY',
            remarks=remarks,
            feedback=remarks,
            result='VERIFIED',
            evaluated_at=now
        )
        db.session.add(eval_log)

        notif = Notification(
            user_id=student.user.id,
            title=f'Week {milestone.week_number} Verified',
            message=f'Your deliverables for Week {milestone.week_number} have passed verification. Evaluation notes: "{remarks}"',
            type='SUCCESS',
            link=url_for('student.week_detail', milestone_id=milestone.id)
        )
        db.session.add(notif)

        audit = AuditLog(
            actor_id=current_user.id,
            actor_role=current_user.role,
            action='SUBMISSION_VERIFY',
            target_entity='weekly_submissions',
            target_id=str(submission.id),
            details_json=json.dumps({
                'milestone_id': milestone.id,
                'student_id': student.id,
                'remarks': remarks
            }),
            ip_address=request.remote_addr
        )
        db.session.add(audit)

        milestone.assignment.internship.update_progress()
        db.session.commit()

        flash(f'Submission for Week {milestone.week_number} verified successfully.', 'success')
    except Exception as e:
        db.session.rollback()
        flash(f'Failed to verify submission: {str(e)}', 'danger')

    return redirect(url_for('admin.review_submission', submission_id=submission.id))


# ─── Admin Review Action: PROCEED TO NEXT ─────────────────────────────────────

@admin_bp.route('/submissions/<int:submission_id>/proceed-next', methods=['POST'])
@login_required
def submission_action_proceed_next(submission_id):
    submission = WeeklySubmission.query.get_or_404(submission_id)
    milestone = submission.milestone
    assignment = milestone.assignment
    student = submission.student

    # Double-click / Duplicate progression protection
    if milestone.status == 'COMPLETED':
        flash(f'Week {milestone.week_number} has already been completed and progressed.', 'info')
        return redirect(url_for('admin.employee_tasks'))

    remarks = request.form.get('admin_remarks', '').strip() or request.form.get('remarks', '').strip() or 'Milestone approved and progressed to next week.'

    try:
        now = datetime.utcnow()

        # 1. Complete current week
        milestone.status = 'COMPLETED'
        milestone.completed_at = now
        milestone.approved_by = current_user.id
        milestone.approved_at = now
        milestone.admin_notes = remarks

        # 2. Complete submission
        submission.status = 'COMPLETED'
        submission.review_feedback = remarks
        submission.reviewed_by = current_user.id
        submission.reviewed_at = now

        # 3. Progression check for next week
        next_milestone = WeeklyMilestone.query.filter_by(
            assignment_id=assignment.id,
            week_number=milestone.week_number + 1
        ).first()

        if next_milestone:
            # Unlock next week immediately with 7-day schedule
            next_milestone.status = 'AVAILABLE'
            next_milestone.unlocked_at = now
            next_milestone.started_at = now
            next_milestone.due_at = now + timedelta(days=7)

            notif = Notification(
                user_id=student.user.id,
                title=f'Week {milestone.week_number} Approved — Week {next_milestone.week_number} Unlocked!',
                message=f'Your submission for Week {milestone.week_number} ({milestone.title}) was approved by {current_user.full_name}. Week {next_milestone.week_number} ({next_milestone.title}) is now AVAILABLE.',
                type='SUCCESS',
                link=url_for('student.week_detail', milestone_id=next_milestone.id)
            )
            db.session.add(notif)
            flash_msg = f'Week {milestone.week_number} marked COMPLETED. Week {next_milestone.week_number} UNLOCKED and AVAILABLE for {student.user.full_name}.'
        else:
            # Final week completed -> 100% completion
            assignment.status = 'COMPLETED'
            assignment.internship.status = 'COMPLETED'
            assignment.internship.progress_percent = 100

            notif = Notification(
                user_id=student.user.id,
                title='All Internship Milestones Completed!',
                message=f'Congratulations! You have completed all weekly project milestones for "{assignment.project.title}". Your internship progress is 100%.',
                type='SUCCESS',
                link=url_for('student.project_detail')
            )
            db.session.add(notif)
            flash_msg = f'Final Week {milestone.week_number} COMPLETED! {student.user.full_name} has successfully completed all project milestones (100%).'

        # 4. Update overall internship progress
        assignment.internship.update_progress()

        # 5. Audit & Evaluation log
        eval_log = Evaluation(
            submission_id=submission.id,
            milestone_id=milestone.id,
            assignment_id=assignment.id,
            employee_id=student.id,
            admin_id=current_user.id,
            evaluator_id=current_user.id,
            action='PROCEED_TO_NEXT',
            remarks=remarks,
            feedback=remarks,
            result='PASSED',
            evaluated_at=now
        )
        db.session.add(eval_log)

        audit = AuditLog(
            actor_id=current_user.id,
            actor_role=current_user.role,
            action='SUBMISSION_PROCEED_TO_NEXT',
            target_entity='weekly_submissions',
            target_id=str(submission.id),
            details_json=json.dumps({
                'milestone_id': milestone.id,
                'week_number': milestone.week_number,
                'student_id': student.id,
                'remarks': remarks
            }),
            ip_address=request.remote_addr
        )
        db.session.add(audit)

        db.session.commit()
        flash(flash_msg, 'success')
    except Exception as e:
        db.session.rollback()
        flash(f'Failed to progress milestone: {str(e)}', 'danger')

    return redirect(url_for('admin.employee_tasks'))


# ─── Protected Admin Video Stream ─────────────────────────────────────────────

@admin_bp.route('/submission/<int:sub_id>/video')
@login_required
def stream_admin_submission_video(sub_id):
    """Securely stream demo video for authenticated administrators."""
    sub = WeeklySubmission.query.get_or_404(sub_id)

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

    ext = filename.rsplit('.', 1)[-1].lower() if '.' in filename else ''
    mimetype = 'video/mp4'
    if ext == 'webm':
        mimetype = 'video/webm'
    elif ext == 'mov':
        mimetype = 'video/quicktime'

    return send_file(full_path, mimetype=mimetype, conditional=True)


# ─── Legacy Evaluations & Meetings Views ──────────────────────────────────────

@admin_bp.route('/evaluations')
@login_required
def evaluations():
    pending_submissions = WeeklySubmission.query.order_by(WeeklySubmission.id.desc()).all()
    return render_template('admin/evaluations.html', submissions=pending_submissions)


@admin_bp.route('/meetings')
@login_required
def meetings():
    all_meetings = Meeting.query.order_by(Meeting.id.desc()).all()
    return render_template('admin/meetings.html', meetings=all_meetings)


