import json
import logging
import secrets
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import func
from sqlalchemy.exc import OperationalError, IntegrityError

from app.extensions import db
from app.models import (
    AuditLog,
    College,
    Internship,
    Notification,
    Project,
    ProjectAssignment,
    ProjectWeek,
    Student,
    User,
    WeeklyMilestone,
    WeeklySubmission,
    WeeklyTask,
)

logger = logging.getLogger('anti_matrix.allocation')


DOMAIN_FAMILY_SYNONYMS: Dict[str, Tuple[str, ...]] = {
    'ai_ml': (
        'ai/ml', 'ai & ml', 'ai', 'ml', 'aiml', 'artificial intelligence',
        'machine learning', 'data science', 'data scientist', 'deep learning',
        'nlp', 'computer vision', 'generative ai', 'ai engineer',
    ),
    'web_dev': (
        'web development', 'web dev', 'web', 'full stack', 'fullstack',
        'full-stack', 'frontend', 'backend', 'react', 'node', 'flask', 'django',
        'mern', 'mean', 'software engineering', 'web application',
    ),
    'data_analytics': (
        'data analytics', 'data analyst', 'analytics', 'business intelligence',
        'power bi', 'tableau', 'data engineering', 'sql analytics',
    ),
    'cloud_devops': (
        'cloud', 'devops', 'cloud & devops', 'cybersecurity', 'security',
        'microservices', 'aws', 'azure', 'gcp', 'kubernetes', 'docker',
        'sre', 'cloud microservices',
    ),
    'mobile': (
        'mobile', 'android', 'ios', 'flutter', 'react native', 'kotlin', 'swift',
    ),
    'iot_embedded': (
        'iot', 'embedded', 'iot & green tech', 'robotics', 'arduino', 'raspberry pi',
    ),
    'blockchain': (
        'blockchain', 'web3', 'solidity', 'smart contracts',
    ),
    'python': (
        'python', 'python developer', 'python backend',
    ),
}

GENERIC_ROLE_MARKERS = {
    'intern', 'internship', 'project intern', 'professional intern',
    '1 month project intern', '3 month professional intern', 'software intern',
    'trainee', 'associate intern',
}


def normalize_domain_family(raw_domain: Optional[str]) -> Optional[str]:
    """Map free-text department/role/domain strings to canonical domain families."""
    if not raw_domain:
        return None
    val = ' '.join(str(raw_domain).strip().lower().split())
    if not val or val in GENERIC_ROLE_MARKERS:
        return None

    # Strip track prefix hints if present (e.g., "3 Month Professional Data Scientist")
    for prefix in ('1 month project ', '3 month professional ', '1-month ', '3-month '):
        if val.startswith(prefix):
            val = val[len(prefix):].strip()

    if not val or val in GENERIC_ROLE_MARKERS:
        return None

    best_family = None
    best_len = 0
    for family, keywords in DOMAIN_FAMILY_SYNONYMS.items():
        for kw in keywords:
            if kw in val and len(kw) > best_len:
                best_family = family
                best_len = len(kw)
    return best_family


def domains_match(employee_domain: Optional[str], project_domain: Optional[str]) -> bool:
    """
    Strictly check whether an employee's domain matches the project's domain.
    If no specific technical domain is present on the employee/application, allow matching any domain.
    Never silently allocate an unrelated domain when a specific domain is requested.
    """
    if not employee_domain or not str(employee_domain).strip():
        return True

    emp_raw = ' '.join(str(employee_domain).strip().lower().split())
    if emp_raw in GENERIC_ROLE_MARKERS:
        return True

    proj_raw = ' '.join(str(project_domain or '').strip().lower().split())
    if not proj_raw:
        return False

    if emp_raw == proj_raw or emp_raw in proj_raw or proj_raw in emp_raw:
        return True

    emp_family = normalize_domain_family(emp_raw)
    proj_family = normalize_domain_family(proj_raw)
    if emp_family and proj_family:
        return emp_family == proj_family

    # If employee specified an explicit technical domain that doesn't match any synonym family,
    # fall back only to meaningful token intersection (>=3 char tokens, excluding filler words).
    stop_words = {'and', 'the', 'for', 'with', 'intern', 'internship', 'engineer', 'developer', 'month', 'project', 'track'}
    emp_tokens = {t for t in emp_raw.replace('/', ' ').replace('&', ' ').replace('-', ' ').split() if len(t) >= 3 and t not in stop_words}
    proj_tokens = {t for t in proj_raw.replace('/', ' ').replace('&', ' ').replace('-', ' ').split() if len(t) >= 3 and t not in stop_words}
    if not emp_tokens:
        return True
    return bool(emp_tokens & proj_tokens)


