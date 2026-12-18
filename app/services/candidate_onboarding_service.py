"""Candidate Onboarding & Credential Issuance Service (Assessment Site Integration).

Coordinates:
- Enriching Assessment Site offer-issued candidates with live Internship Portal account & email state
- Idempotent, race-safe employee creation reusing existing Internship Portal logic
- Secure single-use activation token generation (SHA-256 hashed at rest)
- Email dispatch & safe email retry when delivery fails (preserving the account)
- Account activation (password setup) without ever exposing plaintext permanent passwords
"""

import json
import logging
import secrets
import threading
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple
from dateutil.relativedelta import relativedelta
from flask import current_app
from sqlalchemy.exc import IntegrityError

from app.extensions import db
from app.models import (
    AccountActivationToken,
    Application,
    AuditLog,
    CandidateAccountIssuance,
    College,
    Department,
    Employee,
    EmployeeOnboardingCredential,
    Internship,
    InternshipPlan,
    Student,
    User,
)
from app.services.assessment_client import AssessmentSiteClient
from app.services.mentor_service import get_approved_mentors
from app.services.onboarding_email_service import OnboardingEmailService
from app.services.problem_allocation_service import ProblemAllocationService

logger = logging.getLogger(__name__)
_issuance_lock = threading.Lock()


