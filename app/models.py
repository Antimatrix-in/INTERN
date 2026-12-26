import json
from datetime import datetime, timezone
from flask_login import UserMixin
from werkzeug.security import generate_password_hash, check_password_hash
from sqlalchemy import event
from sqlalchemy.orm import foreign, joinedload
from app.extensions import db, login_manager

@login_manager.user_loader
def load_user(user_id):
    try:
        return User.query.options(joinedload(User.student_profile)).filter_by(id=int(user_id)).first()
    except (ValueError, TypeError):
        return None


class User(db.Model, UserMixin):
    __tablename__ = 'users'

    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(120), unique=True, nullable=False, index=True)
    employee_id = db.Column(db.String(50), unique=True, nullable=True, index=True) # AM-ADM-..., AM-MTR-..., AM-INT-...
    login_user_id = db.Column(db.String(50), unique=True, nullable=True, index=True) # Separate login User ID (e.g. AIM20260001)
    password_hash = db.Column(db.String(255), nullable=False)
    role = db.Column(db.String(20), nullable=False, default='student') # super_admin, admin, hr, mentor, evaluator, student
    name = db.Column(db.String(100), nullable=True) # Portfolio compatibility
    full_name = db.Column(db.String(100), nullable=False)
    phone = db.Column(db.String(20), nullable=True)
    avatar_url = db.Column(db.String(255), nullable=True)
    is_active = db.Column(db.Boolean, default=True)
    must_change_password = db.Column(db.Boolean, default=False)
    password_changed_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    def __init__(self, **kwargs):
        if 'full_name' in kwargs and 'name' not in kwargs:
            kwargs['name'] = kwargs['full_name']
        elif 'name' in kwargs and 'full_name' not in kwargs:
            kwargs['full_name'] = kwargs['name']
        super().__init__(**kwargs)

    # Relationships
    student_profile = db.relationship('Student', backref='user', uselist=False, cascade='all, delete-orphan')
    notifications = db.relationship('Notification', backref='user', lazy='dynamic', cascade='all, delete-orphan', order_by='Notification.id.desc()')
    audit_logs = db.relationship('AuditLog', backref='actor', lazy='dynamic')

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        if not self.password_hash or not password:
            return False

        # 1. Standard Werkzeug hash check (scrypt, pbkdf2:sha256, sha256, etc.)
        try:
            if check_password_hash(self.password_hash, password):
                return True
        except Exception:
            pass

        # 2. Check for bcrypt hash ($2b$, $2a$, $2y$, etc.)
        if isinstance(self.password_hash, str) and self.password_hash.startswith(('$2b$', '$2a$', '$2y$', '$2x$')):
            try:
                import bcrypt
                if bcrypt.checkpw(password.encode('utf-8'), self.password_hash.encode('utf-8')):
                    return True
            except Exception:
                pass

        # 3. Check for raw SHA256 hex digest
        try:
            import hashlib
            if hashlib.sha256(password.encode('utf-8')).hexdigest() == self.password_hash:
                return True
        except Exception:
            pass

        # 4. Fallback if stored as plaintext during temporary credential migration
        if self.password_hash == password:
            return True

        return False

    @property
    def is_admin_or_staff(self):
        try:
            from flask import session, has_request_context
            if has_request_context() and session.get('auth_realm') == 'employee':
                return False
        except Exception:
            pass
        return self.role in ['super_admin', 'admin', 'hr', 'mentor', 'evaluator']

    def __repr__(self):
        return f'<User {self.email} ({self.role})>'


@event.listens_for(User, 'before_insert')
@event.listens_for(User, 'before_update')
def sync_user_names(mapper, connection, target):
    """Ensure both name and full_name are populated for cross-system Supabase compatibility."""
    if target.full_name and not target.name:
        target.name = target.full_name
    elif target.name and not target.full_name:
        target.full_name = target.name


class College(db.Model):
    __tablename__ = 'colleges'

    id = db.Column(db.Integer, primary_key=True)
    code = db.Column(db.String(20), unique=True, nullable=False)
    name = db.Column(db.String(200), nullable=False)
    state = db.Column(db.String(100), nullable=False)
    city = db.Column(db.String(100), nullable=False)
    is_active = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    # Relationships
    departments = db.relationship('Department', backref='college', cascade='all, delete-orphan')
    students = db.relationship('Student', backref='college', lazy='dynamic')

    def __repr__(self):
        return f'<College {self.code} - {self.name}>'


class Department(db.Model):
    __tablename__ = 'departments'

    id = db.Column(db.Integer, primary_key=True)
    college_id = db.Column(db.Integer, db.ForeignKey('colleges.id', ondelete='CASCADE'), nullable=False)
    code = db.Column(db.String(20), nullable=False)
    name = db.Column(db.String(150), nullable=False)
    is_active = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    students = db.relationship('Student', backref='department', lazy='dynamic')

    def __repr__(self):
        return f'<Department {self.name}>'


class Student(db.Model):
    __tablename__ = 'students'

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), unique=True, nullable=False)
    student_uid = db.Column(db.String(50), unique=True, nullable=False, index=True) # AM-INT-2026-001 / AM-STU-...
    dob = db.Column(db.String(20), nullable=True)
    gender = db.Column(db.String(30), nullable=True)
    college_id = db.Column(db.Integer, db.ForeignKey('colleges.id'), nullable=False)
    department_id = db.Column(db.Integer, db.ForeignKey('departments.id'), nullable=False)
    roll_number = db.Column(db.String(50), nullable=False)
    degree = db.Column(db.String(150), nullable=False)
    current_year = db.Column(db.String(50), nullable=False)
    graduation_year = db.Column(db.String(10), nullable=False)
    aadhaar_masked = db.Column(db.String(30), nullable=True) # XXXX XXXX 4821
    is_verified = db.Column(db.Boolean, default=False)
    profile_completed = db.Column(db.Boolean, default=False, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    # Relationships
    applications = db.relationship('Application', backref='student', lazy='dynamic', cascade='all, delete-orphan')
    internships = db.relationship('Internship', backref='student', lazy='dynamic')
    documents = db.relationship('Document', backref='student', lazy='dynamic', cascade='all, delete-orphan')
    payments = db.relationship('Payment', primaryjoin="foreign(Payment.student_id) == Student.id", lazy='dynamic')
    submissions = db.relationship('WeeklySubmission', back_populates='student', lazy='dynamic', cascade='all, delete-orphan')
    meetings = db.relationship('Meeting', back_populates='student', lazy='dynamic')

    @property
    def active_internship(self):
        if hasattr(self, '_preloaded_active_internship'):
            return self._preloaded_active_internship
        return self.internships.order_by(Internship.id.desc()).first()

    @property
    def first_application(self):
        if hasattr(self, '_preloaded_application'):
            return self._preloaded_application
        return self.applications.first()

    def __repr__(self):
        return f'<Student {self.student_uid} - {self.user.full_name if self.user else ""}>'


class InternshipPlan(db.Model):
    __tablename__ = 'internship_plans'

    id = db.Column(db.Integer, primary_key=True)
    plan_code = db.Column(db.String(50), unique=True, nullable=False) # 1_MONTH_PROJECT, 3_MONTH_PROFESSIONAL
    title = db.Column(db.String(100), nullable=False)
    duration_months = db.Column(db.Integer, nullable=False)
    fee = db.Column(db.Float, nullable=False)
    currency = db.Column(db.String(10), default='INR')
    description = db.Column(db.Text, nullable=False)
    features_json = db.Column(db.Text, nullable=False)
    badge = db.Column(db.String(50), nullable=True)
    is_active = db.Column(db.Boolean, default=True)

    applications = db.relationship('Application', backref='plan', lazy='dynamic')
    internships = db.relationship('Internship', backref='plan', lazy='dynamic')

    @property
    def features(self):
        try:
            return json.loads(self.features_json)
        except:
            return []

    def __repr__(self):
        return f'<InternshipPlan {self.title}>'


class Application(db.Model):
    __tablename__ = 'applications'

    id = db.Column(db.Integer, primary_key=True)
    application_no = db.Column(db.String(30), unique=True, nullable=False, index=True) # AM-APP-2026-0001
    # student_id is nullable: career applications exist BEFORE employee conversion
    student_id = db.Column(db.Integer, db.ForeignKey('students.id', ondelete='CASCADE'), nullable=True)
    plan_id = db.Column(db.Integer, db.ForeignKey('internship_plans.id'), nullable=True)
    status = db.Column(db.String(30), default='APPROVED') # DRAFT, SUBMITTED, PAYMENT_PENDING, PAID, DOCUMENT_PENDING, UNDER_REVIEW, VERIFIED, REJECTED, APPROVED
    consent_agreed = db.Column(db.Boolean, default=True)
    consent_version = db.Column(db.String(20), default='v1.0-2026')
    consent_timestamp = db.Column(db.DateTime, default=datetime.utcnow)
    ip_address = db.Column(db.String(50), nullable=True)
    notes = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    # Career application candidate fields (populated before student/employee onboarding)
    candidate_name = db.Column(db.String(150), nullable=True)
    candidate_email = db.Column(db.String(150), nullable=True)
    candidate_phone = db.Column(db.String(30), nullable=True)
    candidate_dob = db.Column(db.String(20), nullable=True)
    candidate_gender = db.Column(db.String(30), nullable=True)
    college_name = db.Column(db.String(200), nullable=True)
    department_name = db.Column(db.String(150), nullable=True)
    course = db.Column(db.String(150), nullable=True)
    year_of_study = db.Column(db.String(50), nullable=True)
    roll_number = db.Column(db.String(50), nullable=True)
    applied_role = db.Column(db.String(100), nullable=True)
    city = db.Column(db.String(100), nullable=True)
    state = db.Column(db.String(100), nullable=True)
    aadhaar_masked = db.Column(db.String(30), nullable=True)
    # Employee conversion tracking
    is_converted_to_employee = db.Column(db.Boolean, default=False)
    converted_employee_id = db.Column(db.String(50), nullable=True)  # AM-INT-XXXX

    # Relationships
    payments = db.relationship('Payment', primaryjoin="foreign(Payment.application_id) == Application.id", lazy='dynamic')
    internship = db.relationship('Internship', backref='application', uselist=False)

    def __repr__(self):
        return f'<Application {self.application_no} - {self.status}>'


class Payment(db.Model):
    __tablename__ = 'payments'

    id = db.Column(db.Integer, primary_key=True)
    # Canonical Anti-Matrix Corporate fields:
    application_id = db.Column(db.Integer, nullable=True) # Foreign key to job_applications.id in production (nullable for direct student completion payments)
    cashfree_order_id = db.Column(db.String(100), unique=True, nullable=False, index=True)
    cashfree_payment_session_id = db.Column(db.String(255), nullable=True)
    amount = db.Column(db.Float, nullable=False)
    currency = db.Column(db.String(10), default='INR', nullable=False)
    payment_status = db.Column(db.String(50), default='paid', nullable=False) # Canonical: 'paid', 'pending', 'failed'
    gateway = db.Column(db.String(50), default='cashfree', nullable=False)
    gateway_env = db.Column(db.String(20), nullable=True, index=True)
    cf_payment_id = db.Column(db.String(100), nullable=True)
    gateway_response = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)

    # Additional backward-compatible columns used by Internship Portal:
    student_id = db.Column(db.Integer, nullable=True)
    internship_id = db.Column(db.Integer, db.ForeignKey('internships.id'), nullable=True)
    duration_months = db.Column(db.Integer, nullable=True)
    base_amount = db.Column(db.Float, nullable=True)
    gst_rate = db.Column(db.Float, nullable=True)
    gst_amount = db.Column(db.Float, nullable=True)
    transaction_id = db.Column(db.String(100), nullable=True, index=True)
    order_id = db.Column(db.String(100), nullable=True)
    handoff_reference = db.Column(db.String(100), nullable=True, index=True)
    status = db.Column(db.String(20), nullable=True) # Secondary alias for payment_status
    payment_method = db.Column(db.String(50), default='ONLINE', nullable=True)
    gateway_response_json = db.Column(db.Text, nullable=True)
    paid_at = db.Column(db.DateTime, nullable=True)

    # Relationships
    student = db.relationship('Student', primaryjoin="foreign(Payment.student_id) == Student.id", uselist=False, overlaps="payments")
    internship = db.relationship('Internship', foreign_keys=[internship_id], backref=db.backref('payments', lazy='dynamic'))

    def __init__(self, **kwargs):
        # 1. Synchronize order_id and cashfree_order_id
        if 'order_id' in kwargs and 'cashfree_order_id' not in kwargs:
            kwargs['cashfree_order_id'] = kwargs['order_id']
        elif 'cashfree_order_id' in kwargs and 'order_id' not in kwargs:
            kwargs['order_id'] = kwargs['cashfree_order_id']

        # 2. Normalize and synchronize status and payment_status
        if 'status' in kwargs and 'payment_status' not in kwargs:
            st = str(kwargs['status']).lower()
            if st in ('successful', 'success', 'paid', 'completed'):
                kwargs['payment_status'] = 'paid'
            elif st in ('failed', 'rejected', 'cancelled'):
                kwargs['payment_status'] = 'failed'
            else:
                kwargs['payment_status'] = 'pending'
        elif 'payment_status' in kwargs and 'status' not in kwargs:
            ps = str(kwargs['payment_status']).lower()
            if ps in ('paid', 'success', 'successful'):
                kwargs['status'] = 'SUCCESSFUL'
            elif ps in ('failed', 'rejected'):
                kwargs['status'] = 'FAILED'
            else:
                kwargs['status'] = 'PENDING'

        # 3. Ensure mandatory defaults
        if 'gateway' not in kwargs:
            kwargs['gateway'] = 'cashfree'
        if 'currency' not in kwargs:
            kwargs['currency'] = 'INR'
        if 'updated_at' not in kwargs:
            kwargs['updated_at'] = datetime.utcnow()

        super().__init__(**kwargs)

    def __repr__(self):
        return f'<Payment {self.cashfree_order_id or self.transaction_id} - {self.payment_status}>'


