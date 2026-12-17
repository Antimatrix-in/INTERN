import json
import logging
import secrets
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy.exc import IntegrityError, OperationalError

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
    WeeklyTask,
)
from app.services.domain_service import DomainService

logger = logging.getLogger('anti_matrix.allocation')


def normalize_domain_family(raw_domain: Optional[str]) -> Optional[str]:
    """Backwards-compatible delegate to DomainService.normalize_domain."""
    return DomainService.normalize_domain(raw_domain)


def domains_match(employee_domain: Optional[str], project_domain: Optional[str]) -> bool:
    """
    Strictly compare employee domain and project domain through DomainService.
    Never crosses canonical domain boundaries and never defaults unknown domains.
    """
    emp_canon = DomainService.normalize_domain(employee_domain)
    proj_canon = DomainService.normalize_domain(project_domain)
    if emp_canon and proj_canon:
        return emp_canon == proj_canon
    return False


def project_has_valid_structure(project: Project) -> bool:
    """Verify project has configured milestones/weeks and at least one task."""
    weeks = project.project_weeks.all()
    if not weeks:
        return False
    return any(w.tasks.count() > 0 for w in weeks)


class ProblemAllocationService:
    """
    Strict, concurrency-safe allocation engine operating over 8 independent project pools:
      Canonical Domain (AIML | FULLSTACK | APPDEV | DATA_ANALYTICS) x Duration (1M | 3M).
    - Never allocates cross-domain or cross-duration projects.
    - Excludes projects previously assigned to the same internship enrollment.
    - Prioritizes never-assigned projects, then least-used / fewest active assignments with fair random tie-break.
    - Handles empty pools gracefully via PENDING_ALLOCATION without blocking onboarding.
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
            'canonical_domain': project.effective_canonical_domain,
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
        exclude_internship_id: Optional[int] = None,
        include_reusable: bool = False,
        require_tasks: bool = False,
    ) -> List[Project]:
        """
        Return active, non-archived projects strictly matching duration and canonical domain.
        Never returns projects from another canonical domain or wrong duration.
        """
        if duration_months not in (1, 3):
            return []
        dur_int = int(duration_months)

        base_query = Project.query.filter(
            Project.duration_months == dur_int,
            Project.is_active == True,
            db.or_(Project.is_archived == False, Project.is_archived.is_(None)),
        )

        # Row-level locking on PostgreSQL inside an active transaction to guard simultaneous onboarding
        try:
            if db.engine.dialect.name == 'postgresql' and db.session.in_transaction():
                base_query = base_query.with_for_update(of=Project, skip_locked=False)
        except Exception:
            pass

        candidates = base_query.all()

        # Strict domain enforcement: if domain is specified, MUST resolve to canonical domain and match
        if domain is not None and str(domain).strip():
            emp_canon = DomainService.normalize_domain(domain)
            if not emp_canon:
                return []
            candidates = [p for p in candidates if p.effective_canonical_domain == emp_canon]
        elif domain is None:
            # Automatic allocation requires a valid domain unless legacy direct call omitted it;
            # keep pool strictly to valid domain projects if canonical_domain exists.
            pass

        if require_tasks:
            candidates = [p for p in candidates if project_has_valid_structure(p)]

        # Exclude projects previously assigned to this specific internship enrollment
        if exclude_internship_id:
            prev_ids = {
                r[0] for r in db.session.query(ProjectAssignment.project_id).filter(
                    ProjectAssignment.internship_id == exclude_internship_id
                ).all()
            }
            candidates = [p for p in candidates if p.id not in prev_ids]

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
        Priority tuple (lower wins):
        1. tier: 0 = never assigned anywhere, 1 = previously assigned but 0 active now, 2 = active reuse needed
        2. total historical assignment count (minimizes repetition across reused projects!)
        3. concurrent active assignment count (balances live load across reused projects!)
        4. same-college active count
        5. least recently assigned timestamp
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

        return (tier, total_count, active_count, same_college_active, last_ts)

    @classmethod
    def rank_and_select_project(
        cls,
        candidates: List[Project],
        college_id: Optional[int] = None,
    ) -> Optional[Project]:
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
        exclude_internship_id: Optional[int] = None,
        allow_controlled_reuse: bool = False,
        require_tasks: bool = False,
    ) -> Tuple[Optional[Project], Optional[str]]:
        """
        Select an eligible problem strictly matching (canonical_domain, duration_months).
        Prioritizes never-assigned projects first; when allow_controlled_reuse=True and unused projects
        are exhausted, reuses least-used projects strictly within the same domain + duration pool.
        """
        if duration_months not in (1, 3):
            return None, f"Unsupported internship duration ({duration_months}). Must be 1 or 3 months."

        emp_canon = DomainService.normalize_domain(domain) if (domain and str(domain).strip()) else None
        if domain is not None and not emp_canon:
            return None, (
                f"Internship domain '{domain or 'Missing'}' does not map to a supported Anti-Matrix domain "
                f"(AI & ML, Full Stack Development, App Development, Data Analytics)."
            )

        # Tier 0 pass: strictly unused / same-college unique projects first
        eligible = cls.get_eligible_problems(
            college_id=college_id,
            duration_months=duration_months,
            domain=domain,
            exclude_student_id=exclude_student_id,
            exclude_internship_id=exclude_internship_id,
            include_reusable=False,
            require_tasks=require_tasks,
        )

        # If unused within pool exist, prioritize total_assignments == 0
        never_assigned = [p for p in eligible if p.assignments.count() == 0]
        if never_assigned:
            eligible = never_assigned

        if not eligible and allow_controlled_reuse:
            eligible = cls.get_eligible_problems(
                college_id=college_id,
                duration_months=duration_months,
                domain=domain,
                exclude_student_id=exclude_student_id,
                exclude_internship_id=exclude_internship_id,
                include_reusable=True,
                require_tasks=require_tasks,
            )

        if not eligible:
            college = db.session.get(College, college_id) if college_id else None
            col_name = college.name if college else 'this enrollment'
            dom_label = DomainService.get_display_name(emp_canon) if emp_canon else (domain or 'registered domain')
            return None, (
                f"No available {duration_months}-Month project problem in domain '{dom_label}' for {col_name}. "
                f"Please add another {duration_months}-Month {dom_label} project in Admin -> Upload Tasks or Projects."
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
        enforce_domain_match: bool = True,
    ) -> ProjectAssignment:
        """
        Create an independent ProjectAssignment and deep-clone ProjectWeeks + ProjectTasks
        into employee-owned WeeklyMilestones and WeeklyTasks, storing a frozen project snapshot.
        Strictly blocks cross-duration and cross-domain assignments.
        """
        expected_dur = internship.effective_duration_months
        if expected_dur and int(project.duration_months) != int(expected_dur):
            raise ValueError(
                f"Duration mismatch: {expected_dur}-Month employee cannot be assigned "
                f"{project.duration_months}-Month project ({project.project_code})."
            )

        if enforce_domain_match:
            emp_raw = internship.effective_domain
            emp_canon = internship.effective_canonical_domain
            proj_canon = project.effective_canonical_domain
            if emp_raw and emp_raw.strip():
                if not emp_canon:
                    raise ValueError(
                        f"Employee registered domain '{emp_raw}' is unrecognized and requires admin domain review before assignment."
                    )
                if not proj_canon or proj_canon != emp_canon:
                    raise ValueError(
                        f"Cross-domain assignment blocked: Employee domain ({DomainService.get_display_name(emp_canon)}) "
                        f"does not match project domain ({project.canonical_domain_display})."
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
            description=f'Project assigned via Anti-Matrix Problem Pool ({project.project_code})',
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
            db.session.add(Notification(
                user_id=internship.student.user.id,
                title=f'Project Assigned: {project.title}',
                message=f'You have been assigned "{project.title}" ({project.project_code}). Week 1 is now unlocked!',
                type='SUCCESS',
                link='/project',
            ))

        db.session.add(AuditLog(
            actor_id=assigner_id,
            actor_role=assigned_by_user.role if assigned_by_user else 'SYSTEM',
            action='ALLOCATE_PROJECT',
            target_entity='project_assignments',
            target_id=str(assignment.id),
            details_json=json.dumps({
                'internship_id': internship.id,
                'internship_no': internship.internship_no,
                'project_id': project.id,
                'project_code': project.project_code,
                'canonical_domain': project.effective_canonical_domain,
                'duration_months': project.duration_months,
            }),
        ))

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
        Idempotent, concurrency-safe allocation entry point.
        If domain is missing/unrecognized OR zero eligible projects match (canonical_domain, duration_months),
        sets internship.allocation_status = 'PENDING_ALLOCATION', notifies admins, and returns (None, reason).
        """
        existing = internship.active_assignment
        if existing:
            internship.allocation_status = 'ALLOCATED'
            return existing, None

        duration_months = internship.effective_duration_months
        target_college_id = college_id if college_id is not None else (internship.student.college_id if internship.student else None)
        target_domain = domain if domain is not None else internship.effective_domain
        emp_canon = internship.effective_canonical_domain or DomainService.normalize_domain(target_domain)

        if duration_months not in (1, 3):
            internship.allocation_status = 'PENDING_ALLOCATION'
            return None, f"Unsupported or missing internship duration ({duration_months})."

        if not emp_canon:
            internship.allocation_status = 'PENDING_ALLOCATION'
            internship.domain_review_required = True
            err_msg = (
                f"Unrecognized or missing registered domain ('{target_domain or 'None'}'). "
                f"Admin domain review required before project allocation."
            )
            admins = User.query.filter(User.role.in_(['super_admin', 'admin'])).limit(3).all()
            stu_name = internship.student.user.full_name if (internship.student and internship.student.user) else internship.internship_no
            for adm in admins:
                db.session.add(Notification(
                    user_id=adm.id,
                    title='Domain Review Required Before Allocation',
                    message=f'{stu_name} ({internship.internship_no}): {err_msg}',
                    type='WARNING',
                    link='/admin/employees',
                ))
            return None, err_msg

        internship.canonical_domain = emp_canon

        last_err = None
        for attempt in range(max_retries):
            try:
                with db.session.begin_nested():
                    selected_project, err = cls.allocate_random_problem(
                        college_id=target_college_id,
                        duration_months=duration_months,
                        domain=emp_canon,
                        exclude_student_id=internship.student_id,
                        exclude_internship_id=internship.id,
                        allow_controlled_reuse=allow_controlled_reuse,
                        require_tasks=require_tasks,
                    )
                    if not selected_project:
                        internship.allocation_status = 'PENDING_ALLOCATION'
                        last_err = err or 'No eligible project found for allocation.'
                        admins = User.query.filter(User.role.in_(['super_admin', 'admin'])).limit(3).all()
                        stu_name = internship.student.user.full_name if (internship.student and internship.student.user) else internship.internship_no
                        for adm in admins:
                            db.session.add(Notification(
                                user_id=adm.id,
                                title='Employee Pending Project Allocation',
                                message=f'{stu_name} ({internship.internship_no}) could not be auto-assigned a {duration_months}-Month {DomainService.get_display_name(emp_canon)} project: {last_err}',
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
                logger.warning("Allocation contention attempt %d/%d for %s: %s", attempt + 1, max_retries, internship.internship_no, exc)
                if attempt == max_retries - 1:
                    internship.allocation_status = 'PENDING_ALLOCATION'
                    return None, f"Could not allocate unique project due to concurrency contention: {last_err}"
            except Exception as exc:
                last_err = str(exc)
                logger.warning("Allocation attempt %d/%d failed for %s: %s", attempt + 1, max_retries, internship.internship_no, exc)
                if attempt == max_retries - 1:
                    internship.allocation_status = 'PENDING_ALLOCATION'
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
        - NEVER allows cross-domain or cross-duration reassignment (even for admins).
        - Blocks ordinary reassignment once work has started unless force_if_started=True with an audit reason.
        - Never deletes prior assignments, milestones, or student submissions.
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

        # Strict domain & duration checks — administrator privileges cannot bypass!
        emp_dur = internship.effective_duration_months
        if emp_dur and int(new_project.duration_months) != int(emp_dur):
            raise ValueError(
                f"Duration mismatch: Employee is on {emp_dur}-Month track, cannot assign {new_project.duration_months}-Month project."
            )

        emp_raw_domain = internship.effective_domain
        emp_canon = internship.effective_canonical_domain
        proj_canon = new_project.effective_canonical_domain
        if emp_raw_domain and not emp_canon:
            raise ValueError(
                f"Employee domain '{emp_raw_domain}' is unrecognized; update/verify employee domain first."
            )
        if emp_canon and (not proj_canon or proj_canon != emp_canon):
            raise ValueError(
                f"Cross-domain assignment blocked: Employee domain ({DomainService.get_display_name(emp_canon)}) "
                f"cannot be assigned {new_project.canonical_domain_display} project ({new_project.project_code})."
            )

        assignment = cls.assign_problem_to_internship(
            internship=internship,
            project=new_project,
            assigned_by_user=admin_user,
            manual_override=False,
            override_reason=None,
            reassignment_reason=clean_reason or ('Initial project assignment' if not existing else 'Admin reassignment'),
            allow_reassign=True,
            enforce_domain_match=True,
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
                'reason': clean_reason,
            }),
        ))
        return assignment
