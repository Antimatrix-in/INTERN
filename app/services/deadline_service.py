from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from dateutil.relativedelta import relativedelta
from flask import current_app, has_app_context, has_request_context, url_for

from app.extensions import db
from app.models import Notification


DATE_FORMATS = (
    '%d %b %Y',
    '%Y-%m-%d',
    '%d-%m-%Y',
    '%d/%m/%Y',
    '%b %d, %Y',
    '%d %B %Y',
    '%Y/%m/%d',
)

YEARLESS_FORMATS = (
    '%d %b',
    '%d %B',
    '%b %d',
)

SUBMITTED_STATUSES = {'SUBMITTED', 'UNDER_REVIEW'}
COMPLETED_STATUSES = {'COMPLETED', 'APPROVED'}
REVISION_STATUSES = {'REDO_REQUIRED', 'REVISION_REQUIRED'}


def get_configured_timezone(tz_name: str | None = None) -> ZoneInfo | timezone:
    """Resolve the configured application timezone safely."""
    resolved_name = tz_name
    if not resolved_name and has_app_context():
        resolved_name = current_app.config.get('APP_TIMEZONE', 'UTC')
    resolved_name = (resolved_name or 'UTC').strip()
    try:
        return ZoneInfo(resolved_name)
    except (ZoneInfoNotFoundError, KeyError, ValueError):
        return timezone.utc


def get_portal_today(tz_name: str | None = None, reference_dt: datetime | None = None) -> date:
    """Return the current calendar date in the server's configured timezone."""
    tz = get_configured_timezone(tz_name)
    if reference_dt is not None:
        dt = reference_dt
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(tz).date()
    return datetime.now(tz).date()


def to_portal_date(value: datetime | date | str | None, tz_name: str | None = None, fallback_year: int | None = None) -> date | None:
    """Convert a datetime, date, or string into a calendar date in the configured timezone."""
    if value is None:
        return None
    if isinstance(value, datetime):
        tz = get_configured_timezone(tz_name)
        dt = value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
        return dt.astimezone(tz).date()
    if isinstance(value, date):
        return value
    return parse_portal_date(value, fallback_year=fallback_year)