@event.listens_for(Payment, 'before_insert')
@event.listens_for(Payment, 'before_update')
def sync_payment_order_ids(mapper, connection, target):
    """Ensure both order_id and cashfree_order_id are populated for cross-system Supabase compatibility."""
    if target.order_id and not target.cashfree_order_id:
        target.cashfree_order_id = target.order_id
    elif target.cashfree_order_id and not target.order_id:
        target.order_id = target.cashfree_order_id


@event.listens_for(Payment, 'before_insert')
@event.listens_for(Payment, 'before_update')
def sync_payment_status(mapper, connection, target):
    """Ensure canonical payment_status ('paid', 'pending', 'failed') and secondary status are synchronized."""
    if not target.payment_status:
        if target.status:
            st = str(target.status).lower()
            if st in ('successful', 'success', 'paid', 'completed'):
                target.payment_status = 'paid'
            elif st in ('failed', 'rejected', 'cancelled'):
                target.payment_status = 'failed'
            else:
                target.payment_status = 'pending'
        else:
            target.payment_status = 'paid'
    if not target.status:
        target.status = 'SUCCESSFUL' if str(target.payment_status).lower() in ('paid', 'success', 'successful') else ('FAILED' if str(target.payment_status).lower() in ('failed', 'rejected') else 'PENDING')
    if not target.gateway:
        target.gateway = 'cashfree'
    if not target.currency:
        target.currency = 'INR'
    if not target.updated_at:
        target.updated_at = datetime.utcnow()