def project_has_valid_structure(project: Project) -> bool:
    """Verify project has configured milestones/weeks and at least one task."""
    weeks = project.project_weeks.all()
    if not weeks:
        return False
    return any(w.tasks.count() > 0 for w in weeks)


class ProblemAllocationService:
    """
    Intelligent, concurrency-safe service for allocating master projects to internships:
    - Enforces strict duration matching (1-Month <-> 1-Month, 3-Month <-> 3-Month)
    - Enforces strict domain matching (never silently allocates an unrelated domain)
    - Applies 5-tier fairness & uniqueness priority before controlled reuse
    - Supports atomic locking, idempotency, snapshot isolation, and audited reassignment
    """

    ACTIVE_ASSIGNMENT_STATUSES = [
        'ASSIGNED', 'IN_PROGRESS', 'SUBMITTED',
        'REVISION_REQUIRED', 'UNDER_EVALUATION', 'ACTIVE',
    ]

    _RNG = secrets.SystemRandom()

    @staticmethod
    def _build_project_snapshot(project: Project) -> str:
        return json.dumps({
            'project_id': project.id,
            'project_code': project.project_code,
            'version': getattr(project, 'version', 1) or 1,
            'title': project.title,
            'domain': project.domain,
            'difficulty': project.difficulty,
            'duration_months': project.duration_months,
            'duration_weeks': project.duration_weeks,
            'description': project.description,
            'problem_statement': project.problem_statement,
            'expected_outcome': project.expected_outcome,
            'objectives': project.objectives,
            'technology_stack': project.tech_stack,
            'prerequisites': project.prerequisites,
            'expected_deliverables': project.expected_deliverables,
            'snapshot_at': datetime.utcnow().isoformat() + 'Z',
        })

    @staticmethod
    def get_eligible_problems(
        college_id: Optional[int],
        duration_months: int,
        domain: Optional[str] = None,
        exclude_student_id: Optional[int] = None,
        include_reusable: bool = False,
        require_tasks: bool = False,
    ) -> List[Project]:
        """
        Return active, non-archived projects strictly matching duration and domain.
        When include_reusable is False and college_id is given, excludes projects currently
        assigned to an active student in the same college (preserves college-uniqueness contract).
        """
        dur_int = int(duration_months)
        base_query = Project.query.filter(
            Project.duration_months == dur_int,
            Project.is_active == True,
            db.or_(Project.is_archived == False, Project.is_archived.is_(None)),
        )

        # Lock rows on PostgreSQL when executing inside a transaction to prevent double-pick races
        try:
            dialect = db.engine.dialect.name
            if dialect == 'postgresql' and db.session.in_transaction():
                base_query = base_query.with_for_update(of=Project, skip_locked=False)
        except Exception:
            pass

        candidates = base_query.all()

        # Strict domain filtering
        if domain and str(domain).strip():
            candidates = [p for p in candidates if domains_match(domain, p.domain)]

        if require_tasks:
            candidates = [p for p in candidates if project_has_valid_structure(p)]

        if not include_reusable and college_id:
            active_same_college_rows = db.session.query(ProjectAssignment.project_id).join(
                Internship, ProjectAssignment.internship_id == Internship.id
            ).join(
                Student, Internship.student_id == Student.id
            ).filter(
                Student.college_id == college_id,
                Internship.status == 'ACTIVE',
                ProjectAssignment.status.in_(ProblemAllocationService.ACTIVE_ASSIGNMENT_STATUSES),
                db.or_(ProjectAssignment.is_active == True, ProjectAssignment.is_active.is_(None)),
            )
            if exclude_student_id:
                active_same_college_rows = active_same_college_rows.filter(Student.id != exclude_student_id)
            blocked_ids = {row[0] for row in active_same_college_rows.all()}
            candidates = [p for p in candidates if p.id not in blocked_ids]

        return candidates

    @classmethod
    def _score_project(cls, project: Project, college_id: Optional[int] = None) -> Tuple[int, int, int, int, float]:
        """
        Compute 5-tier allocation priority tuple (lower tuple wins):
        - Tier 0: Never assigned (total_assignments == 0)
        - Tier 1: Previously assigned, currently 0 active assignments
        - Tier 2: Currently has active assignments (controlled reuse)
        Ordered by: (tier, same_college_active_count, active_assignments, total_assignments, last_assigned_timestamp)
        """
        total_count = project.assignments.count()
        active_count = db.session.query(ProjectAssignment.id).join(
            Internship, ProjectAssignment.internship_id == Internship.id
        ).filter(
            ProjectAssignment.project_id == project.id,
            Internship.status == 'ACTIVE',
            ProjectAssignment.status.in_(cls.ACTIVE_ASSIGNMENT_STATUSES),
            db.or_(ProjectAssignment.is_active == True, ProjectAssignment.is_active.is_(None)),
        ).count()

        same_college_active = 0
        if college_id:
            same_college_active = db.session.query(ProjectAssignment.id).join(
                Internship, ProjectAssignment.internship_id == Internship.id
            ).join(
                Student, Internship.student_id == Student.id
            ).filter(
                ProjectAssignment.project_id == project.id,
                Student.college_id == college_id,
                Internship.status == 'ACTIVE',
                ProjectAssignment.status.in_(cls.ACTIVE_ASSIGNMENT_STATUSES),
                db.or_(ProjectAssignment.is_active == True, ProjectAssignment.is_active.is_(None)),
            ).count()

        if total_count == 0:
            tier = 0
        elif active_count == 0:
            tier = 1
        else:
            tier = 2

        last_row = project.assignments.order_by(ProjectAssignment.assigned_at.desc()).first()
        last_ts = last_row.assigned_at.timestamp() if (last_row and last_row.assigned_at) else 0.0

        return (tier, same_college_active, active_count, total_count, last_ts)

    @classmethod
    def rank_and_select_project(
        cls,
        candidates: List[Project],
        college_id: Optional[int] = None,
    ) -> Optional[Project]:
        """
        Pick a project using the 5-tier priority ranking with randomized selection
        among equally top-ranked candidates.
        """
        if not candidates:
            return None
        scored = [(cls._score_project(p, college_id=college_id), p) for p in candidates]
        best_score = min(score for score, _ in scored)
        tied_best = [p for score, p in scored if score == best_score]
        return cls._RNG.choice(tied_best)

    @classmethod
    def allocate_random_problem(
        cls,
        college_id: Optional[int],
        duration_months: int,
        domain: Optional[str] = None,
        exclude_student_id: Optional[int] = None,
        allow_controlled_reuse: bool = False,
        require_tasks: bool = False,
    ) -> Tuple[Optional[Project], Optional[str]]:
        """
        Select an eligible problem using 5-tier priority + randomized tie-breaking.
        Maintains backwards compatibility with college-unique allocation unless
        allow_controlled_reuse=True is enabled for depleted pools.
        """
        eligible = cls.get_eligible_problems(
            college_id=college_id,
            duration_months=duration_months,
            domain=domain,
            exclude_student_id=exclude_student_id,
            include_reusable=False,
            require_tasks=require_tasks,
        )

        if not eligible and allow_controlled_reuse:
            eligible = cls.get_eligible_problems(
                college_id=college_id,
                duration_months=duration_months,
                domain=domain,
                exclude_student_id=exclude_student_id,
                include_reusable=True,
                require_tasks=require_tasks,
            )

        if not eligible:
            college = db.session.get(College, college_id) if college_id else None
            col_name = college.name if college else 'this college'
            dom_hint = f" matching domain '{domain}'" if domain and normalize_domain_family(domain) else ""
            return None, (
                f"No available {duration_months}-Month project problem{dom_hint} left unassigned for {col_name}. "
                f"Please add another {duration_months}-Month problem in Admin -> Upload Tasks or Projects."
            )

        selected = cls.rank_and_select_project(eligible, college_id=college_id)
        return selected, None

    @staticmethod
    def has_work_started(assignment: Optional[ProjectAssignment]) -> bool:
        """Return True if the employee has already started work or submitted deliverables."""
        if not assignment:
            return False
        milestones = assignment.weekly_milestones.all()
        for m in milestones:
            if m.status in ('IN_PROGRESS', 'SUBMITTED', 'UNDER_REVIEW', 'APPROVED', 'COMPLETED', 'REVISION_REQUIRED', 'REDO_REQUIRED'):
                return True
            if m.submissions.count() > 0:
                return True
            if m.tasks.filter_by(is_completed=True).count() > 0:
                return True
        if assignment.status in ('SUBMITTED', 'UNDER_EVALUATION', 'PASSED', 'COMPLETED'):
            return True
        return False

    @classmethod
    def assign_problem_to_internship(
        cls,
        internship: Internship,
        project: Project,
        assigned_by_user: Optional[User] = None,
        deadline: Optional[str] = None,
        manual_override: bool = False,
        override_reason: Optional[str] = None,
        reassignment_reason: Optional[str] = None,
        allow_reassign: bool = False,
    ) -> ProjectAssignment:
        """
        Create an independent ProjectAssignment and deep-clone ProjectWeeks + ProjectTasks
        into employee-owned WeeklyMilestones and WeeklyTasks, storing a frozen project snapshot.
        """
        expected_dur = internship.effective_duration_months
        if expected_dur and int(project.duration_months) != int(expected_dur):
            raise ValueError(
                f"Duration mismatch: {expected_dur}-Month employee cannot be assigned "
                f"{project.duration_months}-Month project ({project.project_code})."
            )

        if not project.is_active or getattr(project, 'is_archived', False):
            raise ValueError(f"Project {project.project_code} is inactive or archived and cannot be assigned.")

        existing_active = internship.assignments.filter(
            ProjectAssignment.status != 'REASSIGNED',
            db.or_(ProjectAssignment.is_active == True, ProjectAssignment.is_active.is_(None)),
        ).order_by(ProjectAssignment.id.desc()).first()

        reassigned_from_id = None
        if existing_active:
            if existing_active.project_id == project.id and not allow_reassign:
                return existing_active
            if not allow_reassign:
                raise ValueError(
                    f"Internship {internship.internship_no} already has an active project assignment "
                    f"({existing_active.project.project_code}). Use explicit reassignment instead."
                )
            existing_active.status = 'REASSIGNED'
            existing_active.is_active = False
            existing_active.is_primary = False
            reassigned_from_id = existing_active.id

        assigner_id = assigned_by_user.id if assigned_by_user else None
        if not assigner_id:
            admin_fallback = User.query.filter(User.role.in_(['super_admin', 'admin'])).first()
            assigner_id = admin_fallback.id if admin_fallback else 1

        now = datetime.utcnow()
        assignment = ProjectAssignment(
            internship_id=internship.id,
            project_id=project.id,
            assigned_by=assigner_id,
            assigned_at=now,
            deadline=deadline or internship.end_date,
            status='IN_PROGRESS',
            description=f'Project assigned automatically via Anti-Matrix Problem Pool ({project.project_code})',
            is_active=True,
            is_primary=True,
            project_version=getattr(project, 'version', 1) or 1,
            project_snapshot_json=cls._build_project_snapshot(project),
            reassigned_from_id=reassigned_from_id,
            reassignment_reason=reassignment_reason,
            manual_override=bool(manual_override),
            override_reason=override_reason,
        )
        db.session.add(assignment)
        db.session.flush()

        # Deep-clone template weeks & tasks for strict employee progress isolation
        weeks = project.project_weeks.order_by(ProjectWeek.week_number.asc()).all()
        if not weeks:
            fallback_total = project.duration_weeks or (12 if project.duration_months == 3 else 4)
            for w_num in range(1, fallback_total + 1):
                m_status = 'AVAILABLE' if w_num == 1 else 'LOCKED'
                milestone = WeeklyMilestone(
                    assignment_id=assignment.id,
                    week_number=w_num,
                    title=f"Week {w_num}: {project.title}",
                    objective=project.problem_statement or project.description or f"Execute Week {w_num} deliverables",
                    instructions=f"Follow instructions for Week {w_num}.",
                    deliverables_json='[]',
                    start_week=w_num,
                    end_week=w_num,
                    status=m_status,
                    started_at=now if m_status == 'AVAILABLE' else None,
                    due_at=(now + timedelta(days=7)) if m_status == 'AVAILABLE' else None,
                    unlocked_at=now if m_status == 'AVAILABLE' else None,
                )
                db.session.add(milestone)
                db.session.flush()
                db.session.add(WeeklyTask(
                    milestone_id=milestone.id,
                    task_text=f"Complete Week {w_num} tasks for {project.project_code}",
                    is_completed=False,
                    order_num=1,
                ))
        else:
            for pw in weeks:
                m_status = 'AVAILABLE' if pw.week_number == 1 else 'LOCKED'
                milestone_title = pw.title if str(pw.title or '').lower().startswith('week') else f"Week {pw.week_number}: {pw.title}"
                milestone = WeeklyMilestone(
                    assignment_id=assignment.id,
                    week_number=pw.week_number,
                    title=milestone_title,
                    objective=pw.objective or pw.goal or pw.title,
                    instructions=pw.instructions or f"Follow instructions for Week {pw.week_number}.",
                    deliverables_json=pw.deliverables_json or pw.expected_features_json or '[]',
                    start_week=getattr(pw, 'start_week', pw.week_number),
                    end_week=getattr(pw, 'end_week', pw.week_number),
                    weight=getattr(pw, 'weight', None),
                    status=m_status,
                    started_at=now if m_status == 'AVAILABLE' else None,
                    due_at=(now + timedelta(days=7)) if m_status == 'AVAILABLE' else None,
                    unlocked_at=now if m_status == 'AVAILABLE' else None,
                )
                db.session.add(milestone)
                db.session.flush()

                for pt in pw.tasks.all():
                    wt = WeeklyTask(
                        milestone_id=milestone.id,
                        task_code=getattr(pt, 'task_code', None),
                        task_text=pt.title,
                        deliverables_json=getattr(pt, 'deliverables_json', None),
                        is_completed=False,
                        order_num=pt.order_num or pt.id,
                    )
                    db.session.add(wt)

        internship.allocation_status = 'ALLOCATED'
        if internship.student and internship.student.user:
            notif = Notification(
                user_id=internship.student.user.id,
                title=f'Project Assigned: {project.title}',
                message=f'You have been assigned the project "{project.title}" ({project.project_code}). Week 1 is now unlocked!',
                type='SUCCESS',
                link='/project',
            )
            db.session.add(notif)

        return assignment

    @classmethod
    def allocate_for_internship(
        cls,
        internship: Internship,
        assigned_by_user: Optional[User] = None,
        college_id: Optional[int] = None,
        domain: Optional[str] = None,
        allow_controlled_reuse: bool = True,
        require_tasks: bool = True,
        max_retries: int = 3,
    ) -> Tuple[Optional[ProjectAssignment], Optional[str]]:
        """
        Idempotent, concurrency-safe allocation entry point for onboarding & batch assignment.
        If zero eligible projects exist, marks internship.allocation_status = 'AWAITING_ALLOCATION',
        notifies admins, and returns (None, reason) without blocking account creation.
        """
        existing = internship.active_assignment
        if existing:
            internship.allocation_status = 'ALLOCATED'
            return existing, None

        duration_months = internship.effective_duration_months or 1
        target_college_id = college_id if college_id is not None else (internship.student.college_id if internship.student else None)
        target_domain = domain if domain is not None else internship.effective_domain

        last_err = None
        for attempt in range(max_retries):
            try:
                with db.session.begin_nested():
                    selected_project, err = cls.allocate_random_problem(
                        college_id=target_college_id,
                        duration_months=duration_months,
                        domain=target_domain,
                        exclude_student_id=internship.student_id,
                        allow_controlled_reuse=allow_controlled_reuse,
                        require_tasks=require_tasks,
                    )
                    if not selected_project:
                        internship.allocation_status = 'AWAITING_ALLOCATION'
                        last_err = err or 'No eligible project found for allocation.'
                        # Notify super admins about awaiting allocation
                        admins = User.query.filter(User.role.in_(['super_admin', 'admin'])).limit(3).all()
                        stu_name = internship.student.user.full_name if (internship.student and internship.student.user) else internship.internship_no
                        for adm in admins:
                            db.session.add(Notification(
                                user_id=adm.id,
                                title='Employee Awaiting Project Allocation',
                                message=f'{stu_name} ({internship.internship_no}) could not be auto-assigned a {duration_months}-Month project: {last_err}',
                                type='WARNING',
                                link='/admin/employees',
                            ))
                        return None, last_err

                    assignment = cls.assign_problem_to_internship(
                        internship=internship,
                        project=selected_project,
                        assigned_by_user=assigned_by_user,
                    )
                return assignment, None
            except (IntegrityError, OperationalError) as exc:
                last_err = str(exc)
                logger.warning("Allocation attempt %d/%d contention for %s: %s", attempt + 1, max_retries, internship.internship_no, exc)
                if attempt == max_retries - 1:
                    internship.allocation_status = 'AWAITING_ALLOCATION'
                    return None, f"Could not allocate unique project due to concurrency contention: {last_err}"
            except Exception as exc:
                last_err = str(exc)
                logger.warning("Allocation attempt %d/%d failed for %s: %s", attempt + 1, max_retries, internship.internship_no, exc)
                if attempt == max_retries - 1:
                    internship.allocation_status = 'AWAITING_ALLOCATION'
                    return None, last_err

        return None, last_err

    @classmethod
    def allocate_and_assign_with_retry(
        cls,
        internship: Internship,
        assigned_by_user: Optional[User] = None,
        max_retries: int = 3,
    ) -> Tuple[Optional[ProjectAssignment], Optional[str]]:
        """Backwards-compatible retry wrapper delegating to allocate_for_internship."""
        return cls.allocate_for_internship(
            internship=internship,
            assigned_by_user=assigned_by_user,
            allow_controlled_reuse=False,
            require_tasks=False,
            max_retries=max_retries,
        )

    @classmethod
    def reassign_internship_project(
        cls,
        internship: Internship,
        new_project: Project,
        admin_user: User,
        reason: str,
        force_if_started: bool = False,
        manual_override: bool = False,
        override_reason: Optional[str] = None,
    ) -> ProjectAssignment:
        """
        Safely assign or reassign a project with explicit safeguards:
        - Blocks ordinary reassignment once work has started unless force_if_started=True with a reason.
        - Never deletes prior assignments, milestones, or student submissions.
        - Audits all reassignments and manual overrides.
        """
        clean_reason = (reason or '').strip()
        existing = internship.active_assignment
        started = cls.has_work_started(existing)

        if existing and started:
            if not force_if_started:
                raise ValueError(
                    "Work has already started on the currently assigned project (submissions or completed tasks exist). "
                    "Enable explicit override confirmation and provide an audit reason to preserve history while reassigning."
                )
            if not clean_reason:
                raise ValueError("A clear audit reason is required when reassigning a project after work has started.")

        if existing and existing.project_id == new_project.id:
            raise ValueError(f"Employee is already actively assigned to project {new_project.project_code}.")

        # Enforce strict domain match unless manual_override + override_reason are explicitly provided
        emp_domain = internship.effective_domain
        if emp_domain and not domains_match(emp_domain, new_project.domain):
            if not (manual_override and (override_reason or clean_reason)):
                raise ValueError(
                    f"Domain mismatch: Employee domain ({emp_domain}) does not match project domain "
                    f"({new_project.domain}). Check manual override with an explanation to proceed."
                )

        if manual_override and not (override_reason or clean_reason):
            raise ValueError("An override reason is required when using manual project override.")

        assignment = cls.assign_problem_to_internship(
            internship=internship,
            project=new_project,
            assigned_by_user=admin_user,
            manual_override=manual_override,
            override_reason=override_reason or (clean_reason if manual_override else None),
            reassignment_reason=clean_reason or ('Initial project assignment' if not existing else 'Admin reassignment'),
            allow_reassign=True,
        )

        db.session.add(AuditLog(
            actor_id=admin_user.id,
            actor_role=admin_user.role,
            action='REASSIGN_PROJECT' if existing else 'ASSIGN_PROJECT',
            target_entity='project_assignments',
            target_id=str(assignment.id),
            details_json=json.dumps({
                'internship_id': internship.id,
                'internship_no': internship.internship_no,
                'previous_assignment_id': existing.id if existing else None,
                'previous_project_code': existing.project.project_code if existing and existing.project else None,
                'new_project_id': new_project.id,
                'new_project_code': new_project.project_code,
                'work_had_started': started,
                'manual_override': bool(manual_override),
                'reason': clean_reason or override_reason or '',
            }),
        ))
        return assignment