def parse_portal_date(value: str | date | datetime | None, fallback_year: int | None = None) -> date | None:
    """Parse common portal date strings (including yearless fallbacks like '01 Sep')."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if not isinstance(value, str):
        return None

    raw = value.strip()
    if not raw:
        return None

    # Handle ISO datetime strings such as 2026-09-01T00:00:00
    if 'T' in raw:
        try:
            return datetime.fromisoformat(raw.replace('Z', '+00:00')).date()
        except ValueError:
            pass

    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(raw, fmt).date()
        except ValueError:
            continue

    year_to_use = fallback_year or datetime.now(timezone.utc).year
    for fmt in YEARLESS_FORMATS:
        try:
            parsed = datetime.strptime(raw, fmt).date()
            # Avoid Feb 29 failure on non-leap fallback year
            try:
                return parsed.replace(year=year_to_use)
            except ValueError:
                return parsed
        except ValueError:
            continue

    return None


def resolve_internship_date_bounds(internship, assignment=None, tz_name: str | None = None) -> tuple[date, date, int]:
    """
    Resolve `(start_date, end_date, duration_months)` from actual internship records.
    Never mutates database records and supports arbitrary durations (1, 2, 3+ months).
    """
    today = get_portal_today(tz_name=tz_name)
    created_year = internship.created_at.year if (internship and getattr(internship, 'created_at', None)) else today.year

    duration_months = 1
    if internship and getattr(internship, 'plan', None) and getattr(internship.plan, 'duration_months', None):
        duration_months = max(1, int(internship.plan.duration_months))
    elif assignment and getattr(assignment, 'project', None) and getattr(assignment.project, 'duration_months', None):
        duration_months = max(1, int(assignment.project.duration_months))

    start_dt = parse_portal_date(getattr(internship, 'start_date', None), fallback_year=created_year)
    if start_dt is None and assignment and getattr(assignment, 'assigned_at', None):
        start_dt = to_portal_date(assignment.assigned_at, tz_name=tz_name)
    if start_dt is None:
        start_dt = today

    end_dt = parse_portal_date(getattr(internship, 'end_date', None), fallback_year=start_dt.year)
    if end_dt is None and assignment and getattr(assignment, 'deadline', None):
        end_dt = parse_portal_date(assignment.deadline, fallback_year=start_dt.year)
    if end_dt is None or end_dt < start_dt:
        end_dt = start_dt + relativedelta(months=duration_months)

    return start_dt, end_dt, duration_months


def generate_weekly_periods(start_date: date, end_date: date, num_weeks: int | None = None) -> list[dict]:
    """
    Divide `[start_date, end_date]` into consecutive 7-day periods,
    adjusting the final period to the actual internship end date.
    If `num_weeks` is supplied (from assigned project milestones), creates `num_weeks`
    aligned periods with the final period ending on `end_date`.
    """
    if end_date < start_date:
        end_date = start_date

    periods: list[dict] = []

    if num_weeks and num_weeks > 0:
        for idx in range(1, num_weeks + 1):
            p_start = start_date + timedelta(days=(idx - 1) * 7)
            if p_start > end_date:
                p_start = end_date
            if idx == num_weeks and (end_date - p_start).days <= 14:
                p_end = end_date
            else:
                p_end = min(p_start + timedelta(days=7), end_date)
            periods.append({
                'week_number': idx,
                'start_date': p_start,
                'end_date': p_end,
            })
        return periods

    cursor = start_date
    week_num = 1
    while True:
        next_boundary = cursor + timedelta(days=7)
        if next_boundary >= end_date:
            periods.append({
                'week_number': week_num,
                'start_date': cursor,
                'end_date': end_date,
            })
            break
        periods.append({
            'week_number': week_num,
            'start_date': cursor,
            'end_date': next_boundary,
        })
        cursor = next_boundary
        week_num += 1

    return periods


def _clean_milestone_title(raw_title: str, week_number: int) -> str:
    if not raw_title:
        return f'Week {week_number} Assignment'
    title = raw_title.strip()
    for prefix in (f'Week {week_number}:', f'Week {week_number} -'):
        if title.lower().startswith(prefix.lower()):
            stripped = title[len(prefix):].strip()
            if stripped:
                return stripped
    return title


def _classify_countdown_state(days_remaining: int) -> tuple[str, str, str, str]:
    """
    Map integer `days_remaining` to `(countdown_state, countdown_text, badge_label, severity)`.
    """
    if days_remaining > 3:
        return (
            'normal',
            f'{days_remaining} days left',
            f'{days_remaining} Days Remaining',
            'emerald',
        )
    if 2 <= days_remaining <= 3:
        return (
            'approaching',
            f'{days_remaining} days left',
            'Deadline Approaching',
            'warning',
        )
    if days_remaining == 1:
        return (
            'urgent',
            '1 day left',
            'Due Tomorrow',
            'urgent',
        )
    if days_remaining == 0:
        return (
            'due_today',
            'Due Today',
            'Due Today',
            'danger',
        )
    overdue_days = abs(days_remaining)
    day_word = 'day' if overdue_days == 1 else 'days'
    return (
        'overdue',
        f'Overdue ({overdue_days} {day_word})',
        f'{overdue_days} {day_word.capitalize()} Overdue',
        'overdue',
    )


def _format_week_entry(
    week_number: int,
    title: str,
    period_start: date,
    period_end: date,
    today: date,
    milestone=None,
    is_custom_deadline: bool = False,
    allow_calendar_activation: bool = False,
) -> dict:
    """Compute complete status, countdown metrics, and progress for a single week item."""
    latest_submission = milestone.latest_submission if milestone else None
    raw_status = ((milestone.status if milestone else None) or 'LOCKED').upper()
    sub_status = ((latest_submission.status if latest_submission else None) or '').upper()

    is_approved = raw_status in COMPLETED_STATUSES or sub_status in COMPLETED_STATUSES
    is_submitted = (not is_approved) and (raw_status in SUBMITTED_STATUSES or sub_status in SUBMITTED_STATUSES)
    is_revision = (not is_approved) and (not is_submitted) and (raw_status in REVISION_STATUSES)
    is_locked = (milestone is not None and raw_status == 'LOCKED')

    # Date-driven period synchronization:
    # - Upcoming ONLY when the scheduled period starts strictly in the future (today < period_start)
    #   and the milestone has not been explicitly unlocked early by a mentor/admin.
    # - Once today >= period_start (including past deadlines today > period_end), never show Upcoming.
    is_explicitly_unlocked = (
        milestone is not None
        and raw_status in {'AVAILABLE', 'IN_PROGRESS', 'REDO_REQUIRED', 'REVISION_REQUIRED'}
    )
    if today < period_start and not is_explicitly_unlocked:
        is_upcoming = True
        is_active_window = False
    else:
        is_upcoming = False
        is_active_window = not (is_approved or is_submitted)

    days_remaining = (period_end - today).days
    overdue_days = abs(days_remaining) if days_remaining < 0 else 0

    span_days = max(1, (period_end - period_start).days)
    if today <= period_start:
        elapsed_days = 0
        week_time_progress = 0
    elif today >= period_end:
        elapsed_days = span_days
        week_time_progress = 100
    else:
        elapsed_days = (today - period_start).days
        week_time_progress = int(round((elapsed_days / span_days) * 100))

    submitted_at_date = to_portal_date(latest_submission.submitted_at) if (latest_submission and latest_submission.submitted_at) else None
    approved_at_date = to_portal_date(milestone.approved_at) if (milestone and milestone.approved_at) else None

    reminder_kind = None
    reminder_title = None
    reminder_message = None

    if is_approved:
        status_key = 'APPROVED'
        status_label = 'Approved'
        countdown_state = 'approved'
        countdown_text = 'Approved'
        badge_label = 'Completed'
        severity = 'success'
        week_time_progress = 100
    elif is_submitted:
        status_key = 'UNDER_REVIEW' if (raw_status == 'UNDER_REVIEW' or sub_status == 'UNDER_REVIEW') else 'SUBMITTED'
        status_label = 'Under Review' if status_key == 'UNDER_REVIEW' else 'Submitted'
        countdown_state = 'submitted'
        countdown_text = status_label
        badge_label = status_label
        severity = 'info'
        week_time_progress = 100
        reminder_kind = 'awaiting_review'
        reminder_title = f'Week {week_number} Submission Awaiting Mentor Review'
        reminder_message = (
            f'Your submission for Week {week_number} ({title}) has been received and is awaiting mentor evaluation.'
        )
    elif is_upcoming:
        status_key = 'UPCOMING'
        status_label = 'Upcoming'
        countdown_state = 'upcoming'
        starts_in = (period_start - today).days
        if starts_in > 0:
            countdown_text = f'Starts in {starts_in} day{"s" if starts_in != 1 else ""}'
        else:
            countdown_text = 'Upcoming'
        badge_label = 'Upcoming'
        severity = 'neutral'
    else:
        countdown_state, countdown_text, badge_label, severity = _classify_countdown_state(days_remaining)
        if days_remaining < 0:
            status_key = 'OVERDUE'
            status_label = 'Overdue'
        elif is_revision:
            status_key = 'REVISION_REQUIRED'
            status_label = 'Revision Required'
        else:
            status_key = 'IN_PROGRESS'
            status_label = 'In Progress'

        if countdown_state == 'approaching':
            reminder_kind = 'approaching'
            reminder_title = f'Week {week_number} Deadline Approaching'
            reminder_message = (
                f'Week {week_number} ({title}) is due on {period_end.strftime("%d %b %Y")} ({days_remaining} days remaining).'
            )
        elif countdown_state == 'urgent':
            reminder_kind = 'urgent'
            reminder_title = f'Week {week_number} Assignment Due Tomorrow'
            reminder_message = (
                f'Final reminder: Week {week_number} ({title}) is due tomorrow ({period_end.strftime("%d %b %Y")}).'
            )
        elif countdown_state == 'due_today':
            reminder_kind = 'due_today'
            reminder_title = f'Week {week_number} Assignment Due Today'
            reminder_message = (
                f'Week {week_number} ({title}) is due today ({period_end.strftime("%d %b %Y")}). Submit your deliverables before day end.'
            )
        elif countdown_state == 'overdue':
            reminder_kind = 'overdue'
            reminder_title = f'Week {week_number} Assignment Overdue'
            day_word = 'day' if overdue_days == 1 else 'days'
            reminder_message = (
                f'Week {week_number} ({title}) passed its deadline ({period_end.strftime("%d %b %Y")}) and is {overdue_days} {day_word} overdue.'
            )

    total_tasks = milestone.total_tasks_count if milestone else 0
    completed_tasks = milestone.completed_tasks_count if milestone else 0
    if total_tasks > 0:
        task_progress_percent = int(round((completed_tasks / total_tasks) * 100))
    else:
        task_progress_percent = 100 if is_approved else 0

    # Submission, Review & Mentor Evaluation status (strictly distinct from task completion)
    if is_approved:
        submission_state = 'APPROVED'
        submission_status_label = 'Approved'
        review_status_label = 'Approved'
    elif is_revision:
        submission_state = 'REVISION_REQUIRED'
        submission_status_label = 'Revision Required'
        review_status_label = 'Changes Requested'
    elif is_submitted:
        submission_state = 'UNDER_REVIEW' if (raw_status == 'UNDER_REVIEW' or sub_status == 'UNDER_REVIEW') else 'SUBMITTED'
        submission_status_label = 'Under Review' if submission_state == 'UNDER_REVIEW' else 'Submitted'
        review_status_label = 'In Mentor Review' if submission_state == 'UNDER_REVIEW' else 'Pending Review'
    else:
        submission_state = 'NOT_SUBMITTED'
        submission_status_label = 'Not Submitted'
        review_status_label = 'Awaiting Submission'

    mentor_eval_label = None
    if latest_submission is not None:
        evals_rel = getattr(latest_submission, 'evaluations', None)
        latest_eval = None
        if evals_rel is not None and callable(getattr(evals_rel, 'first', None)):
            try:
                latest_eval = evals_rel.first()
            except Exception:
                latest_eval = None
        if latest_eval is not None:
            raw_res = getattr(latest_eval, 'result', None) or getattr(latest_eval, 'action', None) or 'Evaluated'
            res_text = str(raw_res).replace('_', ' ').title()
            score_val = getattr(latest_eval, 'total_score', None)
            mentor_eval_label = f"{res_text} ({score_val}/100)" if score_val else res_text
        elif getattr(latest_submission, 'reviewed_at', None):
            rev_dt = to_portal_date(latest_submission.reviewed_at)
            mentor_eval_label = f"Reviewed {rev_dt.strftime('%d %b %Y')}" if rev_dt else 'Reviewed'
        elif getattr(latest_submission, 'review_feedback', None):
            mentor_eval_label = 'Feedback Available'
    elif is_approved and approved_at_date is not None:
        mentor_eval_label = f"Approved {approved_at_date.strftime('%d %b %Y')}"

    # Single non-duplicating header schedule badge
    if is_approved:
        header_badge_label = 'Completed'
    elif is_submitted:
        header_badge_label = 'Evaluating' if submission_state == 'UNDER_REVIEW' else 'In Review'
    elif is_upcoming:
        header_badge_label = 'Upcoming'
    elif countdown_state == 'due_today':
        header_badge_label = 'Due Today'
    elif countdown_state in ('approaching', 'urgent'):
        header_badge_label = 'Approaching'
    elif status_key == 'OVERDUE':
        header_badge_label = 'Overdue'
    elif is_revision:
        header_badge_label = 'Action Needed'
    else:
        header_badge_label = 'In Progress'

    return {
        'week_number': week_number,
        'milestone_id': milestone.id if milestone else None,
        'milestone': milestone,
        'latest_submission': latest_submission,
        'title': title,
        'start_date': period_start,
        'deadline_date': period_end,
        'start_date_str': period_start.strftime('%d %b %Y'),
        'deadline_date_str': period_end.strftime('%d %b %Y'),
        'is_custom_deadline': is_custom_deadline,
        'is_locked': is_locked,
        'days_remaining': days_remaining,
        'overdue_days': overdue_days,
        'span_days': span_days,
        'elapsed_days': elapsed_days,
        'week_time_progress': week_time_progress,
        'task_progress_percent': task_progress_percent,
        'status_key': status_key,
        'status_label': status_label,
        'header_badge_label': header_badge_label,
        'submission_state': submission_state,
        'submission_status_label': submission_status_label,
        'review_status_label': review_status_label,
        'mentor_eval_label': mentor_eval_label,
        'countdown_state': countdown_state,
        'countdown_text': countdown_text,
        'badge_label': badge_label,
        'severity': severity,
        'is_approved': is_approved,
        'is_submitted': is_submitted,
        'is_revision': is_revision,
        'is_upcoming': is_upcoming,
        'is_overdue': status_key == 'OVERDUE',
        'is_active_window': is_active_window,
        'submitted_at_str': submitted_at_date.strftime('%d %b %Y') if submitted_at_date else None,
        'approved_at_str': approved_at_date.strftime('%d %b %Y') if approved_at_date else None,
        'reminder_kind': reminder_kind,
        'reminder_title': reminder_title,
        'reminder_message': reminder_message,
        'completed_tasks_count': completed_tasks,
        'total_tasks_count': total_tasks,
    }


def build_student_deadline_context(
    student,
    internship,
    assignment=None,
    milestones=None,
    today: date | None = None,
    tz_name: str | None = None,
) -> dict | None:
    """
    Build the server-calculated weekly deadline countdown and internship timeline context
    for an authenticated student. Validates student ownership of internship/assignment.
    """
    if not student or not internship:
        return None

    if internship.student_id != student.id:
        raise PermissionError('Unauthorized access to internship timeline.')

    if assignment is not None and assignment.internship_id != internship.id:
        raise PermissionError('Unauthorized access to assignment timeline.')

    resolved_today = today or get_portal_today(tz_name=tz_name)
    start_dt, end_dt, duration_months = resolve_internship_date_bounds(
        internship, assignment=assignment, tz_name=tz_name
    )

    milestone_list = list(milestones) if milestones is not None else (
        assignment.weekly_milestones.all() if assignment else []
    )

    # Deduplicate milestones defensively by week_number, preserving lowest id/existing order
    dedup_milestones: dict[int, object] = {}
    for m in sorted(milestone_list, key=lambda item: (item.week_number, item.id or 0)):
        if m.week_number not in dedup_milestones:
            dedup_milestones[m.week_number] = m

    ordered_milestones = [dedup_milestones[k] for k in sorted(dedup_milestones.keys())]
    num_weeks = len(ordered_milestones) if ordered_milestones else None
    periods = generate_weekly_periods(start_dt, end_dt, num_weeks=num_weeks)

    # Map each milestone/period into unified timeline items.
    # For chained weeks without custom due_at:
    # - Week 1 starts at internship start_date (unless started_at explicitly overridden).
    # - If a custom due_at was set by admin/mentor on week w, use it.
    timeline_weeks: list[dict] = []
    milestone_deadlines: dict[int, dict] = {}

    # Track whether sequential milestone unlocking or date-driven unlocking applies:
    # If all prior weeks before a calendar-active period are approved/completed, allow calendar activation.
    for period in periods:
        w_num = period['week_number']
        m = dedup_milestones.get(w_num)
        auto_start = period['start_date']
        auto_end = period['end_date']

        custom_deadline = False
        w_start = auto_start
        w_end = auto_end

        if m is not None:
            if getattr(m, 'due_at', None):
                custom_end = to_portal_date(m.due_at, tz_name=tz_name)
                if custom_end is not None:
                    w_end = custom_end
                    custom_deadline = True
            if getattr(m, 'started_at', None):
                custom_start = to_portal_date(m.started_at, tz_name=tz_name)
                if custom_start is not None:
                    w_start = custom_start

        prior_weeks_completed = all(item['is_approved'] for item in timeline_weeks)
        raw_title = m.title if m is not None else f'Week {w_num} Period'
        clean_title = _clean_milestone_title(raw_title, w_num)

        entry = _format_week_entry(
            week_number=w_num,
            title=clean_title,
            period_start=w_start,
            period_end=w_end,
            today=resolved_today,
            milestone=m,
            is_custom_deadline=custom_deadline,
            allow_calendar_activation=prior_weeks_completed,
        )
        timeline_weeks.append(entry)
        if m is not None and getattr(m, 'id', None) is not None:
            milestone_deadlines[m.id] = entry

    # Select the single most prominent active week for the hero countdown card:
    # 1. Active unlocked milestone (OVERDUE, REVISION_REQUIRED, IN_PROGRESS, SUBMITTED, UNDER_REVIEW)
    # 2. First calendar-active week
    # 3. Last week if all approved/completed, else first upcoming week
    active_week = None
    for w in timeline_weeks:
        m = w['milestone']
        if m is not None and (m.status or '').upper() in {
            'AVAILABLE', 'IN_PROGRESS', 'REDO_REQUIRED', 'REVISION_REQUIRED', 'SUBMITTED', 'UNDER_REVIEW'
        }:
            active_week = w
            break

    if active_week is None:
        # Pure calendar timeline (no unlocked milestone): prefer period covering today [start_date, deadline_date)
        for w in timeline_weeks:
            if w['start_date'] <= resolved_today < w['deadline_date'] and not w['is_approved']:
                active_week = w
                break
        if active_week is None:
            for w in timeline_weeks:
                if not w['is_upcoming'] and not w['is_approved']:
                    active_week = w
                    break

    if active_week is None and timeline_weeks:
        if all(w['is_approved'] for w in timeline_weeks):
            active_week = timeline_weeks[-1]
        else:
            active_week = timeline_weeks[0]

    # Overall internship calendar progress
    total_days = max(1, (end_dt - start_dt).days)
    if resolved_today <= start_dt:
        elapsed_total_days = 0
        timeline_progress_percent = 0
    elif resolved_today >= end_dt:
        elapsed_total_days = total_days
        timeline_progress_percent = 100
    else:
        elapsed_total_days = (resolved_today - start_dt).days
        timeline_progress_percent = int(round((elapsed_total_days / total_days) * 100))

    completed_weeks_count = sum(1 for w in timeline_weeks if w['is_approved'])
    total_weeks_count = len(timeline_weeks)
    if assignment is not None and getattr(assignment, 'progress_percent', None) is not None:
        overall_progress_percent = int(assignment.progress_percent)
    elif total_weeks_count > 0:
        overall_progress_percent = int(round((completed_weeks_count / total_weeks_count) * 100))
    else:
        overall_progress_percent = 0

    return {
        'today': resolved_today,
        'today_str': resolved_today.strftime('%d %b %Y'),
        'start_date': start_dt,
        'end_date': end_dt,
        'start_date_str': start_dt.strftime('%d %b %Y'),
        'end_date_str': end_dt.strftime('%d %b %Y'),
        'duration_months': duration_months,
        'total_weeks': total_weeks_count,
        'completed_weeks_count': completed_weeks_count,
        'timeline_progress_percent': timeline_progress_percent,
        'overall_progress_percent': overall_progress_percent,
        'active_week': active_week,
        'timeline_weeks': timeline_weeks,
        'milestone_deadlines': milestone_deadlines,
    }


def sync_deadline_notifications(user, deadline_ctx: dict | None) -> int:
    """
    Persist deduplicated dashboard reminder notifications for the active weekly deadline.
    Returns count of newly created notifications (0 if already recorded or not needed).
    """
    if not user or not deadline_ctx:
        return 0

    active_week = deadline_ctx.get('active_week')
    if not active_week or not active_week.get('reminder_kind'):
        return 0

    title = active_week.get('reminder_title')
    message = active_week.get('reminder_message')
    kind = active_week.get('reminder_kind')
    if not title or not message:
        return 0

    milestone_id = active_week.get('milestone_id')
    if milestone_id:
        link = url_for('student.week_detail', milestone_id=milestone_id) if has_request_context() else f'/week/{milestone_id}'
    else:
        link = (url_for('student.dashboard') if has_request_context() else '/dashboard') + '#weekly-deadline-countdown'

    notif_type_map = {
        'approaching': 'WARNING',
        'urgent': 'WARNING',
        'due_today': 'ACTION_REQUIRED',
        'overdue': 'ACTION_REQUIRED',
        'awaiting_review': 'INFO',
    }
    notif_type = notif_type_map.get(kind, 'INFO')

    # Deduplicate per user + reminder title + link so dashboard refreshes never spam alerts
    existing = Notification.query.filter_by(
        user_id=user.id,
        title=title,
        link=link,
    ).first()

    if existing:
        # Keep overdue day count message fresh in place without creating duplicates
        if kind == 'overdue' and existing.message != message:
            existing.message = message
            db.session.commit()
        return 0

    notif = Notification(
        user_id=user.id,
        title=title,
        message=message,
        type=notif_type,
        link=link,
        is_read=False,
    )
    db.session.add(notif)
    db.session.commit()
    return 1