class Internship(db.Model):
    __tablename__ = 'internships'

    id = db.Column(db.Integer, primary_key=True)
    internship_no = db.Column(db.String(30), unique=True, nullable=False, index=True) # AM-INT-2026-0001
    student_id = db.Column(db.Integer, db.ForeignKey('students.id'), nullable=False)
    application_id = db.Column(db.Integer, db.ForeignKey('applications.id'), nullable=True)
    plan_id = db.Column(db.Integer, db.ForeignKey('internship_plans.id'), nullable=False)
    status = db.Column(db.String(20), default='ACTIVE') # NOT_STARTED, ACTIVE, ON_HOLD, COMPLETED, TERMINATED
    start_date = db.Column(db.String(20), nullable=False)
    end_date = db.Column(db.String(20), nullable=False)
    progress_percent = db.Column(db.Integer, default=0)
    current_stage = db.Column(db.String(200), default='Week 1 Understanding')
    mentor_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    admin_approval_status = db.Column(db.String(30), default='PENDING', nullable=True) # PENDING, APPROVED, REJECTED
    completion_approved_at = db.Column(db.DateTime, nullable=True)
    completion_approved_by = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    completion_notes = db.Column(db.Text, nullable=True)
    domain = db.Column(db.String(120), nullable=True)
    canonical_domain = db.Column(db.String(32), nullable=True, index=True)
    domain_review_required = db.Column(db.Boolean, default=False, nullable=False)
    domain_mismatch_flag = db.Column(db.Boolean, default=False, nullable=False)
    allocation_status = db.Column(db.String(40), default='PENDING', nullable=True) # PENDING, ALLOCATED, PENDING_ALLOCATION, AWAITING_ALLOCATION
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    # Relationships
    mentor = db.relationship('User', foreign_keys=[mentor_id])
    completion_approver = db.relationship('User', foreign_keys=[completion_approved_by])
    assignments = db.relationship('ProjectAssignment', backref='internship', lazy='dynamic', cascade='all, delete-orphan')
    issued_documents = db.relationship('IssuedDocument', backref='internship', lazy='dynamic')
    verification = db.relationship('CertificateVerification', backref='internship', uselist=False)
    meetings = db.relationship('Meeting', back_populates='internship', lazy='dynamic')

    @property
    def assigned_mentor(self):
        """
        Returns the assigned mentor only if they are one of the four approved mentors.
        Invalid or legacy mentors (e.g. Dr. Rajesh Sharma) will return None.
        """
        if self.mentor and self.mentor.email in (
            'praveen@antimatrix.co.in',
            'satishkumar@antimatrix.co.in',
            'rohit@antimatrix.co.in',
            'bharatbabu@antimatrix.co.in'
        ):
            return self.mentor
        return None

    @property
    def assigned_mentor_name(self):
        """Returns the exact canonical name of the assigned mentor, or None."""
        m = self.assigned_mentor
        if not m:
            return None
        names = {
            'praveen@antimatrix.co.in': 'Praveen',
            'satishkumar@antimatrix.co.in': 'Satish Kumar',
            'rohit@antimatrix.co.in': 'Rohit',
            'bharatbabu@antimatrix.co.in': 'Bharath',
        }
        return names.get(m.email, m.full_name)

    @property
    def assigned_mentor_email(self):
        """
        Returns the official Anti-Matrix email of the assigned mentor, or None.
        Display-only resolution using canonical mentor mappings without modifying database.
        """
        name = self.assigned_mentor_name
        if not name:
            return None
        from app.services.mentor_service import get_canonical_mentor_email
        return get_canonical_mentor_email(name)

    @property
    def active_assignment(self):
        if hasattr(self, '_preloaded_active_assignment'):
            return self._preloaded_active_assignment
        primary = self.assignments.filter(
            ProjectAssignment.status != 'REASSIGNED',
            db.or_(ProjectAssignment.is_active == True, ProjectAssignment.is_active.is_(None))
        ).order_by(ProjectAssignment.id.desc()).first()
        if primary:
            return primary
        return self.assignments.filter(
            ProjectAssignment.status != 'REASSIGNED'
        ).order_by(ProjectAssignment.id.desc()).first()

    @property
    def historical_assignments(self):
        return self.assignments.order_by(ProjectAssignment.id.desc()).all()

    @property
    def effective_domain(self):
        if self.domain and self.domain.strip():
            return self.domain.strip()
        try:
            from app.models import CandidateAccountIssuance
            cai = CandidateAccountIssuance.query.filter_by(internship_id=self.id).first()
            if cai:
                from app.services.domain_service import DomainService
                canon, _, _, preserved = DomainService.resolve_candidate_domain(cai.department, cai.offered_role)
                if preserved:
                    return preserved
                if canon:
                    return DomainService.get_display_name(canon)
        except Exception:
            pass
        if self.application and getattr(self.application, 'applied_role', None):
            return self.application.applied_role.strip()
        if self.student and self.student.department:
            return self.student.department.name
        return None

    @property
    def effective_canonical_domain(self):
        from app.services.domain_service import DomainService
        if getattr(self, 'canonical_domain', None) in DomainService.CANONICAL_CODES:
            return self.canonical_domain
        return DomainService.normalize_domain(self.effective_domain)

    @property
    def canonical_domain_display(self):
        from app.services.domain_service import DomainService
        canon = self.effective_canonical_domain
        return DomainService.get_display_name(canon or self.effective_domain)

    @property
    def is_pending_allocation(self):
        return (self.allocation_status or '').upper() in ('PENDING_ALLOCATION', 'AWAITING_ALLOCATION') or self.active_assignment is None

    @property
    def has_domain_or_duration_mismatch(self):
        assign = self.active_assignment
        if not assign or not assign.project:
            return False
        proj = assign.project
        emp_dur = self.effective_duration_months
        if emp_dur and proj.duration_months and int(emp_dur) != int(proj.duration_months):
            return True
        emp_dom = self.effective_canonical_domain
        proj_dom = proj.effective_canonical_domain
        if emp_dom and proj_dom and emp_dom != proj_dom:
            return True
        if getattr(self, 'domain_review_required', False) or getattr(self, 'domain_mismatch_flag', False):
            return True
        return False

    @property
    def effective_duration_months(self):
        if self.plan and getattr(self.plan, 'duration_months', None) in (1, 3):
            return int(self.plan.duration_months)
        prog_type = getattr(self.student, 'program_type', None) if self.student else None
        if prog_type in ('1_month', '3_month'):
            return 1 if prog_type == '1_month' else 3
        return None

    def update_progress(self):
        assignment = self.active_assignment
        if assignment:
            milestones = assignment.weekly_milestones.all()
            if milestones:
                completed = sum(1 for m in milestones if m.status in ['COMPLETED', 'APPROVED'])
                self.progress_percent = int((completed / len(milestones)) * 100)
                active_m = next((m for m in milestones if m.status in ['AVAILABLE', 'IN_PROGRESS', 'SUBMITTED', 'UNDER_REVIEW', 'REDO_REQUIRED', 'REVISION_REQUIRED']), None)
                if active_m:
                    self.current_stage = f"Week {active_m.week_number} ({active_m.status.replace('_', ' ').title()})"[:190]
                elif completed == len(milestones):
                    self.current_stage = "All Milestones Completed"
                db.session.commit()

    @property
    def is_completion_approved(self):
        return (self.admin_approval_status or '').upper() == 'APPROVED'

    @property
    def completion_fee_breakdown(self):
        from app.services.pricing_service import calculate_completion_fee_breakdown
        duration = self.plan.duration_months if self.plan else 1
        return calculate_completion_fee_breakdown(duration_months=duration)

    @property
    def completion_fee(self):
        return float(self.completion_fee_breakdown['total_amount'])

    @property
    def is_requirements_completed(self):
        assignment = self.active_assignment
        if not assignment:
            return False
        milestones = assignment.weekly_milestones.all()
        if not milestones:
            return False
        return all(m.status in ['COMPLETED', 'APPROVED'] for m in milestones) and (self.progress_percent >= 100 or self.status == 'COMPLETED')

    @property
    def is_submissions_reviewed(self):
        assignment = self.active_assignment
        if not assignment:
            return False
        milestones = assignment.weekly_milestones.order_by(WeeklyMilestone.week_number.asc()).all()
        if not milestones:
            return False
        for m in milestones:
            for sub in m.submissions.all():
                if sub.status in ['SUBMITTED', 'UNDER_REVIEW', 'REVISION_REQUIRED', 'REDO_REQUIRED']:
                    return False
        final_milestone = milestones[-1]
        final_subs = final_milestone.submissions.all()
        if final_subs:
            if not any(s.status in ['APPROVED', 'COMPLETED'] for s in final_subs):
                return False
        return True

    @property
    def is_completion_fee_account_allowed(self):
        """
        Safeguard for temporary ₹1 completion test pricing:
        When RESTRICT_TEMP_FEE_TO_TEST_ACCOUNT is enabled, allow checkout ONLY for
        explicitly designated admin-owned test accounts so real students cannot
        claim certificates at temporary test pricing.
        """
        try:
            from flask import current_app
            if not current_app.config.get('RESTRICT_TEMP_FEE_TO_TEST_ACCOUNT', True):
                return True
            user = self.student.user if self.student else None
            if not user:
                return False
            allowed_emails = [
                str(e).strip().lower()
                for e in (current_app.config.get('TEST_PAYMENT_ALLOWED_EMAILS') or [])
                if str(e).strip()
            ]
            allowed_uids = [
                str(u).strip().upper()
                for u in (current_app.config.get('TEST_PAYMENT_ALLOWED_USER_IDS') or [])
                if str(u).strip()
            ]
            user_email = (user.email or '').strip().lower()
            user_login_id = (user.login_user_id or '').strip().upper()
            user_emp_id = (user.employee_id or '').strip().upper()
            return (
                (user_email and user_email in allowed_emails) or
                (user_login_id and user_login_id in allowed_uids) or
                (user_emp_id and user_emp_id in allowed_uids)
            )
        except Exception:
            return False

    @property
    def is_eligible_for_payment(self):
        """
        Student must satisfy all conditions:
        1. Internship requirements are completed.
        2. Required submissions are reviewed (including final week).
        3. Admin explicitly approves internship completion.
        4. Student's account is active and allowed under completion-fee pricing rules.
        """
        if not self.student or not self.student.user or not self.student.user.is_active:
            return False
        if not self.is_requirements_completed:
            return False
        if not self.is_submissions_reviewed:
            return False
        if not self.is_completion_approved:
            return False
        if not self.is_completion_fee_account_allowed:
            return False
        return True

    @property
    def successful_payment(self):
        """Returns verified successful post-completion payment specifically for this internship."""
        from flask import current_app
        from app.models import Payment
        q = Payment.query.filter(
            Payment.internship_id == self.id,
            (
                (Payment.payment_status.in_(['paid', 'PAID', 'SUCCESS', 'SUCCESSFUL', 'completed'])) |
                (Payment.status.in_(['paid', 'PAID', 'SUCCESS', 'SUCCESSFUL', 'COMPLETED']))
            )
        )
        if current_app.config.get('INTERNSHIP_REQUIRE_PRODUCTION_PAYMENT', False):
            q = q.filter(Payment.gateway_env == 'production')
        return q.order_by(Payment.id.desc()).first()

    @property
    def is_payment_verified(self):
        return bool(self.successful_payment)

    @property
    def latest_payment_record(self):
        if hasattr(self, '_preloaded_latest_payment'):
            return self._preloaded_latest_payment
        from app.models import Payment
        return Payment.query.filter(
            Payment.internship_id == self.id
        ).order_by(Payment.id.desc()).first()

    @property
    def payment_status_state(self):
        """
        Supported states:
        - NOT_ELIGIBLE
        - PAYMENT_PENDING
        - PAYMENT_SUCCESS
        - PAYMENT_FAILED
        - PAYMENT_CANCELLED
        """
        if not self.is_eligible_for_payment:
            return 'NOT_ELIGIBLE'
        if self.is_payment_verified:
            return 'PAYMENT_SUCCESS'
        latest = self.latest_payment_record
        if latest:
            pst = str(latest.payment_status or latest.status or '').lower()
            if pst in ('paid', 'success', 'successful', 'completed'):
                return 'PAYMENT_SUCCESS'
            if pst in ('failed', 'failure', 'rejected'):
                return 'PAYMENT_FAILED'
            if pst in ('cancelled', 'canceled', 'user_dropped'):
                return 'PAYMENT_CANCELLED'
            return 'PAYMENT_PENDING'
        return 'PAYMENT_PENDING'

    def __repr__(self):
        return f'<Internship {self.internship_no} - {self.status}>'