class CandidateOnboardingService:
    """Orchestrates account issuance and activation lifecycle for Assessment Site candidates."""

    @staticmethod
    def generate_next_login_user_id(year: Optional[int] = None, offset: int = 0) -> str:
        """
        Generate the next sequential login User ID in format AIM{YYYY}{SEQ:04d}
        (e.g. AIM20260001), checking both users.login_user_id and
        candidate_account_issuances.login_user_id to avoid collisions.
        """
        yr = int(year or datetime.utcnow().year)
        prefix = f"AIM{yr}"
        max_num = 0

        existing_ids = []
        existing_ids.extend(
            u[0] for u in db.session.query(User.login_user_id)
            .filter(User.login_user_id.like(f"{prefix}%")).all()
            if u[0]
        )
        existing_ids.extend(
            r[0] for r in db.session.query(CandidateAccountIssuance.login_user_id)
            .filter(CandidateAccountIssuance.login_user_id.like(f"{prefix}%")).all()
            if r[0]
        )

        for val in existing_ids:
            val_clean = str(val).strip().upper()
            if val_clean.startswith(prefix):
                suffix = val_clean[len(prefix):]
                if suffix.isdigit():
                    num = int(suffix)
                    if num > max_num:
                        max_num = num

        next_num = max_num + 1 + max(0, int(offset))
        return f"{prefix}{next_num:04d}"

    @staticmethod
    def _parse_duration_months(raw_duration: Any) -> int:
        return AssessmentSiteClient.parse_duration_months(raw_duration)

    @staticmethod
    def _build_activation_url(raw_token: str) -> str:
        portal_url = str(
            (current_app.config.get('INTERNSHIP_PORTAL_URL') if current_app else None)
            or 'https://intern.antimatrix.co.in'
        ).rstrip('/')
        return f"{portal_url}/activate/{raw_token}"

    @staticmethod
    def _create_activation_token_for_user(
        user_id: int,
        issuance_id: Optional[int] = None,
    ) -> str:
        """
        Invalidate prior unused activation tokens for user and create a new single-use token.
        Stores only the SHA-256 hash in the database; returns the raw token for email link construction.
        """
        AccountActivationToken.query.filter_by(user_id=user_id, is_used=False, is_revoked=False).update(
            {'is_revoked': True}
        )

        expiry_hours = int(
            (current_app.config.get('ACTIVATION_TOKEN_EXPIRY_HOURS') if current_app else None) or 48
        )
        raw_token = secrets.token_urlsafe(32)
        token_hash = AccountActivationToken.hash_token(raw_token)
        now = datetime.utcnow()

        token_rec = AccountActivationToken(
            user_id=user_id,
            issuance_id=issuance_id,
            token_hash=token_hash,
            expires_at=now + timedelta(hours=expiry_hours),
            is_used=False,
            is_revoked=False,
            created_at=now,
        )
        db.session.add(token_rec)
        return raw_token

    @classmethod
    def enrich_candidates_with_portal_status(
        cls,
        candidates: List[Dict[str, Any]],
        account_filter: str = '',
        offer_filter: str = '',
        domain_filter: str = '',
        duration_filter: str = '',
    ) -> List[Dict[str, Any]]:
        """Attach Internship Portal account creation & email delivery tracking to fetched candidates."""
        if not candidates:
            return []

        from app.services.domain_service import DomainService

        cand_ids = [c['candidate_id'] for c in candidates if c.get('candidate_id')]
        emails = [c['email'].lower() for c in candidates if c.get('email')]

        issuance_by_cid: Dict[str, CandidateAccountIssuance] = {}
        issuance_by_email: Dict[str, CandidateAccountIssuance] = {}
        if cand_ids or emails:
            clauses = []
            if cand_ids:
                clauses.append(db.func.upper(CandidateAccountIssuance.candidate_id).in_(cand_ids))
            if emails:
                clauses.append(db.func.lower(CandidateAccountIssuance.candidate_email).in_(emails))
            for rec in CandidateAccountIssuance.query.filter(db.or_(*clauses)).all():
                issuance_by_cid[rec.candidate_id.upper()] = rec
                if rec.candidate_email:
                    issuance_by_email[rec.candidate_email.lower()] = rec

        existing_user_by_email: Dict[str, User] = {}
        if emails:
            for u in User.query.filter(db.func.lower(User.email).in_(emails)).all():
                existing_user_by_email[u.email.lower()] = u

        existing_app_by_no: Dict[str, Application] = {}
        if cand_ids:
            for a in Application.query.filter(db.func.upper(Application.application_no).in_(cand_ids)).all():
                if a.application_no:
                    existing_app_by_no[a.application_no.upper()] = a

        enriched: List[Dict[str, Any]] = []
        acc_filter_clean = (account_filter or '').strip().lower()
        offer_filter_clean = (offer_filter or '').strip().lower()
        domain_filter_clean = (domain_filter or '').strip().upper()
        duration_filter_clean = (duration_filter or '').strip().lower()

        for cand in candidates:
            cid = cand.get('candidate_id', '').upper()
            email = cand.get('email', '').lower()
            issuance = issuance_by_cid.get(cid) or (issuance_by_email.get(email) if email else None)
            existing_user = existing_user_by_email.get(email) if email else None
            existing_app = existing_app_by_no.get(cid)

            item = dict(cand)
            offer_issued = bool(item['offer_issued']) if 'offer_issued' in item else AssessmentSiteClient.is_offer_issued(item)
            item['offer_issued'] = offer_issued
            if not item.get('offer_status_display'):
                item['offer_status_display'] = AssessmentSiteClient._format_offer_status_display(item, offer_issued)

            if issuance and issuance.user_id:
                item['account_created'] = True
                item['account_status'] = 'Created'
                item['issuance_status'] = issuance.issuance_status
                item['issuance_status_label'] = issuance.status_label
                item['email_delivery_status'] = issuance.email_delivery_status
                email_status_upper = (issuance.email_delivery_status or '').strip().upper()
                if email_status_upper == 'DELIVERED':
                    item['email_status_display'] = 'Delivered'
                elif email_status_upper == 'ACCEPTED':
                    item['email_status_display'] = 'Accepted by Provider'
                elif email_status_upper == 'SENT':
                    item['email_status_display'] = 'Sent'
                elif email_status_upper == 'FAILED':
                    item['email_status_display'] = 'Failed'
                else:
                    item['email_status_display'] = 'Pending'
                item['employee_id'] = issuance.employee_id
                item['login_user_id'] = issuance.login_user_id or (issuance.user.login_user_id if issuance.user else None)
                item['department'] = item.get('department') or item.get('internship_domain') or issuance.department or ''
                item['student_id'] = issuance.student_id
                item['internship_id'] = issuance.internship_id
                item['credentials_issued_at'] = issuance.credentials_issued_at.isoformat() if issuance.credentials_issued_at else None
                item['last_email_retry_at'] = issuance.last_email_retry_at.isoformat() if issuance.last_email_retry_at else None
                item['email_retry_count'] = int(issuance.email_retry_count or 0)
                item['retry_history'] = issuance.retry_history
                item['issued_by_name'] = (issuance.issuer.full_name or issuance.issuer.email) if issuance.issuer else None
                item['error_details'] = issuance.error_details
                item['can_issue'] = False
                item['offer_pending_lock'] = False
                item['can_retry_email'] = issuance.issuance_status in ('EMAIL_FAILED', 'ACCOUNT_CREATED_EMAIL_PENDING')
            elif existing_user or (existing_app and existing_app.is_converted_to_employee):
                emp_id = existing_user.employee_id if existing_user else (existing_app.converted_employee_id if existing_app else None)
                login_uid = getattr(existing_user, 'login_user_id', None) if existing_user else None
                stu_id = existing_user.student_profile.id if (existing_user and existing_user.student_profile) else (existing_app.student_id if existing_app else None)
                intern_id = existing_user.student_profile.active_internship.id if (existing_user and existing_user.student_profile and existing_user.student_profile.active_internship) else None
                item['account_created'] = True
                item['account_status'] = 'Created'
                item['issuance_status'] = 'ALREADY_REGISTERED'
                item['issuance_status_label'] = CandidateAccountIssuance.STATUS_LABELS['ALREADY_REGISTERED']
                item['email_delivery_status'] = 'SENT'
                item['email_status_display'] = 'Sent'
                item['employee_id'] = emp_id
                item['login_user_id'] = login_uid
                item['student_id'] = stu_id
                item['internship_id'] = intern_id
                item['credentials_issued_at'] = None
                item['last_email_retry_at'] = None
                item['email_retry_count'] = 0
                item['retry_history'] = []
                item['issued_by_name'] = None
                item['error_details'] = None
                item['can_issue'] = False
                item['offer_pending_lock'] = False
                item['can_retry_email'] = False
            else:
                item['account_created'] = False
                item['account_status'] = 'Pending'
                item['issuance_status'] = 'OFFER_ISSUED_PENDING' if offer_issued else 'OFFER_PENDING'
                item['issuance_status_label'] = (
                    CandidateAccountIssuance.STATUS_LABELS['OFFER_ISSUED_PENDING']
                    if offer_issued else 'Passed Assessment — Offer Pending'
                )
                item['email_delivery_status'] = 'PENDING'
                item['email_status_display'] = 'Pending'
                item['employee_id'] = None
                item['login_user_id'] = None
                item['student_id'] = None
                item['internship_id'] = None
                item['credentials_issued_at'] = None
                item['last_email_retry_at'] = None
                item['email_retry_count'] = 0
                item['retry_history'] = []
                item['issued_by_name'] = None
                item['error_details'] = None
                item['can_issue'] = offer_issued
                item['offer_pending_lock'] = not offer_issued
                item['can_retry_email'] = False

            canon_dom, dom_rev_req, dom_rev_reason, _ = DomainService.resolve_candidate_domain(
                item.get('department') or item.get('internship_domain'),
                item.get('offered_role') or item.get('internship_role'),
            )
            item['canonical_domain'] = canon_dom
            item['canonical_domain_display'] = DomainService.get_display_name(canon_dom) if canon_dom else 'Review Required'
            item['domain_review_required'] = dom_rev_req
            item['domain_review_reason'] = dom_rev_reason

            enriched.append(item)

        return cls.filter_enriched_candidates(
            enriched,
            account_filter=account_filter,
            offer_filter=offer_filter,
            domain_filter=domain_filter,
            duration_filter=duration_filter,
        )

    @staticmethod
    def filter_enriched_candidates(
        candidates: List[Dict[str, Any]],
        account_filter: str = '',
        offer_filter: str = '',
        domain_filter: str = '',
        duration_filter: str = '',
    ) -> List[Dict[str, Any]]:
        """Filter already-enriched candidate records without triggering additional database queries."""
        acc_filter_clean = (account_filter or '').strip().lower()
        offer_filter_clean = (offer_filter or '').strip().lower()
        domain_filter_clean = (domain_filter or '').strip().upper()
        duration_filter_clean = (duration_filter or '').strip().lower()

        if not any((acc_filter_clean, offer_filter_clean, domain_filter_clean, duration_filter_clean)):
            return list(candidates)

        filtered: List[Dict[str, Any]] = []
        for item in candidates:
            offer_issued = bool(item.get('offer_issued'))
            canon_dom = item.get('canonical_domain')
            dom_rev_req = bool(item.get('domain_review_required'))

            if offer_filter_clean == 'issued' and not offer_issued:
                continue
            if offer_filter_clean in ('pending', 'not_issued') and offer_issued:
                continue

            if acc_filter_clean == 'created' and not item.get('account_created'):
                continue
            if acc_filter_clean in ('pending', 'not_created') and item.get('account_created'):
                continue
            if acc_filter_clean == 'email_failed' and (item.get('email_delivery_status') or '').upper() != 'FAILED':
                continue

            if domain_filter_clean and domain_filter_clean != 'ALL':
                if domain_filter_clean == 'REVIEW_REQUIRED':
                    if not dom_rev_req:
                        continue
                elif canon_dom != domain_filter_clean:
                    continue

            if duration_filter_clean and duration_filter_clean != 'all':
                dmonths = int(item.get('duration_months') or 1)
                if duration_filter_clean in ('1', '1m', '1_month') and dmonths != 1:
                    continue
                if duration_filter_clean in ('3', '3m', '3_month', '3_months') and dmonths != 3:
                    continue

            filtered.append(item)
        return filtered

    @classmethod
    def _create_portal_account_records(
        cls,
        candidate: Dict[str, Any],
        admin_user: Optional[User] = None,
        id_offset: int = 0,
    ) -> Tuple[User, Student, Application, Internship, Optional[Any]]:
        """
        Create Internship Portal User, Student, Application, Internship, and ProjectAssignment
        reusing existing Employee ID rules, 1M/3M plans, mentor assignments, and problem pool,
        plus generating a separate concurrency-safe AIM login User ID.
        """
        from app.admin.routes import generate_next_employee_id

        cid = candidate['candidate_id'].upper()
        duration_months = cls._parse_duration_months(candidate.get('duration'))
        plan_code = '3_MONTH_PROFESSIONAL' if duration_months == 3 else '1_MONTH_PROJECT'
        plan = InternshipPlan.query.filter_by(plan_code=plan_code).first()
        if not plan:
            plan = InternshipPlan.query.filter_by(duration_months=duration_months).first() or InternshipPlan.query.first()

        college = College.query.filter_by(code='OTHER-COLLEGE').first() or College.query.first()
        department = Department.query.filter_by(college_id=college.id).first() if college else Department.query.first()

        base_emp_id = generate_next_employee_id()
        if id_offset > 0 and base_emp_id.startswith('AM-INT-'):
            try:
                num = int(base_emp_id.split('-')[-1]) + id_offset
                assigned_emp_id = f"AM-INT-{num:04d}"
            except (ValueError, IndexError):
                assigned_emp_id = base_emp_id
        else:
            assigned_emp_id = base_emp_id

        assigned_login_user_id = cls.generate_next_login_user_id(offset=id_offset)
        email_clean = candidate['email'].strip().lower()
        name_clean = candidate.get('candidate_name') or 'Anti-Matrix Intern'
        phone_clean = candidate.get('mobile') or None
        role_clean = candidate.get('offered_role') or 'Intern'

        # Set an unguessable random initial hash; actual password is set by the user via single-use activation link
        user = User(
            email=email_clean,
            employee_id=assigned_emp_id,
            login_user_id=assigned_login_user_id,
            role='student',
            full_name=name_clean,
            phone=phone_clean,
            is_active=True,
            must_change_password=False,
        )
        user.set_password(secrets.token_urlsafe(32))
        db.session.add(user)
        db.session.flush()

        student = Student(
            user_id=user.id,
            student_uid=assigned_emp_id,
            college_id=college.id if college else 1,
            department_id=department.id if department else 1,
            roll_number=cid,
            degree='Engineering',
            current_year='Final Year',
            graduation_year='2026',
            is_verified=True,
        )
        db.session.add(student)
        db.session.flush()

        # Link existing Application if one exists for this application_no, otherwise create it
        app_rec = Application.query.filter(
            db.func.upper(Application.application_no) == cid
        ).first()
        if not app_rec:
            app_rec = Application(
                application_no=cid,
                student_id=student.id,
                plan_id=plan.id if plan else None,
                status='APPROVED',
                candidate_name=name_clean,
                candidate_email=email_clean,
                candidate_phone=phone_clean,
                applied_role=role_clean,
                is_converted_to_employee=True,
                converted_employee_id=assigned_emp_id,
            )
            db.session.add(app_rec)
            db.session.flush()
        else:
            app_rec.student_id = student.id
            app_rec.plan_id = plan.id if plan else app_rec.plan_id
            app_rec.is_converted_to_employee = True
            app_rec.converted_employee_id = assigned_emp_id

        start_dt = date.today()
        end_dt = start_dt + relativedelta(months=duration_months)
        approved_mentors = get_approved_mentors()
        mentor = approved_mentors[0] if approved_mentors else None

        from app.services.domain_service import DomainService
        canon_dom, dom_rev_req, _, domain_preserved = DomainService.resolve_candidate_domain(
            candidate.get('department'), role_clean
        )
        domain_clean = domain_preserved or (candidate.get('department') or role_clean or '').strip() or None

        internship = Internship(
            internship_no=assigned_emp_id,
            student_id=student.id,
            application_id=app_rec.id,
            plan_id=plan.id if plan else 1,
            status='ACTIVE',
            start_date=start_dt.strftime('%d %b %Y'),
            end_date=end_dt.strftime('%d %b %Y'),
            progress_percent=0,
            current_stage='Week 1 Understanding & Setup',
            mentor_id=mentor.id if mentor else None,
            domain=domain_clean,
            canonical_domain=canon_dom,
            domain_review_required=dom_rev_req,
            allocation_status='PENDING',
        )
        db.session.add(internship)
        db.session.flush()

        # Allocate unique eligible problem via intelligent allocation engine;
        # preserves account issuance with PENDING_ALLOCATION status if pool is empty or domain needs review.
        allocated_problem = None
        if college:
            assignment, _ = ProblemAllocationService.allocate_for_internship(
                internship=internship,
                assigned_by_user=admin_user,
                college_id=student.college_id,
                domain=canon_dom or domain_clean,
                allow_controlled_reuse=True,
                require_tasks=True,
            )
            if assignment:
                allocated_problem = assignment.project

        return user, student, app_rec, internship, allocated_problem

    @classmethod
    def issue_credentials(
        cls,
        candidate_id: str,
        admin_user: Optional[User] = None,
        raw_ip: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Idempotently issue an Internship Portal account + single-use activation email
        for an Assessment Site candidate after revalidating verified offer issuance.
        """
        cid = str(candidate_id or '').strip().upper()
        if not cid:
            return {'success': False, 'status_code': 400, 'error': 'Candidate ID is required.'}

        # 1. Early duplicate check by Assessment Site Candidate ID
        existing_issuance = CandidateAccountIssuance.query.filter(
            db.func.upper(CandidateAccountIssuance.candidate_id) == cid
        ).first()
        if existing_issuance and existing_issuance.user_id:
            if existing_issuance.issuance_status in ('CREDENTIALS_SENT', 'ALREADY_REGISTERED'):
                return {
                    'success': True,
                    'already_exists': True,
                    'status_code': 200,
                    'message': f"Account already registered for {existing_issuance.candidate_name} ({existing_issuance.employee_id}).",
                    'issuance': existing_issuance.to_dict(),
                }
            # Preserve existing account when email failed/pending; trigger safe retry path without duplicate user
            return cls.retry_activation_email(cid, admin_user=admin_user, raw_ip=raw_ip)

        # 2. Live revalidation against Assessment Site API (never trust browser table state)
        ok, candidate, verify_err = AssessmentSiteClient.fetch_candidate_by_id(cid)
        if not ok or not candidate:
            return {
                'success': False,
                'status_code': 400,
                'error': verify_err or 'Unable to verify offer status on Assessment Site.',
            }

        email_clean = (candidate.get('email') or '').strip().lower()
        if not email_clean or '@' not in email_clean:
            return {
                'success': False,
                'status_code': 400,
                'error': f'Candidate {cid} does not have a valid registered email address on the Assessment Site.',
            }

        # 3. Duplicate prevention against existing Portal User or Application
        existing_user = User.query.filter(db.func.lower(User.email) == email_clean).first()
        existing_app = Application.query.filter(db.func.upper(Application.application_no) == cid).first()
        if not existing_user and existing_app and existing_app.student and existing_app.student.user:
            existing_user = existing_app.student.user

        if existing_user:
            stu = existing_user.student_profile
            existing_intern = stu.active_internship if stu else None
            if not existing_issuance:
                existing_issuance = CandidateAccountIssuance(
                    candidate_id=cid,
                    application_id=candidate.get('application_id') or cid,
                    offer_letter_number=candidate.get('offer_letter_number'),
                    candidate_name=candidate.get('candidate_name') or existing_user.full_name,
                    candidate_email=email_clean,
                    candidate_phone=candidate.get('mobile'),
                    department=candidate.get('department') or None,
                    offered_role=candidate.get('offered_role'),
                    internship_duration=candidate.get('duration'),
                    offer_status=candidate.get('offer_status') or 'ISSUED',
                    offer_verified_at=datetime.utcnow(),
                    user_id=existing_user.id,
                    student_id=stu.id if stu else None,
                    internship_id=existing_intern.id if existing_intern else None,
                    employee_id=existing_user.employee_id,
                    login_user_id=getattr(existing_user, 'login_user_id', None),
                    account_creation_status='ALREADY_REGISTERED',
                    email_delivery_status='SENT',
                    issuance_status='ALREADY_REGISTERED',
                    issued_by_id=admin_user.id if admin_user else None,
                )
                db.session.add(existing_issuance)
                db.session.commit()

            return {
                'success': True,
                'already_exists': True,
                'status_code': 200,
                'message': f"An Internship Portal account already exists for {email_clean} ({existing_user.employee_id or 'Existing Account'}).",
                'issuance': existing_issuance.to_dict(),
            }

        # 4. Atomic, Concurrency-Safe Portal Account & Tracking Creation
        user = None
        student = None
        internship = None
        allocated_problem = None
        issuance = None
        activation_url = ''

        try:
            with _issuance_lock:
                for attempt in range(5):
                    try:
                        with db.session.begin_nested():
                            user, student, app_rec, internship, allocated_problem = cls._create_portal_account_records(
                                candidate=candidate,
                                admin_user=admin_user,
                                id_offset=attempt,
                            )

                            now = datetime.utcnow()
                            issuance = existing_issuance or CandidateAccountIssuance(candidate_id=cid)
                            issuance.application_id = candidate.get('application_id') or cid
                            issuance.offer_letter_number = candidate.get('offer_letter_number')
                            issuance.candidate_name = candidate.get('candidate_name') or user.full_name
                            issuance.candidate_email = email_clean
                            issuance.candidate_phone = candidate.get('mobile')
                            issuance.department = candidate.get('department') or candidate.get('internship_domain') or None
                            issuance.offered_role = OnboardingEmailService.resolve_authoritative_role(
                                candidate.get('offered_role'),
                                department=issuance.department,
                            )
                            issuance.canonical_domain = internship.canonical_domain
                            issuance.domain_review_required = bool(internship.domain_review_required)
                            issuance.internship_duration = OnboardingEmailService.normalize_duration_display(candidate.get('duration'))
                            issuance.offer_status = candidate.get('offer_status') or 'ISSUED'
                            issuance.offer_verified_at = now
                            issuance.user_id = user.id
                            issuance.student_id = student.id
                            issuance.internship_id = internship.id
                            issuance.employee_id = user.employee_id
                            issuance.login_user_id = user.login_user_id
                            issuance.account_creation_status = 'CREATED'
                            issuance.email_delivery_status = 'PENDING'
                            issuance.issuance_status = 'ACCOUNT_CREATED_EMAIL_PENDING'
                            issuance.issued_by_id = admin_user.id if admin_user else None
                            issuance.error_details = None

                            if not existing_issuance:
                                db.session.add(issuance)
                            db.session.flush()

                            raw_token = cls._create_activation_token_for_user(user.id, issuance_id=issuance.id)
                            activation_url = cls._build_activation_url(raw_token)

                            if admin_user:
                                db.session.add(AuditLog(
                                    actor_id=admin_user.id,
                                    actor_role=admin_user.role,
                                    action='ISSUE_ASSESSMENT_CANDIDATE_ACCOUNT',
                                    target_entity='candidate_account_issuances',
                                    target_id=str(issuance.id),
                                    details_json=json.dumps({
                                        'candidate_id': cid,
                                        'application_id': issuance.application_id,
                                        'login_user_id': user.login_user_id,
                                        'employee_id': user.employee_id,
                                        'student_id': student.id,
                                        'duration_months': cls._parse_duration_months(candidate.get('duration')),
                                        'problem_code': allocated_problem.project_code if allocated_problem else None,
                                    }),
                                    ip_address=raw_ip,
                                ))
                        break
                    except IntegrityError:
                        db.session.expire_all()
                        # Check if a concurrent worker already registered this candidate or email
                        concurrent_issuance = CandidateAccountIssuance.query.filter(
                            db.func.upper(CandidateAccountIssuance.candidate_id) == cid
                        ).first()
                        concurrent_user = User.query.filter(db.func.lower(User.email) == email_clean).first()
                        if concurrent_issuance and concurrent_issuance.user_id:
                            return {
                                'success': True,
                                'already_exists': True,
                                'status_code': 200,
                                'message': f"Account already registered for {concurrent_issuance.candidate_name} ({concurrent_issuance.login_user_id or concurrent_issuance.employee_id}).",
                                'issuance': concurrent_issuance.to_dict(),
                            }
                        if concurrent_user:
                            return {
                                'success': True,
                                'already_exists': True,
                                'status_code': 200,
                                'message': f"An Internship Portal account already exists for {email_clean} ({concurrent_user.login_user_id or concurrent_user.employee_id or 'Existing Account'}).",
                            }
                        if attempt == 4:
                            raise

            db.session.commit()
        except Exception as exc:
            db.session.rollback()
            logger.error("Failed creating portal account for candidate %s: %s", cid, exc)
            return {
                'success': False,
                'status_code': 500,
                'error': f'Failed to create Internship Portal account: {str(exc)}',
            }

        # 5. Dispatch Onboarding Activation Email (only mark CREDENTIALS_SENT on provider confirmation)
        email_ok, email_msg, provider_id = OnboardingEmailService.send_activation_email(
            recipient_email=email_clean,
            recipient_name=issuance.candidate_name,
            offered_role=issuance.offered_role,
            internship_duration=issuance.internship_duration,
            candidate_id=cid,
            employee_id=user.employee_id,
            user_id=user.login_user_id,
            activation_url=activation_url,
            department=issuance.department,
        )

        if email_ok:
            sent_at = datetime.utcnow()
            delivery_state = 'ACCEPTED' if 'accepted by brevo' in (email_msg or '').lower() else 'SENT'
            issuance.email_delivery_status = delivery_state
            issuance.issuance_status = 'CREDENTIALS_SENT'
            issuance.credentials_issued_at = sent_at
            issuance.email_provider_id = provider_id
            issuance.error_details = None
            issuance.record_email_attempt(
                outcome=delivery_state,
                admin_user=admin_user,
                provider_id=provider_id,
                is_retry=False,
            )
            db.session.commit()
            return {
                'success': True,
                'already_exists': False,
                'email_sent': True,
                'email_accepted': delivery_state == 'ACCEPTED',
                'status_code': 200,
                'message': f"Credentials issued ({user.login_user_id} / {user.employee_id}) — {email_msg} for {email_clean}.",
                'issuance': issuance.to_dict(),
            }
        else:
            # Preserve created account cleanly; revoke unconfirmed token and allow safe retry
            AccountActivationToken.query.filter_by(user_id=user.id, is_used=False, is_revoked=False).update(
                {'is_revoked': True}
            )
            issuance.email_delivery_status = 'FAILED'
            issuance.issuance_status = 'EMAIL_FAILED'
            issuance.credentials_issued_at = None
            issuance.error_details = email_msg
            issuance.record_email_attempt(
                outcome='FAILED',
                admin_user=admin_user,
                error=email_msg,
                is_retry=False,
            )
            db.session.commit()
            return {
                'success': False,
                'account_created': True,
                'email_failed': True,
                'can_retry': True,
                'status_code': 502,
                'error': f"Account {user.login_user_id} ({user.employee_id}) was created, but onboarding email delivery failed: {email_msg}",
                'issuance': issuance.to_dict(),
            }

    @classmethod
    def retry_activation_email(
        cls,
        candidate_id: str,
        admin_user: Optional[User] = None,
        raw_ip: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Safely retry sending the onboarding activation email for an existing account
        without creating a second user, student, or internship record.
        """
        cid = str(candidate_id or '').strip().upper()
        issuance = CandidateAccountIssuance.query.filter(
            db.func.upper(CandidateAccountIssuance.candidate_id) == cid
        ).first()

        if not issuance or not issuance.user:
            return {
                'success': False,
                'status_code': 404,
                'error': 'No existing account issuance record found for retry.',
            }

        user = issuance.user
        now = datetime.utcnow()
        issuance.last_email_retry_at = now
        raw_token = cls._create_activation_token_for_user(user.id, issuance_id=issuance.id)
        activation_url = cls._build_activation_url(raw_token)
        db.session.flush()

        email_ok, email_msg, provider_id = OnboardingEmailService.send_activation_email(
            recipient_email=issuance.candidate_email,
            recipient_name=issuance.candidate_name,
            offered_role=issuance.offered_role or 'Intern',
            internship_duration=issuance.internship_duration,
            candidate_id=cid,
            employee_id=user.employee_id or '',
            user_id=getattr(user, 'login_user_id', None) or issuance.login_user_id,
            activation_url=activation_url,
            department=issuance.department,
        )

        if email_ok:
            delivery_state = 'ACCEPTED' if 'accepted by brevo' in (email_msg or '').lower() else 'SENT'
            issuance.email_delivery_status = delivery_state
            issuance.issuance_status = 'CREDENTIALS_SENT'
            issuance.credentials_issued_at = issuance.credentials_issued_at or now
            issuance.email_provider_id = provider_id
            issuance.error_details = None
            issuance.record_email_attempt(
                outcome=delivery_state,
                admin_user=admin_user,
                provider_id=provider_id,
                is_retry=True,
            )
            if admin_user:
                db.session.add(AuditLog(
                    actor_id=admin_user.id,
                    actor_role=admin_user.role,
                    action='RETRY_ACTIVATION_EMAIL',
                    target_entity='candidate_account_issuances',
                    target_id=str(issuance.id),
                    details_json=json.dumps({
                        'candidate_id': cid,
                        'login_user_id': user.login_user_id,
                        'employee_id': user.employee_id,
                        'delivery_state': delivery_state,
                        'retry_count': issuance.email_retry_count,
                    }),
                    ip_address=raw_ip,
                ))
            db.session.commit()
            return {
                'success': True,
                'email_sent': True,
                'email_accepted': delivery_state == 'ACCEPTED',
                'retried': True,
                'status_code': 200,
                'message': f"Onboarding email {email_msg.lower()} for {issuance.candidate_email} ({user.login_user_id or user.employee_id}).",
                'issuance': issuance.to_dict(),
            }
        else:
            AccountActivationToken.query.filter_by(user_id=user.id, is_used=False, is_revoked=False).update(
                {'is_revoked': True}
            )
            issuance.email_delivery_status = 'FAILED'
            issuance.issuance_status = 'EMAIL_FAILED'
            issuance.error_details = email_msg
            issuance.record_email_attempt(
                outcome='FAILED',
                admin_user=admin_user,
                error=email_msg,
                is_retry=True,
            )
            db.session.commit()
            return {
                'success': False,
                'account_created': True,
                'email_failed': True,
                'can_retry': True,
                'status_code': 502,
                'error': f"Email retry failed for {issuance.candidate_email}: {email_msg}",
                'issuance': issuance.to_dict(),
            }

    @staticmethod
    def validate_activation_token(raw_token: str) -> Tuple[Optional[AccountActivationToken], Optional[str]]:
        """Validate raw activation token safely without exposing token values or hashes."""
        if not raw_token or len(str(raw_token).strip()) < 16:
            return None, 'Invalid or malformed activation link.'

        token_hash = AccountActivationToken.hash_token(raw_token.strip())
        token_rec = AccountActivationToken.query.filter_by(token_hash=token_hash).first()
        if not token_rec:
            return None, 'This activation link is invalid or has already been replaced.'
        if token_rec.is_used:
            return None, 'This activation link has already been used. Please sign in with your password.'
        if token_rec.is_revoked:
            return None, 'This activation link has been revoked. Please contact Anti-Matrix support for a new link.'
        if token_rec.is_expired:
            return None, 'This activation link has expired. Please request a new activation link from your administrator.'

        return token_rec, None

    @classmethod
    def activate_account(
        cls,
        raw_token: str,
        new_password: str,
        confirm_password: str,
        raw_ip: Optional[str] = None,
    ) -> Tuple[bool, Optional[User], str]:
        """Consume single-use activation token and set user's chosen password."""
        token_rec, err = cls.validate_activation_token(raw_token)
        if not token_rec:
            return False, None, err or 'Invalid activation link.'

        if not new_password or len(new_password) < 8:
            return False, None, 'Password must be at least 8 characters long.'
        if new_password != confirm_password:
            return False, None, 'Passwords do not match. Please verify and try again.'

        user = token_rec.user
        if not user:
            return False, None, 'Associated user account could not be found.'

        now = datetime.utcnow()
        user.set_password(new_password)
        user.must_change_password = False
        user.password_changed_at = now
        user.is_active = True

        # Synchronize corporate Employee record if one exists with matching employee_id
        if user.employee_id:
            emp = Employee.query.filter(
                db.func.upper(Employee.employee_id) == user.employee_id.upper()
            ).first()
            if emp:
                emp.reset_password(new_password)
            cred = EmployeeOnboardingCredential.query.filter(
                db.func.upper(EmployeeOnboardingCredential.employee_id) == user.employee_id.upper()
            ).first()
            if cred:
                cred.mark_reset()

        token_rec.is_used = True
        token_rec.used_at = now

        db.session.add(AuditLog(
            actor_id=user.id,
            actor_role=user.role,
            action='ACTIVATE_CANDIDATE_ACCOUNT',
            target_entity='users',
            target_id=str(user.id),
            details_json=json.dumps({'employee_id': user.employee_id}),
            ip_address=raw_ip,
        ))
        db.session.commit()
        id_summary = (
            f"Login User ID {user.login_user_id} (Employee ID {user.employee_id})"
            if getattr(user, 'login_user_id', None)
            else f"Employee ID {user.employee_id}"
        )
        return True, user, f"Account activated successfully! You may now sign in with {id_summary}."