class PaymentHandoff(db.Model):
    __tablename__ = 'payment_handoffs'

    id = db.Column(db.Integer, primary_key=True)
    handoff_token = db.Column(db.String(128), unique=True, nullable=False, index=True)
    reference_id = db.Column(db.String(100), unique=True, nullable=False, index=True)
    student_id = db.Column(db.Integer, db.ForeignKey('students.id'), nullable=False, index=True)
    internship_id = db.Column(db.Integer, db.ForeignKey('internships.id'), nullable=False, index=True)
    duration_months = db.Column(db.Integer, nullable=True)
    base_amount = db.Column(db.Float, nullable=True)
    gst_rate = db.Column(db.Float, nullable=True)
    gst_amount = db.Column(db.Float, nullable=True)
    amount = db.Column(db.Float, nullable=False)
    currency = db.Column(db.String(10), default='INR', nullable=False)
    purpose = db.Column(db.String(255), default='Internship Completion Credential Verification', nullable=False)
    status = db.Column(db.String(30), default='PENDING', nullable=False) # PENDING, CONSUMED, EXPIRED, CANCELLED
    is_consumed = db.Column(db.Boolean, default=False, nullable=False)
    consumed_at = db.Column(db.DateTime, nullable=True)
    expires_at = db.Column(db.DateTime, nullable=False)
    payment_id = db.Column(db.Integer, db.ForeignKey('payments.id'), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)

    # Relationships
    student = db.relationship('Student', foreign_keys=[student_id], backref=db.backref('payment_handoffs', lazy='dynamic'))
    internship = db.relationship('Internship', foreign_keys=[internship_id], backref=db.backref('payment_handoffs', lazy='dynamic'))
    payment = db.relationship('Payment', foreign_keys=[payment_id])

    @property
    def is_expired(self):
        return datetime.utcnow() > self.expires_at

    @property
    def is_valid(self):
        return (not self.is_consumed) and (self.status == 'PENDING') and (not self.is_expired)

    def to_dict(self):
        return {
            'reference_id': self.reference_id,
            'handoff_token': self.handoff_token,
            'student_id': self.student_id,
            'student_name': self.student.user.full_name if (self.student and self.student.user) else '',
            'student_email': self.student.user.email if (self.student and self.student.user) else '',
            'student_uid': self.student.student_uid if self.student else '',
            'employee_id': self.student.user.employee_id if (self.student and self.student.user) else '',
            'internship_id': self.internship_id,
            'internship_no': self.internship.internship_no if self.internship else '',
            'plan_title': self.internship.plan.title if (self.internship and self.internship.plan) else 'Project Internship',
            'duration_months': self.duration_months if self.duration_months else (self.internship.plan.duration_months if (self.internship and self.internship.plan) else 1),
            'base_amount': float(self.base_amount) if self.base_amount is not None else float(self.amount),
            'gst_rate': float(self.gst_rate) if self.gst_rate is not None else 0.0,
            'gst_amount': float(self.gst_amount) if self.gst_amount is not None else 0.0,
            'amount': float(self.amount),
            'currency': self.currency,
            'purpose': self.purpose,
            'status': self.status,
            'is_consumed': self.is_consumed,
            'is_valid': self.is_valid,
            'is_expired': self.is_expired,
            'expires_at': self.expires_at.isoformat() if self.expires_at else None,
            'created_at': self.created_at.isoformat() if self.created_at else None
        }

    def __repr__(self):
        return f'<PaymentHandoff {self.reference_id} - {self.status}>'


class Document(db.Model):
    __tablename__ = 'documents'

    id = db.Column(db.Integer, primary_key=True)
    student_id = db.Column(db.Integer, db.ForeignKey('students.id'), nullable=False)
    application_id = db.Column(db.Integer, db.ForeignKey('applications.id'), nullable=True)
    doc_type = db.Column(db.String(30), nullable=False) # AADHAAR, COLLEGE_ID, RESUME, PHOTO
    file_name = db.Column(db.String(255), nullable=False)
    file_path = db.Column(db.String(255), nullable=False)
    file_size = db.Column(db.Integer, nullable=False)
    mime_type = db.Column(db.String(100), nullable=False)
    status = db.Column(db.String(30), default='UPLOADED') # NOT_UPLOADED, UPLOADED, UNDER_REVIEW, APPROVED, REJECTED, RE_UPLOAD_REQUIRED
    rejection_reason = db.Column(db.Text, nullable=True)
    uploaded_at = db.Column(db.DateTime, default=datetime.utcnow)
    verified_at = db.Column(db.DateTime, nullable=True)
    verified_by = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)

    verifier = db.relationship('User', foreign_keys=[verified_by])

    def __repr__(self):
        return f'<Document {self.doc_type} - {self.status}>'


class Project(db.Model):
    __tablename__ = 'projects'

    id = db.Column(db.Integer, primary_key=True)
    project_code = db.Column(db.String(60), unique=True, nullable=False)
    title = db.Column(db.String(200), nullable=False)
    domain = db.Column(db.String(100), nullable=False)
    canonical_domain = db.Column(db.String(32), nullable=True, index=True)
    content_hash = db.Column(db.String(64), nullable=True)
    description = db.Column(db.Text, nullable=True, default='')
    problem_statement = db.Column(db.Text, nullable=True)
    expected_outcome = db.Column(db.Text, nullable=True)
    objectives_json = db.Column(db.Text, nullable=True, default='[]')
    tech_stack_json = db.Column(db.Text, nullable=True, default='[]')
    requirements_json = db.Column(db.Text, nullable=True, default='[]')
    instructions_md = db.Column(db.Text, nullable=True, default='')
    reference_links_json = db.Column(db.Text, nullable=True, default='[]')
    project_type = db.Column(db.String(100), nullable=True) # Real-Time AI/ML Web Application, etc.
    deployment = db.Column(db.String(100), nullable=True) # Localhost, Cloud, etc.
    cloud_required = db.Column(db.Boolean, default=False)
    paid_api_required = db.Column(db.Boolean, default=False)
    github_required = db.Column(db.Boolean, default=True)
    modules_json = db.Column(db.Text, nullable=True)
    restrictions_json = db.Column(db.Text, nullable=True)
    final_deliverable_json = db.Column(db.Text, nullable=True)
    evaluation_json = db.Column(db.Text, nullable=True)
    expected_deliverables_json = db.Column(db.Text, nullable=True, default='[]')
    prerequisites_json = db.Column(db.Text, nullable=True, default='[]')
    source_json = db.Column(db.Text, nullable=True)
    source_json_name = db.Column(db.String(255), nullable=True)
    duration_weeks = db.Column(db.Integer, default=4) # 4 or 12
    duration_months = db.Column(db.Integer, default=1) # 1 or 3
    difficulty = db.Column(db.String(50), default='Intermediate') # Beginner, Intermediate, Advanced, Easy to Medium, etc.
    is_active = db.Column(db.Boolean, default=True)
    is_archived = db.Column(db.Boolean, default=False, nullable=False)
    version = db.Column(db.Integer, default=1, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    assignments = db.relationship('ProjectAssignment', backref='project', lazy='dynamic')
    project_weeks = db.relationship('ProjectWeek', backref='project', lazy='dynamic', cascade='all, delete-orphan', order_by='ProjectWeek.week_number.asc()')

    @property
    def problem_id(self):
        """Alias for project_code ensuring seamless Problem ID compatibility."""
        return self.project_code

    @problem_id.setter
    def problem_id(self, val):
        self.project_code = val

    @property
    def project_title(self):
        return self.title

    @project_title.setter
    def project_title(self, val):
        self.title = val

    @property
    def level(self):
        return self.difficulty

    @level.setter
    def level(self, val):
        self.difficulty = val

    @property
    def duration_display(self):
        return f"{self.duration_months} Month{'s' if self.duration_months > 1 else ''}"

    @property
    def effective_canonical_domain(self):
        from app.services.domain_service import DomainService
        if getattr(self, 'canonical_domain', None) in DomainService.CANONICAL_CODES:
            return self.canonical_domain
        return DomainService.normalize_domain(self.domain)

    @property
    def canonical_domain_display(self):
        from app.services.domain_service import DomainService
        canon = self.effective_canonical_domain
        if canon:
            return DomainService.get_display_name(canon)
        return self.domain or 'Unclassified'

    @property
    def status(self):
        if getattr(self, 'is_archived', False):
            return 'ARCHIVED'
        return 'ACTIVE' if self.is_active else 'INACTIVE'

    @status.setter
    def status(self, val):
        if isinstance(val, bool):
            self.is_active = val
            if val:
                self.is_archived = False
        else:
            upper_val = str(val).upper()
            if upper_val == 'ARCHIVED':
                self.is_archived = True
                self.is_active = False
            else:
                self.is_archived = False
                self.is_active = (upper_val == 'ACTIVE')

    @property
    def total_weeks(self):
        return self.duration_weeks or (4 if self.duration_months == 1 else 12)

    @property
    def total_tasks_count(self):
        try:
            return sum(w.tasks.count() for w in self.project_weeks.all())
        except Exception:
            return 0

    @property
    def active_colleges_count(self):
        """Count of distinct colleges with active assignments for this project."""
        if hasattr(self, '_preloaded_active_colleges_count'):
            return self._preloaded_active_colleges_count
        try:
            from app.models import Student, Internship, ProjectAssignment
            count = db.session.query(Student.college_id).join(
                Internship, Internship.student_id == Student.id
            ).join(
                ProjectAssignment, ProjectAssignment.internship_id == Internship.id
            ).filter(
                ProjectAssignment.project_id == self.id,
                ProjectAssignment.status.in_(['ASSIGNED', 'IN_PROGRESS', 'SUBMITTED', 'REVISION_REQUIRED', 'UNDER_EVALUATION', 'ACTIVE']),
                Internship.status == 'ACTIVE'
            ).distinct().count()
            return count
        except Exception:
            return 0

    @property
    def total_colleges_count(self):
        """Count of distinct colleges with any assignments for this project."""
        try:
            from app.models import Student, Internship, ProjectAssignment
            count = db.session.query(Student.college_id).join(
                Internship, Internship.student_id == Student.id
            ).join(
                ProjectAssignment, ProjectAssignment.internship_id == Internship.id
            ).filter(
                ProjectAssignment.project_id == self.id
            ).distinct().count()
            return count
        except Exception:
            return 0

    @property
    def objectives(self):
        try: return json.loads(self.objectives_json) if self.objectives_json else []
        except: return []

    @property
    def tech_stack(self):
        try: return json.loads(self.tech_stack_json) if self.tech_stack_json else []
        except: return []

    @property
    def requirements(self):
        try: return json.loads(self.requirements_json) if self.requirements_json else []
        except: return []

    @property
    def reference_links(self):
        try: return json.loads(self.reference_links_json) if self.reference_links_json else []
        except: return []

    @property
    def modules(self):
        try: return json.loads(self.modules_json) if self.modules_json else []
        except: return []

    @property
    def restrictions(self):
        try: return json.loads(self.restrictions_json) if self.restrictions_json else []
        except: return []

    @property
    def final_deliverable(self):
        try: return json.loads(self.final_deliverable_json) if self.final_deliverable_json else {}
        except: return {}

    @property
    def evaluation(self):
        try: return json.loads(self.evaluation_json) if self.evaluation_json else {}
        except: return {}

    @property
    def expected_deliverables(self):
        try:
            data = json.loads(self.expected_deliverables_json) if self.expected_deliverables_json else []
            if data:
                return data
        except Exception:
            pass
        fd = self.final_deliverable
        if isinstance(fd, list):
            return fd
        if isinstance(fd, dict) and fd.get('items'):
            return fd['items']
        return []

    @property
    def prerequisites(self):
        try:
            data = json.loads(self.prerequisites_json) if self.prerequisites_json else []
            if data:
                return data
        except Exception:
            pass
        req = self.requirements
        return req if isinstance(req, list) else []

    @property
    def total_assignments_count(self):
        if hasattr(self, '_preloaded_total_assignments'):
            return self._preloaded_total_assignments
        try:
            return self.assignments.count()
        except Exception:
            return 0

    @property
    def active_assignments_count(self):
        if hasattr(self, '_preloaded_active_assignments'):
            return self._preloaded_active_assignments
        try:
            from app.models import Internship, ProjectAssignment
            return db.session.query(ProjectAssignment).join(
                Internship, ProjectAssignment.internship_id == Internship.id
            ).filter(
                ProjectAssignment.project_id == self.id,
                ProjectAssignment.status.in_(['ASSIGNED', 'IN_PROGRESS', 'SUBMITTED', 'REVISION_REQUIRED', 'UNDER_EVALUATION', 'ACTIVE']),
                db.or_(ProjectAssignment.is_active == True, ProjectAssignment.is_active.is_(None)),
                Internship.status == 'ACTIVE'
            ).count()
        except Exception:
            return 0

    @property
    def completed_assignments_count(self):
        if hasattr(self, '_preloaded_completed_assignments'):
            return self._preloaded_completed_assignments
        try:
            from app.models import ProjectAssignment
            return self.assignments.filter(
                ProjectAssignment.status.in_(['COMPLETED', 'PASSED'])
            ).count()
        except Exception:
            return 0

    @property
    def last_assigned_at(self):
        if hasattr(self, '_preloaded_last_assigned_at'):
            return self._preloaded_last_assigned_at
        try:
            from app.models import ProjectAssignment
            row = self.assignments.order_by(ProjectAssignment.assigned_at.desc()).first()
            return row.assigned_at if row else None
        except Exception:
            return None


class ProjectWeek(db.Model):
    """Reusable project template week structure."""
    __tablename__ = 'project_weeks'
    __table_args__ = (db.UniqueConstraint('project_id', 'week_number', name='uq_project_week'),)

    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(db.Integer, db.ForeignKey('projects.id', ondelete='CASCADE'), nullable=False)
    week_number = db.Column(db.Integer, nullable=False)  # 1..4 or 1..12
    title = db.Column(db.String(200), nullable=False)
    description = db.Column(db.Text, nullable=True)
    objective = db.Column(db.Text, nullable=True)
    instructions = db.Column(db.Text, nullable=True)
    deliverables_json = db.Column(db.Text, nullable=True)

    # Extended metadata from task plan JSON
    phase_number = db.Column(db.Integer, nullable=True) # 1..4 for 3-Month projects
    phase_title = db.Column(db.String(200), nullable=True)
    weeks_label = db.Column(db.String(50), nullable=True) # "1-3", "4-6", etc.
    completion_percentage = db.Column(db.String(20), nullable=True) # "25%", "50%", etc.
    goal = db.Column(db.Text, nullable=True)
    expected_features_json = db.Column(db.Text, nullable=True)
    demo_output_json = db.Column(db.Text, nullable=True)
    github_requirement = db.Column(db.Text, nullable=True)
    completion_condition = db.Column(db.Text, nullable=True)
    start_week = db.Column(db.Integer, nullable=True)
    end_week = db.Column(db.Integer, nullable=True)
    weight = db.Column(db.Integer, nullable=True)

    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    tasks = db.relationship('ProjectTask', backref='week', lazy='dynamic', cascade='all, delete-orphan', order_by='ProjectTask.order_num.asc(), ProjectTask.id.asc()')

    @property
    def deliverables(self):
        try:
            return json.loads(self.deliverables_json) if self.deliverables_json else []
        except:
            return []

    @property
    def expected_features(self):
        try:
            return json.loads(self.expected_features_json) if self.expected_features_json else []
        except:
            return []

    @property
    def demo_output(self):
        try:
            return json.loads(self.demo_output_json) if self.demo_output_json else {}
        except:
            return {}

    def __repr__(self):
        return f'<ProjectWeek Week {self.week_number}: {self.title}>'


class ProjectTask(db.Model):
    """Reusable task template belonging to a ProjectWeek."""
    __tablename__ = 'project_tasks'

    id = db.Column(db.Integer, primary_key=True)
    week_id = db.Column(db.Integer, db.ForeignKey('project_weeks.id', ondelete='CASCADE'), nullable=False)
    task_code = db.Column(db.String(60), nullable=True)
    title = db.Column(db.String(255), nullable=False)
    description = db.Column(db.Text, nullable=True)
    instructions = db.Column(db.Text, nullable=True)
    expected_output = db.Column(db.Text, nullable=True)
    deliverables_json = db.Column(db.Text, nullable=True, default='[]')
    priority = db.Column(db.String(20), default='Medium')  # High, Medium, Low
    estimated_hours = db.Column(db.Float, nullable=True)
    order_num = db.Column(db.Integer, default=1)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    @property
    def deliverables(self):
        try:
            return json.loads(self.deliverables_json) if self.deliverables_json else []
        except Exception:
            return []

    def __repr__(self):
        return f'<ProjectTask {self.title} ({self.priority})>'


class TaskImportHistory(db.Model):
    """Audit log of all uploaded JSON task plans."""
    __tablename__ = 'task_import_history'

    id = db.Column(db.Integer, primary_key=True)
    filename = db.Column(db.String(255), nullable=False)
    project_id = db.Column(db.Integer, db.ForeignKey('projects.id', ondelete='SET NULL'), nullable=True)
    project_code = db.Column(db.String(50), nullable=True) # Problem ID
    project_title = db.Column(db.String(200), nullable=False)
    domain = db.Column(db.String(100), nullable=False)
    duration_months = db.Column(db.Integer, nullable=False)
    total_weeks = db.Column(db.Integer, default=4)
    total_tasks = db.Column(db.Integer, default=0)
    imported_by = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    status = db.Column(db.String(30), default='IMPORTED') # IMPORTED, UPDATED, SKIPPED, FAILED
    schema_version = db.Column(db.String(20), nullable=True)
    action_mode = db.Column(db.String(30), nullable=True)
    import_error_ref = db.Column(db.String(40), nullable=True)
    created_count = db.Column(db.Integer, nullable=True)
    skipped_count = db.Column(db.Integer, nullable=True)
    rejected_count = db.Column(db.Integer, nullable=True)
    error_message = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    importer = db.relationship('User', foreign_keys=[imported_by])
    project = db.relationship('Project', foreign_keys=[project_id])

    @property
    def duration_display(self):
        return f"{self.duration_months} Month{'s' if self.duration_months > 1 else ''}"

    @property
    def effective_canonical_domain(self):
        from app.services.domain_service import DomainService
        if getattr(self, 'canonical_domain', None) in DomainService.CANONICAL_CODES:
            return self.canonical_domain
        return DomainService.normalize_domain(self.domain)

    @property
    def canonical_domain_display(self):
        from app.services.domain_service import DomainService
        canon = self.effective_canonical_domain
        if canon:
            return DomainService.get_display_name(canon)
        return self.domain or 'Unclassified'

    def __repr__(self):
        return f'<TaskImportHistory {self.filename} -> {self.project_code} ({self.status})>'


class ProjectAssignment(db.Model):
    __tablename__ = 'project_assignments'

    id = db.Column(db.Integer, primary_key=True)
    internship_id = db.Column(db.Integer, db.ForeignKey('internships.id'), nullable=False)
    project_id = db.Column(db.Integer, db.ForeignKey('projects.id'), nullable=False)
    assigned_by = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    assigned_at = db.Column(db.DateTime, default=datetime.utcnow)
    deadline = db.Column(db.String(20), nullable=False)
    status = db.Column(db.String(30), default='IN_PROGRESS') # ASSIGNED, IN_PROGRESS, SUBMITTED, REVISION_REQUIRED, UNDER_EVALUATION, PASSED, FAILED, COMPLETED
    repo_url = db.Column(db.String(255), nullable=True)
    live_demo_url = db.Column(db.String(255), nullable=True)
    zip_path = db.Column(db.String(255), nullable=True)
    docs_path = db.Column(db.String(255), nullable=True)
    demo_video_url = db.Column(db.String(255), nullable=True)
    description = db.Column(db.Text, nullable=True)
    tech_used = db.Column(db.String(255), nullable=True)
    challenges = db.Column(db.Text, nullable=True)
    remarks = db.Column(db.Text, nullable=True)
    submitted_at = db.Column(db.DateTime, nullable=True)
    is_active = db.Column(db.Boolean, default=True, nullable=True)
    is_primary = db.Column(db.Boolean, default=True, nullable=True)
    project_version = db.Column(db.Integer, default=1, nullable=True)
    project_snapshot_json = db.Column(db.Text, nullable=True)
    reassigned_from_id = db.Column(db.Integer, nullable=True)
    reassignment_reason = db.Column(db.Text, nullable=True)
    manual_override = db.Column(db.Boolean, default=False, nullable=True)
    override_reason = db.Column(db.Text, nullable=True)

    assigner = db.relationship('User', foreign_keys=[assigned_by])
    evaluation = db.relationship('Evaluation', backref='assignment', uselist=False)
    weekly_milestones = db.relationship('WeeklyMilestone', backref='assignment', lazy='dynamic', cascade='all, delete-orphan', order_by='WeeklyMilestone.week_number.asc()')

    @property
    def progress_percent(self):
        milestones = self.weekly_milestones.all()
        if not milestones:
            return 0
        completed = sum(1 for m in milestones if m.status in ['COMPLETED', 'APPROVED'])
        return int((completed / len(milestones)) * 100)

    @property
    def current_milestone(self):
        milestones = self.weekly_milestones.all()
        for m in milestones:
            if m.status in ['AVAILABLE', 'IN_PROGRESS', 'SUBMITTED', 'UNDER_REVIEW', 'REVISION_REQUIRED']:
                return m
        return milestones[-1] if milestones else None


class WeeklyMilestone(db.Model):
    __tablename__ = 'weekly_milestones'

    id = db.Column(db.Integer, primary_key=True)
    assignment_id = db.Column(db.Integer, db.ForeignKey('project_assignments.id', ondelete='CASCADE'), nullable=False)
    week_number = db.Column(db.Integer, nullable=False) # 1, 2, 3, 4, ...
    title = db.Column(db.String(200), nullable=False)
    objective = db.Column(db.Text, nullable=False)
    instructions = db.Column(db.Text, nullable=True)
    deliverables_json = db.Column(db.Text, nullable=True)
    start_week = db.Column(db.Integer, nullable=True)
    end_week = db.Column(db.Integer, nullable=True)
    weight = db.Column(db.Integer, nullable=True)
    status = db.Column(db.String(30), default='LOCKED') # LOCKED, AVAILABLE, IN_PROGRESS, SUBMITTED, UNDER_REVIEW, APPROVED, REDO_REQUIRED, REVISION_REQUIRED, COMPLETED
    started_at = db.Column(db.DateTime, nullable=True)
    due_at = db.Column(db.DateTime, nullable=True)
    unlocked_at = db.Column(db.DateTime, nullable=True)
    completed_at = db.Column(db.DateTime, nullable=True)
    approved_by = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    approved_at = db.Column(db.DateTime, nullable=True)
    admin_notes = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    # Relationships
    tasks = db.relationship('WeeklyTask', backref='milestone', lazy='dynamic', cascade='all, delete-orphan', order_by='WeeklyTask.order_num.asc()')
    submissions = db.relationship('WeeklySubmission', backref='milestone', lazy='dynamic', cascade='all, delete-orphan', order_by='WeeklySubmission.id.desc()')
    evaluations = db.relationship('Evaluation', backref='milestone', lazy='dynamic')
    meetings = db.relationship('Meeting', backref='milestone', lazy='dynamic')
    approver = db.relationship('User', foreign_keys=[approved_by])

    @property
    def deliverables(self):
        try:
            return json.loads(self.deliverables_json) if self.deliverables_json else []
        except:
            return []

    @property
    def latest_submission(self):
        return self.submissions.first()

    @property
    def is_locked(self):
        return self.status == 'LOCKED'

    @property
    def is_overdue(self):
        if self.due_at and self.status not in ['COMPLETED', 'APPROVED', 'SUBMITTED', 'UNDER_REVIEW']:
            return datetime.utcnow() > self.due_at
        return False

    @property
    def display_status(self):
        norm = (self.status or '').upper()
        if norm in ['COMPLETED', 'APPROVED']:
            return 'COMPLETED'
        if norm in ['SUBMITTED', 'UNDER_REVIEW']:
            return 'UNDER_REVIEW'
        if norm in ['REDO_REQUIRED', 'REVISION_REQUIRED']:
            return 'REDO_REQUIRED'
        if norm == 'LOCKED':
            return 'LOCKED'
        if norm in ['AVAILABLE', 'IN_PROGRESS']:
            if self.is_overdue:
                return 'OVERDUE'
            return norm
        return norm

    @property
    def all_tasks_completed(self):
        if hasattr(self, '_preloaded_total_tasks_count') and hasattr(self, '_preloaded_completed_tasks_count'):
            if self._preloaded_total_tasks_count == 0:
                return True
            return self._preloaded_completed_tasks_count == self._preloaded_total_tasks_count
        task_list = self.tasks.all()
        if not task_list:
            return True
        return all(t.is_completed for t in task_list)

    @property
    def completed_tasks_count(self):
        if hasattr(self, '_preloaded_completed_tasks_count'):
            return self._preloaded_completed_tasks_count
        return sum(1 for t in self.tasks.all() if t.is_completed)

    @property
    def total_tasks_count(self):
        if hasattr(self, '_preloaded_total_tasks_count'):
            return self._preloaded_total_tasks_count
        return self.tasks.count()

    @property
    def is_available(self):
        return self.status in ['AVAILABLE', 'IN_PROGRESS', 'REVISION_REQUIRED', 'REDO_REQUIRED', 'SUBMITTED', 'UNDER_REVIEW']

    @property
    def is_completed(self):
        return self.status in ['COMPLETED', 'APPROVED']

    def __repr__(self):
        return f'<WeeklyMilestone Week {self.week_number}: {self.title} ({self.status})>'


class WeeklyTask(db.Model):
    __tablename__ = 'weekly_tasks'

    id = db.Column(db.Integer, primary_key=True)
    milestone_id = db.Column(db.Integer, db.ForeignKey('weekly_milestones.id', ondelete='CASCADE'), nullable=False)
    task_code = db.Column(db.String(60), nullable=True)
    task_text = db.Column(db.String(255), nullable=False)
    deliverables_json = db.Column(db.Text, nullable=True)
    is_completed = db.Column(db.Boolean, default=False)
    order_num = db.Column(db.Integer, default=1)

    def __repr__(self):
        return f'<WeeklyTask {self.task_text}>'


class WeeklySubmission(db.Model):
    __tablename__ = 'weekly_submissions'

    id = db.Column(db.Integer, primary_key=True)
    milestone_id = db.Column(db.Integer, db.ForeignKey('weekly_milestones.id', ondelete='CASCADE'), nullable=False)
    student_id = db.Column(db.Integer, db.ForeignKey('students.id', ondelete='CASCADE'), nullable=False)
    repo_url = db.Column(db.String(255), nullable=True)
    github_url = db.Column(db.String(255), nullable=True)
    live_demo_url = db.Column(db.String(255), nullable=True)
    demo_video_url = db.Column(db.String(255), nullable=True)
    demo_video_path = db.Column(db.String(255), nullable=True)
    file_path = db.Column(db.String(255), nullable=True)
    submission_notes = db.Column(db.Text, nullable=True)
    submitted_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    status = db.Column(db.String(30), default='SUBMITTED') # SUBMITTED, UNDER_REVIEW, APPROVED, REDO_REQUIRED, REVISION_REQUIRED, COMPLETED
    review_feedback = db.Column(db.Text, nullable=True)
    reviewed_by = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    reviewed_at = db.Column(db.DateTime, nullable=True)

    student = db.relationship('Student', foreign_keys=[student_id], back_populates='submissions')
    reviewer = db.relationship('User', foreign_keys=[reviewed_by])
    evaluations = db.relationship('Evaluation', backref='submission', lazy='dynamic', cascade='all, delete-orphan', order_by='Evaluation.id.desc()')

    @property
    def effective_repo_url(self):
        return self.github_url or self.repo_url or ''

    @property
    def effective_video_path(self):
        return self.demo_video_path or self.file_path or self.demo_video_url or ''

    @property
    def admin_remarks(self):
        return self.review_feedback or (self.milestone.admin_notes if self.milestone else '')

    def __repr__(self):
        return f'<WeeklySubmission Milestone={self.milestone_id} Status={self.status}>'


class Meeting(db.Model):
    __tablename__ = 'meetings'

    id = db.Column(db.Integer, primary_key=True)
    milestone_id = db.Column(db.Integer, db.ForeignKey('weekly_milestones.id'), nullable=True)
    internship_id = db.Column(db.Integer, db.ForeignKey('internships.id'), nullable=False)
    student_id = db.Column(db.Integer, db.ForeignKey('students.id'), nullable=False)
    host_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    title = db.Column(db.String(200), nullable=False)
    meeting_date = db.Column(db.String(30), nullable=False)
    meeting_time = db.Column(db.String(30), nullable=False)
    meeting_link = db.Column(db.String(255), nullable=True)
    status = db.Column(db.String(30), default='SCHEDULED') # SCHEDULED, COMPLETED, RESCHEDULED, CANCELLED
    meeting_notes = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    student = db.relationship('Student', foreign_keys=[student_id], back_populates='meetings')
    internship = db.relationship('Internship', foreign_keys=[internship_id], back_populates='meetings')
    host = db.relationship('User', foreign_keys=[host_id])

    def __repr__(self):
        return f'<Meeting {self.title} ({self.status})>'


class Evaluation(db.Model):
    __tablename__ = 'evaluations'

    id = db.Column(db.Integer, primary_key=True)
    assignment_id = db.Column(db.Integer, db.ForeignKey('project_assignments.id', ondelete='CASCADE'), nullable=True)
    submission_id = db.Column(db.Integer, db.ForeignKey('weekly_submissions.id', ondelete='CASCADE'), nullable=True)
    milestone_id = db.Column(db.Integer, db.ForeignKey('weekly_milestones.id', ondelete='CASCADE'), nullable=True)
    employee_id = db.Column(db.Integer, db.ForeignKey('students.id', ondelete='CASCADE'), nullable=True)
    admin_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    evaluator_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    action = db.Column(db.String(50), nullable=True) # REDO, VERIFY, PROCEED_TO_NEXT
    remarks = db.Column(db.Text, nullable=True)
    technical_score = db.Column(db.Integer, default=0) # max 20
    functionality_score = db.Column(db.Integer, default=0) # max 20
    ui_ux_score = db.Column(db.Integer, default=0) # max 15
    documentation_score = db.Column(db.Integer, default=0) # max 15
    demo_score = db.Column(db.Integer, default=0) # max 15
    originality_score = db.Column(db.Integer, default=0) # max 10
    presentation_score = db.Column(db.Integer, default=0) # max 5
    total_score = db.Column(db.Integer, default=0) # max 100
    result = db.Column(db.String(30), nullable=True) # PASSED, NEEDS_IMPROVEMENT, FAILED
    feedback = db.Column(db.Text, nullable=True)
    revision_notes = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    evaluated_at = db.Column(db.DateTime, default=datetime.utcnow)

    admin = db.relationship('User', foreign_keys=[admin_id])
    evaluator = db.relationship('User', foreign_keys=[evaluator_id])
    employee = db.relationship('Student', foreign_keys=[employee_id])


class IssuedDocument(db.Model):
    __tablename__ = 'issued_documents'

    id = db.Column(db.Integer, primary_key=True)
    document_no = db.Column(db.String(50), unique=True, nullable=False, index=True) # AM-OFFER-..., AM-CERT-...
    internship_id = db.Column(db.Integer, db.ForeignKey('internships.id'), nullable=False)
    student_id = db.Column(db.Integer, db.ForeignKey('students.id'), nullable=False)
    doc_type = db.Column(db.String(30), nullable=False) # OFFER_LETTER, JOINING_LETTER, CERTIFICATE, EXPERIENCE_LETTER
    template_version = db.Column(db.String(20), default='v1.0')
    file_path = db.Column(db.String(255), nullable=False)
    status = db.Column(db.String(20), default='DRAFT') # DRAFT, GENERATED, ISSUED, REVOKED
    issued_by = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    issued_at = db.Column(db.DateTime, default=datetime.utcnow)
    revocation_reason = db.Column(db.Text, nullable=True)

    issuer = db.relationship('User', foreign_keys=[issued_by])
    student = db.relationship('Student', foreign_keys=[student_id])


class CertificateVerification(db.Model):
    __tablename__ = 'certificate_verifications'

    id = db.Column(db.Integer, primary_key=True)
    certificate_no = db.Column(db.String(50), unique=True, nullable=False, index=True)
    internship_id = db.Column(db.Integer, db.ForeignKey('internships.id'), nullable=False)
    student_name = db.Column(db.String(100), nullable=False)
    program_title = db.Column(db.String(150), nullable=False)
    duration = db.Column(db.String(50), nullable=False)
    start_date = db.Column(db.String(20), nullable=False)
    end_date = db.Column(db.String(20), nullable=False)
    issue_date = db.Column(db.String(20), nullable=False)
    status = db.Column(db.String(50), default='Successfully Completed') # Successfully Completed, Revoked
    qr_code_data = db.Column(db.String(255), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


class Notification(db.Model):
    __tablename__ = 'notifications'

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), nullable=False)
    title = db.Column(db.String(150), nullable=False)
    message = db.Column(db.Text, nullable=False)
    type = db.Column(db.String(30), default='INFO') # INFO, SUCCESS, WARNING, ACTION_REQUIRED
    link = db.Column(db.String(255), nullable=True)
    is_read = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


class AuditLog(db.Model):
    __tablename__ = 'audit_logs'

    id = db.Column(db.Integer, primary_key=True)
    actor_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    actor_role = db.Column(db.String(30), default='SYSTEM')
    action = db.Column(db.String(100), nullable=False)
    target_entity = db.Column(db.String(50), nullable=False)
    target_id = db.Column(db.Text, nullable=True)
    details_json = db.Column(db.Text, nullable=True)
    ip_address = db.Column(db.String(50), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


class JobApplication(db.Model):
    """
    Anti-Matrix Corporate Job Application model (shared PostgreSQL database).
    Read-only mapping used by Internship Portal to resolve employee details and duration.
    """
    __tablename__ = 'job_applications'

    id = db.Column(db.Integer, primary_key=True)
    job_id = db.Column(db.Integer, nullable=True)
    user_id = db.Column(db.Integer, nullable=True)
    application_code = db.Column(db.String(50), nullable=True)
    first_name = db.Column(db.String(100), nullable=True)
    last_name = db.Column(db.String(100), nullable=True)
    full_name = db.Column(db.String(150), nullable=True)
    email = db.Column(db.String(150), nullable=True)
    phone = db.Column(db.String(30), nullable=True)
    duration = db.Column(db.String(50), nullable=True)  # '1_month', '3_months'
    college = db.Column(db.String(200), nullable=True)
    department = db.Column(db.String(150), nullable=True)
    degree = db.Column(db.String(150), nullable=True)
    graduation_year = db.Column(db.String(10), nullable=True)
    payment_status = db.Column(db.String(50), nullable=True)
    status = db.Column(db.String(50), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    def __repr__(self):
        return f"<JobApplication id={self.id} code='{self.application_code}' email='{self.email}'>"


class Employee(db.Model):
    """
    Anti-Matrix Corporate Employee model (shared PostgreSQL database).
    Authoritative source for Employee ID login credentials and temporary password lifecycle.
    """
    __tablename__ = 'employees'

    id = db.Column(db.Integer, primary_key=True)
    employee_id = db.Column(db.String(20), unique=True, nullable=False, index=True)
    application_id = db.Column(db.Integer, nullable=True, index=True)
    password_hash = db.Column(db.String(256), nullable=False)
    temp_password_encrypted = db.Column(db.String(500), nullable=True)
    temporary_password_active = db.Column(db.Boolean, default=True, nullable=False)
    account_status = db.Column(db.String(30), default='active', nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)

    # Relationships
    application = db.relationship(
        'JobApplication',
        primaryjoin="foreign(Employee.application_id) == JobApplication.id",
        uselist=False
    )

    def check_password(self, password: str) -> bool:
        """Verifies candidate password against stored secure Werkzeug hash."""
        if not self.password_hash or not password:
            return False
        try:
            return check_password_hash(self.password_hash, password)
        except Exception:
            return False

    def set_password(self, password: str):
        """Hashes plaintext password using Werkzeug secure password hashing."""
        self.password_hash = generate_password_hash(password)

    def reset_password(self, new_password: str):
        """
        Updates password hash upon password change/reset.
        Marks temporary_password_active = False and purges temp_password_encrypted.
        Also marks onboarding_credential as RESET if present.
        """
        self.set_password(new_password)
        self.temporary_password_active = False
        self.temp_password_encrypted = None
        self.updated_at = datetime.utcnow()
        if hasattr(self, 'onboarding_credential') and self.onboarding_credential:
            self.onboarding_credential.mark_reset()

    def __repr__(self):
        return f"<Employee id={self.id} employee_id='{self.employee_id}' status='{self.account_status}'>"


class EmployeeOnboardingCredential(db.Model):
    """
    Dedicated table for the temporary employee onboarding credential lifecycle.
    Stores temporary password encrypted at rest and one-way password hash for verification.
    Shared with the Anti-Matrix platform via Supabase.
    """
    __tablename__ = 'employee_onboarding_credentials'

    id = db.Column(db.Integer, primary_key=True)
    employee_id = db.Column(
        db.String(20),
        db.ForeignKey('employees.employee_id', ondelete='CASCADE'),
        unique=True,
        nullable=False,
        index=True
    )
    temporary_password_encrypted = db.Column(db.Text, nullable=True)
    temporary_password_hash = db.Column(db.String(256), nullable=False)
    status = db.Column(db.String(20), default='ACTIVE', nullable=False, index=True)  # 'ACTIVE', 'RESET', 'EXPIRED'
    password_reset_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    updated_at = db.Column(
        db.DateTime,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        nullable=False
    )

    # Relationships
    employee = db.relationship('Employee', backref=db.backref('onboarding_credential', uselist=False, cascade='all, delete-orphan'))

    @property
    def is_active(self) -> bool:
        """Returns True if the temporary credential is still active."""
        return self.status == 'ACTIVE'

    def verify_password(self, candidate_password: str) -> bool:
        """
        Verifies candidate password against temporary_password_hash for initial portal activation.
        Strictly returns False if credential status is not ACTIVE.
        """
        if self.status != 'ACTIVE' or not self.temporary_password_hash or not candidate_password:
            return False
        try:
            return check_password_hash(self.temporary_password_hash, candidate_password)
        except Exception:
            return False

    def mark_reset(self):
        """
        Transitions temporary credential status to RESET upon successful password change.
        Permanently invalidates and purges the encrypted temporary password.
        """
        self.status = 'RESET'
        self.password_reset_at = datetime.now(timezone.utc)
        self.temporary_password_encrypted = None
        self.updated_at = datetime.now(timezone.utc)

    def to_dict(self):
        return {
            'id': self.id,
            'employee_id': self.employee_id,
            'status': self.status,
            'password_reset_at': self.password_reset_at.isoformat() if self.password_reset_at else None,
            'created_at': self.created_at.isoformat() if self.created_at else None,
            'updated_at': self.updated_at.isoformat() if self.updated_at else None,
        }

    def __repr__(self):
        return f"<EmployeeOnboardingCredential id={self.id} employee_id='{self.employee_id}' status='{self.status}'>"


class CandidateAccountIssuance(db.Model):
    """
    Tracks Assessment Site offer-verified candidates and their Internship Portal
    account creation, onboarding email dispatch, retry history, and duplicate guard.
    Enforces 1-to-1 mapping between Assessment Site candidate_id and Internship Portal User.
    """
    __tablename__ = 'candidate_account_issuances'

    STATUS_LABELS = {
        'OFFER_ISSUED_PENDING': 'Offer Issued — Credentials Pending',
        'ACCOUNT_CREATED_EMAIL_PENDING': 'Account Created — Email Pending',
        'CREDENTIALS_SENT': 'Credentials Sent',
        'EMAIL_FAILED': 'Email Failed',
        'ALREADY_REGISTERED': 'Already Registered',
    }

    id = db.Column(db.Integer, primary_key=True)
    candidate_id = db.Column(db.String(64), unique=True, nullable=False, index=True)
    application_id = db.Column(db.String(64), nullable=True, index=True)
    offer_letter_number = db.Column(db.String(60), nullable=True)
    candidate_name = db.Column(db.String(160), nullable=False)
    candidate_email = db.Column(db.String(150), nullable=False, index=True)
    candidate_phone = db.Column(db.String(30), nullable=True)
    department = db.Column(db.String(120), nullable=True)
    offered_role = db.Column(db.String(150), nullable=True)
    canonical_domain = db.Column(db.String(32), nullable=True)
    domain_review_required = db.Column(db.Boolean, default=False, nullable=False)
    internship_duration = db.Column(db.String(50), nullable=True)
    offer_status = db.Column(db.String(40), nullable=False, default='ISSUED')
    offer_verified_at = db.Column(db.DateTime, nullable=True)

    user_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='SET NULL'), unique=True, nullable=True, index=True)
    student_id = db.Column(db.Integer, db.ForeignKey('students.id', ondelete='SET NULL'), nullable=True, index=True)
    internship_id = db.Column(db.Integer, db.ForeignKey('internships.id', ondelete='SET NULL'), nullable=True, index=True)
    employee_id = db.Column(db.String(50), nullable=True, index=True)
    login_user_id = db.Column(db.String(50), unique=True, nullable=True, index=True)

    account_creation_status = db.Column(db.String(40), nullable=False, default='PENDING')  # PENDING, CREATED, ALREADY_REGISTERED
    email_delivery_status = db.Column(db.String(40), nullable=False, default='PENDING')    # PENDING, SENT, FAILED
    issuance_status = db.Column(db.String(50), nullable=False, default='OFFER_ISSUED_PENDING', index=True)
    email_provider_id = db.Column(db.String(255), nullable=True)
    email_retry_count = db.Column(db.Integer, default=0, nullable=False)
    retry_history_json = db.Column(db.Text, nullable=True)

    credentials_issued_at = db.Column(db.DateTime, nullable=True)
    last_email_retry_at = db.Column(db.DateTime, nullable=True)
    error_details = db.Column(db.Text, nullable=True)
    issued_by_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='SET NULL'), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)

    # Relationships
    user = db.relationship('User', foreign_keys=[user_id], backref=db.backref('candidate_issuance', uselist=False))
    student = db.relationship('Student', foreign_keys=[student_id])
    internship = db.relationship('Internship', foreign_keys=[internship_id])
    issuer = db.relationship('User', foreign_keys=[issued_by_id])
    activation_tokens = db.relationship('AccountActivationToken', backref='issuance', lazy='dynamic', cascade='all, delete-orphan')

    @property
    def status_label(self):
        return self.STATUS_LABELS.get(self.issuance_status, self.issuance_status)

    @property
    def retry_history(self):
        if not self.retry_history_json:
            return []
        try:
            parsed = json.loads(self.retry_history_json)
            return parsed if isinstance(parsed, list) else []
        except Exception:
            return []

    def record_email_attempt(self, outcome, admin_user=None, provider_id=None, error=None, is_retry=False):
        """Append an auditable email delivery / retry entry without storing secrets or tokens."""
        history = self.retry_history
        entry = {
            'timestamp': datetime.utcnow().isoformat() + 'Z',
            'attempt': len(history) + 1,
            'is_retry': bool(is_retry),
            'status': str(outcome or 'UNKNOWN').upper(),
            'triggered_by_id': admin_user.id if admin_user else None,
            'triggered_by_name': (admin_user.full_name or admin_user.email) if admin_user else 'System',
            'provider_id': provider_id,
            'error': str(error)[:300] if error else None,
        }
        history.append(entry)
        self.retry_history_json = json.dumps(history)
        if is_retry:
            self.email_retry_count = int(self.email_retry_count or 0) + 1

    def to_dict(self):
        return {
            'id': self.id,
            'candidate_id': self.candidate_id,
            'application_id': self.application_id,
            'offer_letter_number': self.offer_letter_number,
            'candidate_name': self.candidate_name,
            'candidate_email': self.candidate_email,
            'candidate_phone': self.candidate_phone,
            'department': self.department,
            'offered_role': self.offered_role,
            'internship_duration': self.internship_duration,
            'offer_status': self.offer_status,
            'offer_verified_at': self.offer_verified_at.isoformat() if self.offer_verified_at else None,
            'user_id': self.user_id,
            'student_id': self.student_id,
            'internship_id': self.internship_id,
            'employee_id': self.employee_id,
            'login_user_id': self.login_user_id,
            'account_creation_status': self.account_creation_status,
            'email_delivery_status': self.email_delivery_status,
            'issuance_status': self.issuance_status,
            'status_label': self.status_label,
            'email_retry_count': int(self.email_retry_count or 0),
            'retry_history': self.retry_history,
            'issued_by_id': self.issued_by_id,
            'issued_by_name': (self.issuer.full_name or self.issuer.email) if self.issuer else None,
            'credentials_issued_at': self.credentials_issued_at.isoformat() if self.credentials_issued_at else None,
            'last_email_retry_at': self.last_email_retry_at.isoformat() if self.last_email_retry_at else None,
            'error_details': self.error_details,
            'created_at': self.created_at.isoformat() if self.created_at else None,
            'updated_at': self.updated_at.isoformat() if self.updated_at else None,
        }

    def __repr__(self):
        return f"<CandidateAccountIssuance candidate_id='{self.candidate_id}' status='{self.issuance_status}'>"


class AccountActivationToken(db.Model):
    """
    Stores single-use, time-limited activation tokens as SHA-256 hashes.
    Plaintext tokens are never persisted to the database or logs.
    """
    __tablename__ = 'account_activation_tokens'

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), nullable=False, index=True)
    issuance_id = db.Column(db.Integer, db.ForeignKey('candidate_account_issuances.id', ondelete='CASCADE'), nullable=True, index=True)
    token_hash = db.Column(db.String(128), unique=True, nullable=False, index=True)
    expires_at = db.Column(db.DateTime, nullable=False, index=True)
    is_used = db.Column(db.Boolean, default=False, nullable=False)
    used_at = db.Column(db.DateTime, nullable=True)
    is_revoked = db.Column(db.Boolean, default=False, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)

    user = db.relationship('User', foreign_keys=[user_id], backref=db.backref('activation_tokens', lazy='dynamic', cascade='all, delete-orphan'))

    @staticmethod
    def hash_token(raw_token: str) -> str:
        import hashlib
        return hashlib.sha256(str(raw_token).encode('utf-8')).hexdigest()

    @property
    def is_expired(self) -> bool:
        return datetime.utcnow() > self.expires_at

    @property
    def is_valid(self) -> bool:
        return (not self.is_used) and (not self.is_revoked) and (not self.is_expired)

    def __repr__(self):
        return f"<AccountActivationToken id={self.id} user_id={self.user_id} used={self.is_used}>"


class OnboardingEmailTemplate(db.Model):
    """
    Admin-editable onboarding email template for newly onboarded employees.
    Stores subject and safe plain-text body with validated {{placeholder}} tokens.
    """
    __tablename__ = 'onboarding_email_templates'

    id = db.Column(db.Integer, primary_key=True)
    template_key = db.Column(db.String(64), unique=True, nullable=False, index=True, default='employee_onboarding')
    name = db.Column(db.String(120), nullable=False, default='Employee Onboarding Email Template')
    subject = db.Column(db.String(255), nullable=False)
    body_template = db.Column(db.Text, nullable=False)
    is_active = db.Column(db.Boolean, default=True, nullable=False)
    updated_by_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='SET NULL'), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)

    updated_by = db.relationship('User', foreign_keys=[updated_by_id])

    def to_dict(self):
        return {
            'id': self.id,
            'template_key': self.template_key,
            'name': self.name,
            'subject': self.subject,
            'body_template': self.body_template,
            'is_active': self.is_active,
            'updated_by_id': self.updated_by_id,
            'updated_by_name': (self.updated_by.full_name or self.updated_by.email) if self.updated_by else None,
            'created_at': self.created_at.isoformat() if self.created_at else None,
            'updated_at': self.updated_at.isoformat() if self.updated_at else None,
        }

    def __repr__(self):
        return f"<OnboardingEmailTemplate key='{self.template_key}' updated_at={self.updated_at}>"



