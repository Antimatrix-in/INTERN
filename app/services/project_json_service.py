import hashlib
import json
import logging
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from app.extensions import db
from app.models import AuditLog, Project, ProjectTask, ProjectWeek, TaskImportHistory, User
from app.services.domain_service import DomainService

logger = logging.getLogger('anti_matrix.project_json')

SCHEMA_VERSION = '1.0'
MAX_JSON_BYTES = 5 * 1024 * 1024  # 5 MB
MAX_PROJECTS_PER_IMPORT = 50
ALLOWED_DIFFICULTIES = {
    'beginner', 'intermediate', 'advanced', 'easy', 'medium', 'hard',
    'easy to medium', 'medium to advanced',
}


def get_1_month_template_dict() -> Dict[str, Any]:
    """Canonical downloadable 1-Month (4 Weekly Milestones) JSON template (weights sum = 100)."""
    return {
        "schema_version": SCHEMA_VERSION,
        "duration_months": 1,
        "projects": [
            {
                "project_code": "AM-AIML-1M-001",
                "title": "Customer Churn Prediction",
                "domain": "AI/ML",
                "difficulty": "Intermediate",
                "duration_months": 1,
                "description": "Develop a machine learning model to predict customer churn.",
                "problem_statement": "Identify customers who are likely to discontinue a service.",
                "objectives": [
                    "Analyze customer data",
                    "Train a classification model",
                    "Evaluate model performance",
                ],
                "technology_stack": [
                    "Python",
                    "Pandas",
                    "Scikit-learn",
                ],
                "prerequisites": [
                    "Basic Python",
                    "Machine learning fundamentals",
                ],
                "expected_deliverables": [
                    "Source code repository",
                    "Model evaluation report",
                    "Demo video",
                ],
                "milestones": [
                    {
                        "milestone_number": 1,
                        "title": "Data Exploration and Cleaning",
                        "description": "Load and preprocess the customer dataset.",
                        "start_week": 1,
                        "end_week": 1,
                        "weight": 25,
                        "tasks": [
                            {
                                "task_code": "T1",
                                "title": "Dataset Inspection",
                                "description": "Inspect missing values, schema, and summary statistics.",
                                "estimated_hours": 6,
                                "deliverables": ["EDA notebook"],
                            },
                            {
                                "task_code": "T2",
                                "title": "Feature Preprocessing Pipeline",
                                "description": "Handle nulls, encode categorical features, and export clean dataset.",
                                "estimated_hours": 6,
                                "deliverables": ["Clean dataset script"],
                            },
                        ],
                    },
                    {
                        "milestone_number": 2,
                        "title": "Feature Engineering and Baseline Model",
                        "description": "Engineer behavioral features and train a baseline churn classifier.",
                        "start_week": 2,
                        "end_week": 2,
                        "weight": 25,
                        "tasks": [
                            {
                                "task_code": "T3",
                                "title": "Feature Engineering",
                                "description": "Create tenure, usage trend, and billing ratio features.",
                                "estimated_hours": 6,
                                "deliverables": ["Feature pipeline module"],
                            },
                            {
                                "task_code": "T4",
                                "title": "Train Baseline Classifier",
                                "description": "Train logistic regression baseline and log ROC-AUC metrics.",
                                "estimated_hours": 6,
                                "deliverables": ["Baseline metrics report"],
                            },
                        ],
                    },
                    {
                        "milestone_number": 3,
                        "title": "Model Tuning and Explainability",
                        "description": "Compare ensemble models, tune hyperparameters, and extract feature importance.",
                        "start_week": 3,
                        "end_week": 3,
                        "weight": 25,
                        "tasks": [
                            {
                                "task_code": "T5",
                                "title": "Ensemble Tuning and Cross-Validation",
                                "description": "Tune Random Forest / Gradient Boosting models using stratified CV.",
                                "estimated_hours": 8,
                                "deliverables": ["Trained model artifact", "Model comparison report"],
                            }
                        ],
                    },
                    {
                        "milestone_number": 4,
                        "title": "Inference API and Final Demo",
                        "description": "Serve predictions behind a REST endpoint and package final documentation.",
                        "start_week": 4,
                        "end_week": 4,
                        "weight": 25,
                        "tasks": [
                            {
                                "task_code": "T6",
                                "title": "Prediction Endpoint and Documentation",
                                "description": "Build prediction endpoint, README, and record end-to-end demo video.",
                                "estimated_hours": 8,
                                "deliverables": ["Source code repository", "Demo video"],
                            }
                        ],
                    },
                ],
            }
        ],
    }


def get_3_month_template_dict() -> Dict[str, Any]:
    """Canonical downloadable 3-Month (12 Weekly Milestones) JSON template (weights sum = 100)."""
    milestone_specs = [
        (1, "Requirement Analysis and System Architecture", "Finalize system requirements and architecture.", 9),
        (2, "Database Schema and Core Domain Modeling", "Design normalized relational models and migrations.", 9),
        (3, "Authentication and RBAC Foundation", "Implement authentication and role-based permissions.", 9),
        (4, "Core Tenant and Organization Services", "Build organization workspace and user provisioning APIs.", 9),
        (5, "Workflow Engine State Machine", "Implement configurable workflow states and transition guards.", 8),
        (6, "Approval Queue and Rule Evaluation", "Develop rule validation and multi-stage approval flows.", 8),
        (7, "Notification and Audit Logging Pipeline", "Build transactional audit logs and email/in-app alerts.", 8),
        (8, "Analytics and Reporting APIs", "Expose paginated operational metrics and export endpoints.", 8),
        (9, "Frontend Dashboard Integration", "Integrate interactive admin and user dashboard views.", 8),
        (10, "Automated Integration and Security Testing", "Write unit and integration tests for workflows and RBAC.", 8),
        (11, "Performance Optimization and Deployment Setup", "Optimize queries, configure production WSGI/Docker setup.", 8),
        (12, "Final Documentation and Demo Walkthrough", "Complete technical docs, runbooks, and final demo.", 8),
    ]
    milestones = []
    for num, title, desc, weight in milestone_specs:
        task_num = num
        milestones.append({
            "milestone_number": num,
            "title": title,
            "description": desc,
            "start_week": num,
            "end_week": num,
            "weight": weight,
            "tasks": [
                {
                    "task_code": f"T{task_num}",
                    "title": f"{title} Implementation",
                    "description": f"Execute Week {num} deliverables for {title.lower()}.",
                    "estimated_hours": 10,
                    "deliverables": [f"Week {num} implementation PR", f"Week {num} verification notes"],
                }
            ],
        })

    return {
        "schema_version": SCHEMA_VERSION,
        "duration_months": 3,
        "projects": [
            {
                "project_code": "AM-WEB-3M-001",
                "title": "Enterprise SaaS Workflow Platform",
                "domain": "Web Development",
                "difficulty": "Advanced",
                "duration_months": 3,
                "description": "Design and build a multi-tenant workflow management platform.",
                "problem_statement": "Organizations need a scalable portal to manage approvals, tasks, and reporting.",
                "objectives": [
                    "Design scalable architecture",
                    "Implement role-based access control",
                    "Build dashboard and reporting modules",
                ],
                "technology_stack": [
                    "Python",
                    "Flask",
                    "PostgreSQL",
                    "React",
                ],
                "prerequisites": [
                    "REST APIs",
                    "SQL databases",
                    "Frontend fundamentals",
                ],
                "expected_deliverables": [
                    "Production-ready application",
                    "API documentation",
                    "Automated tests",
                    "Demo video",
                ],
                "milestones": milestones,
            }
        ],
    }


def render_template_json(duration_months: int) -> str:
    payload = get_3_month_template_dict() if int(duration_months) == 3 else get_1_month_template_dict()
    return json.dumps(payload, indent=2)


class ProjectJsonService:
    """
    Validates, previews, and transactionally imports schema_version 1.0 project JSON payloads
    supporting single-project and multi-project imports without mutating DB during preview.
    """

    @staticmethod
    def is_canonical_v1_payload(data: Any) -> bool:
        if not isinstance(data, dict):
            return False
        return 'schema_version' in data or ('projects' in data and isinstance(data.get('projects'), list))

    @staticmethod
    def _coerce_duration_months(raw_val: Any) -> Optional[int]:
        if raw_val is None or raw_val == '':
            return None
        if isinstance(raw_val, bool):
            return None
        if isinstance(raw_val, int):
            return raw_val if raw_val in (1, 3) else None
        s = str(raw_val).strip().lower()
        if s in ('1', '1 month', '1 months', '1m'):
            return 1
        if s in ('3', '3 month', '3 months', '3m'):
            return 3
        return None

    @staticmethod
    def _compute_content_hash(item: Dict[str, Any]) -> str:
        """Compute deterministic SHA-256 hash of a normalized project definition for identical vs changed diffing."""
        canonical_obj = {
            'project_code': item['project_code'],
            'title': item['title'],
            'canonical_domain': item['canonical_domain'],
            'difficulty': item['difficulty'],
            'duration_months': item['duration_months'],
            'description': item['description'],
            'problem_statement': item['problem_statement'],
            'objectives': item['objectives'],
            'technology_stack': item['technology_stack'],
            'prerequisites': item['prerequisites'],
            'expected_deliverables': item['expected_deliverables'],
            'weeks': [
                {
                    'week_number': w['week_number'],
                    'start_week': w.get('start_week'),
                    'end_week': w.get('end_week'),
                    'weight': w.get('weight'),
                    'title': w['title'],
                    'description': w['description'],
                    'tasks': [
                        {
                            'task_code': t.get('task_code'),
                            'title': t['title'],
                            'description': t.get('description', ''),
                            'estimated_hours': t.get('estimated_hours'),
                            'deliverables': t.get('deliverables', []),
                        }
                        for t in w.get('tasks', [])
                    ],
                }
                for w in item.get('weeks', [])
            ],
        }
        return hashlib.sha256(json.dumps(canonical_obj, sort_keys=True).encode('utf-8')).hexdigest()

    @staticmethod
    def _compute_existing_project_hash(proj: Project) -> str:
        if getattr(proj, 'content_hash', None):
            return proj.content_hash
        weeks = []
        for pw in proj.project_weeks.order_by(ProjectWeek.week_number.asc()).all():
            weeks.append({
                'week_number': pw.week_number,
                'start_week': pw.start_week,
                'end_week': pw.end_week,
                'weight': pw.weight,
                'title': pw.title,
                'description': pw.description or '',
                'tasks': [
                    {
                        'task_code': pt.task_code,
                        'title': pt.title,
                        'description': pt.description or '',
                        'estimated_hours': pt.estimated_hours,
                        'deliverables': pt.deliverables,
                    }
                    for pt in pw.tasks.order_by(ProjectTask.order_num.asc(), ProjectTask.id.asc()).all()
                ],
            })
        canonical_obj = {
            'project_code': proj.project_code,
            'title': proj.title,
            'canonical_domain': proj.effective_canonical_domain,
            'difficulty': proj.difficulty,
            'duration_months': proj.duration_months,
            'description': proj.description or '',
            'problem_statement': proj.problem_statement or '',
            'objectives': proj.objectives,
            'technology_stack': proj.tech_stack,
            'prerequisites': proj.prerequisites,
            'expected_deliverables': proj.expected_deliverables,
            'weeks': weeks,
        }
        return hashlib.sha256(json.dumps(canonical_obj, sort_keys=True).encode('utf-8')).hexdigest()

    @classmethod
    def validate_v1_payload(
        cls,
        raw_content: str,
        selected_duration: Optional[Any] = None,
        filename: str = 'projects.json',
    ) -> Dict[str, Any]:
        """
        Pure read-only validation and preview builder. Never writes to the database.
        Returns a structured dictionary usable by both API endpoints and TaskImportService.
        """
        result: Dict[str, Any] = {
            'success': False,
            'valid': False,
            'schema_version': SCHEMA_VERSION,
            'filename': filename,
            'duration_months': cls._coerce_duration_months(selected_duration),
            'duration_label': '',
            'errors': [],
            'error_details': [],
            'warnings': [],
            'total_projects': 0,
            'valid_count': 0,
            'duplicate_count': 0,
            'identical_count': 0,
            'conflicting_count': 0,
            'invalid_count': 0,
            'total_milestones': 0,
            'total_tasks': 0,
            'domain_counts': {code: 0 for code in DomainService.CANONICAL_CODES},
            'domain_breakdown': [],
            'projects': [],
            'parsed_projects': [],
        }

        if raw_content is None or not str(raw_content).strip():
            result['errors'].append('Uploaded JSON file is empty.')
            result['error_details'].append({'project_code': 'FILE', 'field': 'file', 'reason': 'Uploaded JSON file is empty.'})
            return result

        if len(raw_content.encode('utf-8')) > MAX_JSON_BYTES:
            result['errors'].append('JSON file exceeds maximum allowed size of 5 MB.')
            result['error_details'].append({'project_code': 'FILE', 'field': 'size', 'reason': 'JSON file exceeds 5 MB limit.'})
            return result

        try:
            data = json.loads(raw_content)
        except json.JSONDecodeError as je:
            msg = f'Invalid JSON syntax at line {je.lineno}, column {je.colno}: {je.msg}.'
            result['errors'].append(msg)
            result['error_details'].append({'project_code': 'FILE', 'field': 'json', 'reason': msg})
            return result

        if not isinstance(data, dict):
            result['errors'].append('Root JSON structure must be an object.')
            return result

        schema_ver = str(data.get('schema_version') or '').strip()
        if schema_ver != SCHEMA_VERSION:
            msg = f"Unsupported or missing 'schema_version'. Expected '{SCHEMA_VERSION}', got '{schema_ver or 'None'}'."
            result['errors'].append(msg)
            result['error_details'].append({'project_code': 'FILE', 'field': 'schema_version', 'reason': msg})
            return result

        selected_dur_int = cls._coerce_duration_months(selected_duration)
        top_dur_int = cls._coerce_duration_months(data.get('duration_months'))
        if data.get('duration_months') is not None and top_dur_int is None:
            msg = "Top-level 'duration_months' must be strictly 1 or 3."
            result['errors'].append(msg)
            result['error_details'].append({'project_code': 'FILE', 'field': 'duration_months', 'reason': msg})
            return result

        if selected_dur_int and top_dur_int and top_dur_int != selected_dur_int:
            msg = f"Duration mismatch: Selected '{selected_dur_int} Month' upload track, but JSON specifies 'duration_months': {top_dur_int}."
            result['errors'].append(msg)
            result['error_details'].append({'project_code': 'FILE', 'field': 'duration_months', 'reason': msg})
            return result

        effective_file_dur = top_dur_int or selected_dur_int
        if effective_file_dur:
            result['duration_months'] = effective_file_dur
            result['duration_label'] = f"{effective_file_dur} Month{'s' if effective_file_dur > 1 else ''}"

        raw_projects = data.get('projects')
        if not isinstance(raw_projects, list) or len(raw_projects) == 0:
            result['errors'].append("JSON must include a non-empty 'projects' array.")
            return result

        if len(raw_projects) > MAX_PROJECTS_PER_IMPORT:
            result['errors'].append(f"Batch limit exceeded: at most {MAX_PROJECTS_PER_IMPORT} projects per JSON upload.")
            return result

        seen_codes_in_file: Dict[str, int] = {}
        result['total_projects'] = len(raw_projects)

        for p_idx, proj in enumerate(raw_projects, 1):
            p_errors: List[str] = []
            if not isinstance(proj, dict):
                result['invalid_count'] += 1
                result['projects'].append({
                    'index': p_idx,
                    'project_code': f'PROJECT-{p_idx}',
                    'title': 'Invalid Entry',
                    'status': 'invalid',
                    'is_duplicate': False,
                    'errors': [f'Project #{p_idx} must be a JSON object.'],
                    'milestones_count': 0,
                    'tasks_count': 0,
                    'weeks': [],
                })
                result['errors'].append(f'Project #{p_idx} must be a JSON object.')
                continue

            raw_code = str(proj.get('project_code') or proj.get('problem_id') or '').strip().upper()
            title = str(proj.get('title') or proj.get('project_title') or '').strip()
            domain = str(proj.get('domain') or '').strip()
            canonical_domain = DomainService.normalize_domain(domain)
            difficulty = str(proj.get('difficulty') or proj.get('level') or '').strip()
            description = str(proj.get('description') or '').strip()
            problem_statement = str(proj.get('problem_statement') or '').strip()

            p_dur_int = cls._coerce_duration_months(proj.get('duration_months'))
            expected_dur = selected_dur_int or top_dur_int or p_dur_int

            def _add_p_err(field_name: str, msg: str):
                p_errors.append(msg)
                result['error_details'].append({
                    'project_code': raw_code or f'PROJECT-{p_idx}',
                    'field': field_name,
                    'reason': msg,
                })

            if not raw_code:
                _add_p_err('project_code', f'Project #{p_idx}: missing project_code.')
            elif raw_code in seen_codes_in_file:
                _add_p_err('project_code', f"Duplicate project_code '{raw_code}' inside uploaded JSON file (first appeared at project #{seen_codes_in_file[raw_code]}).")
            else:
                seen_codes_in_file[raw_code] = p_idx

            if not title:
                _add_p_err('title', f'Project {raw_code or p_idx}: title is required.')
            if not domain:
                _add_p_err('domain', f'Project {raw_code or p_idx}: domain is required.')
            elif not canonical_domain:
                _add_p_err(
                    'domain',
                    f"Project {raw_code or p_idx}: unsupported domain '{domain}'. Allowed canonical domains: AI & ML (AIML), Full Stack Development (FULLSTACK), App Development (APPDEV), Data Analytics (DATA_ANALYTICS)."
                )
            if not difficulty or difficulty.lower() not in ALLOWED_DIFFICULTIES:
                _add_p_err('difficulty', f"Project {raw_code or p_idx}: difficulty must be one of Beginner, Intermediate, Advanced.")
            if not description:
                _add_p_err('description', f'Project {raw_code or p_idx}: description is required.')
            if not problem_statement:
                _add_p_err('problem_statement', f'Project {raw_code or p_idx}: problem_statement is required.')

            if p_dur_int is None:
                _add_p_err('duration_months', f"Project {raw_code or p_idx}: 'duration_months' must be 1 or 3.")
            elif top_dur_int and p_dur_int != top_dur_int:
                _add_p_err('duration_months', f"Project {raw_code or p_idx}: project duration_months ({p_dur_int}) does not match file duration_months ({top_dur_int}).")
            elif selected_dur_int and p_dur_int != selected_dur_int:
                _add_p_err('duration_months', f"Project {raw_code or p_idx}: project duration_months ({p_dur_int}) does not match selected {selected_dur_int}-Month track.")

            # Validate string lists
            def _validate_str_list(field_name: str, val: Any, required: bool = True) -> List[str]:
                if not isinstance(val, list):
                    if required:
                        p_errors.append(f"Project {raw_code or p_idx}: '{field_name}' must be an array of strings.")
                    return []
                cleaned = [str(item).strip() for item in val if str(item).strip()]
                if required and not cleaned:
                    p_errors.append(f"Project {raw_code or p_idx}: '{field_name}' must contain at least one item.")
                return cleaned

            objectives = _validate_str_list('objectives', proj.get('objectives'), required=True)
            tech_stack = _validate_str_list('technology_stack', proj.get('technology_stack'), required=True)
            prerequisites = _validate_str_list('prerequisites', proj.get('prerequisites'), required=False)
            expected_deliverables = _validate_str_list('expected_deliverables', proj.get('expected_deliverables'), required=True)

            # Milestones validation
            raw_milestones = proj.get('milestones')
            normalized_weeks: List[Dict[str, Any]] = []
            seen_milestone_nums = set()
            seen_task_codes = set()
            covered_weeks: List[int] = []
            weight_total = 0.0
            proj_tasks_count = 0

            if not isinstance(raw_milestones, list) or len(raw_milestones) == 0:
                p_errors.append(f"Project {raw_code or p_idx}: 'milestones' must be a non-empty array.")
            else:
                expected_total_weeks = 4 if (p_dur_int or expected_dur or 1) == 1 else 12
                sorted_milestones = sorted(
                    enumerate(raw_milestones, 1),
                    key=lambda item: item[1].get('milestone_number', item[0]) if isinstance(item[1], dict) else item[0],
                )
                for m_pos, (orig_idx, m) in enumerate(sorted_milestones, 1):
                    if not isinstance(m, dict):
                        p_errors.append(f"Project {raw_code or p_idx}: milestone #{orig_idx} must be an object.")
                        continue
                    m_num = m.get('milestone_number')
                    m_title = str(m.get('title') or '').strip()
                    m_desc = str(m.get('description') or '').strip()
                    s_week = m.get('start_week')
                    e_week = m.get('end_week')
                    m_weight = m.get('weight')

                    if not isinstance(m_num, int) or m_num < 1:
                        p_errors.append(f"Project {raw_code or p_idx}: milestone #{orig_idx} requires positive integer 'milestone_number'.")
                    elif m_num in seen_milestone_nums:
                        p_errors.append(f"Project {raw_code or p_idx}: duplicate milestone_number {m_num}.")
                    else:
                        seen_milestone_nums.add(m_num)

                    if not m_title:
                        p_errors.append(f"Project {raw_code or p_idx}: milestone {m_num or orig_idx} requires 'title'.")
                    if not m_desc:
                        p_errors.append(f"Project {raw_code or p_idx}: milestone {m_num or orig_idx} requires 'description'.")

                    if not isinstance(s_week, int) or not isinstance(e_week, int) or s_week < 1 or e_week < s_week or e_week > expected_total_weeks:
                        p_errors.append(
                            f"Project {raw_code or p_idx}: milestone {m_num or orig_idx} start_week/end_week ({s_week}..{e_week}) "
                            f"must be valid integers within 1..{expected_total_weeks}."
                        )
                    else:
                        covered_weeks.extend(range(s_week, e_week + 1))

                    if not isinstance(m_weight, (int, float)) or isinstance(m_weight, bool) or m_weight <= 0:
                        p_errors.append(f"Project {raw_code or p_idx}: milestone {m_num or orig_idx} 'weight' must be > 0.")
                    else:
                        weight_total += float(m_weight)

                    raw_tasks = m.get('tasks')
                    parsed_tasks: List[Dict[str, Any]] = []
                    if not isinstance(raw_tasks, list) or len(raw_tasks) == 0:
                        p_errors.append(f"Project {raw_code or p_idx}: milestone {m_num or orig_idx} must contain at least one task.")
                    else:
                        for t_pos, t in enumerate(raw_tasks, 1):
                            if not isinstance(t, dict):
                                p_errors.append(f"Project {raw_code or p_idx}: milestone {m_num or orig_idx} task #{t_pos} must be an object.")
                                continue
                            t_code = str(t.get('task_code') or '').strip().upper()
                            t_title = str(t.get('title') or '').strip()
                            t_desc = str(t.get('description') or '').strip()
                            t_hours = t.get('estimated_hours')
                            t_deliv = t.get('deliverables')

                            if not t_code:
                                p_errors.append(f"Project {raw_code or p_idx}: milestone {m_num or orig_idx} task #{t_pos} requires 'task_code'.")
                            elif t_code in seen_task_codes:
                                p_errors.append(f"Project {raw_code or p_idx}: duplicate task_code '{t_code}'.")
                            else:
                                seen_task_codes.add(t_code)

                            if not t_title:
                                p_errors.append(f"Project {raw_code or p_idx}: task '{t_code or t_pos}' requires 'title'.")
                            if not t_desc:
                                p_errors.append(f"Project {raw_code or p_idx}: task '{t_code or t_pos}' requires 'description'.")
                            if not isinstance(t_hours, (int, float)) or isinstance(t_hours, bool) or t_hours <= 0:
                                p_errors.append(f"Project {raw_code or p_idx}: task '{t_code or t_pos}' 'estimated_hours' must be > 0.")
                            if not isinstance(t_deliv, list) or not [str(d).strip() for d in t_deliv if str(d).strip()]:
                                p_errors.append(f"Project {raw_code or p_idx}: task '{t_code or t_pos}' requires non-empty 'deliverables' list.")
                                cleaned_deliv = []
                            else:
                                cleaned_deliv = [str(d).strip() for d in t_deliv if str(d).strip()]

                            parsed_tasks.append({
                                'task_code': t_code,
                                'title': t_title,
                                'description': t_desc,
                                'estimated_hours': float(t_hours) if isinstance(t_hours, (int, float)) else 4.0,
                                'deliverables': cleaned_deliv,
                                'priority': str(t.get('priority') or 'Medium').strip(),
                                'order_num': t_pos,
                            })
                            proj_tasks_count += 1

                    # Normalize milestone into weekly ProjectWeek slots (preserve start_week..end_week)
                    if isinstance(s_week, int) and isinstance(e_week, int) and 1 <= s_week <= e_week:
                        span = list(range(s_week, e_week + 1))
                        # Distribute milestone tasks evenly across span weeks if a milestone covers multiple weeks
                        tasks_by_w = {w_n: [] for w_n in span}
                        for t_idx, t_obj in enumerate(parsed_tasks):
                            target_w = span[t_idx % len(span)]
                            tasks_by_w[target_w].append(t_obj)
                        for w_n in span:
                            normalized_weeks.append({
                                'week_number': w_n,
                                'start_week': s_week,
                                'end_week': e_week,
                                'weight': int(round(m_weight)) if isinstance(m_weight, (int, float)) else None,
                                'title': m_title if len(span) == 1 else f"{m_title} (Week {w_n})",
                                'description': m_desc,
                                'goal': m_desc,
                                'objective': m_desc,
                                'instructions': f"Complete milestone {m_num} ({m_title}) deliverables.",
                                'completion_percentage': f"{int(round(weight_total))}%" if weight_total else "25%",
                                'deliverables_json': json.dumps([d for t_o in tasks_by_w[w_n] for d in t_o['deliverables']]),
                                'tasks': tasks_by_w[w_n],
                            })

                # Milestone numbering sequential & continuous check
                if seen_milestone_nums:
                    expected_nums = set(range(1, len(raw_milestones) + 1))
                    if seen_milestone_nums != expected_nums:
                        p_errors.append(
                            f"Project {raw_code or p_idx}: milestone_number values must be sequential 1..{len(raw_milestones)} without gaps."
                        )

                # Weight sum check == 100
                if abs(weight_total - 100.0) > 0.01:
                    p_errors.append(
                        f"Project {raw_code or p_idx}: total milestone weights must equal 100 (currently {weight_total:g})."
                    )

                # Exact duration structure check
                if p_dur_int == 1:
                    if len(raw_milestones) != 4:
                        p_errors.append(f"Project {raw_code or p_idx}: 1-Month project must have exactly 4 weekly milestones (found {len(raw_milestones)}).")
                    elif sorted(covered_weeks) != [1, 2, 3, 4]:
                        p_errors.append(f"Project {raw_code or p_idx}: 1-Month project milestones must cover weeks 1 through 4 without gaps or overlaps.")
                elif p_dur_int == 3:
                    if sorted(covered_weeks) != list(range(1, 13)):
                        p_errors.append(
                            f"Project {raw_code or p_idx}: 3-Month project milestones must cover weeks 1 through 12 continuously without gaps or overlaps."
                        )

            existing = Project.query.filter(db.func.upper(Project.project_code) == raw_code).first() if raw_code else None
            is_dup = existing is not None
            canonical_display = DomainService.get_display_name(canonical_domain) if canonical_domain else domain

            norm_sorted_weeks = sorted(normalized_weeks, key=lambda x: x['week_number'])
            diff_norm = difficulty.title() if difficulty.lower() in ('beginner', 'intermediate', 'advanced', 'easy', 'medium', 'hard') else difficulty
            temp_item = {
                'project_code': raw_code,
                'title': title,
                'domain': canonical_display,
                'canonical_domain': canonical_domain,
                'difficulty': diff_norm,
                'duration_months': p_dur_int or expected_dur or 1,
                'duration_weeks': 4 if (p_dur_int or expected_dur or 1) == 1 else 12,
                'description': description,
                'problem_statement': problem_statement,
                'objectives': objectives,
                'technology_stack': tech_stack,
                'prerequisites': prerequisites,
                'expected_deliverables': expected_deliverables,
                'weeks': norm_sorted_weeks,
            }
            content_hash = cls._compute_content_hash(temp_item) if not p_errors else None
            is_identical = False
            is_conflicting = False
            if is_dup and content_hash:
                existing_hash = cls._compute_existing_project_hash(existing)
                if existing_hash == content_hash:
                    is_identical = True
                else:
                    is_conflicting = True

            if p_errors:
                status_label = 'invalid'
                result['invalid_count'] += 1
                result['errors'].extend(p_errors)
            elif is_dup:
                status_label = 'duplicate_identical' if is_identical else 'duplicate_conflicting'
                result['duplicate_count'] += 1
                if is_identical:
                    result['identical_count'] += 1
                    result['warnings'].append(f"Project '{raw_code}' matches existing project (will be skipped safely).")
                else:
                    result['conflicting_count'] += 1
                    result['warnings'].append(f"Project '{raw_code}' conflicts with existing definition (requires explicit update confirmation).")
            else:
                status_label = 'valid'
                result['valid_count'] += 1

            if canonical_domain in result['domain_counts']:
                result['domain_counts'][canonical_domain] += 1

            result['total_milestones'] += len(raw_milestones) if isinstance(raw_milestones, list) else 0
            result['total_tasks'] += proj_tasks_count

            preview_entry = {
                'index': p_idx,
                'project_code': raw_code or f'PROJECT-{p_idx}',
                'problem_id': raw_code or f'PROJECT-{p_idx}',
                'title': title,
                'project_title': title,
                'domain': canonical_display,
                'raw_domain': domain,
                'canonical_domain': canonical_domain,
                'difficulty': difficulty or 'Intermediate',
                'level': difficulty or 'Intermediate',
                'duration_months': p_dur_int or expected_dur or 1,
                'duration_label': f"{p_dur_int or expected_dur or 1} Month{'s' if (p_dur_int or expected_dur or 1) > 1 else ''}",
                'total_weeks': len(norm_sorted_weeks),
                'milestones_count': len(raw_milestones) if isinstance(raw_milestones, list) else 0,
                'total_tasks': proj_tasks_count,
                'tasks_count': proj_tasks_count,
                'status': status_label,
                'is_duplicate': is_dup,
                'is_identical': is_identical,
                'is_conflicting': is_conflicting,
                'existing_project_id': existing.id if existing else None,
                'existing_project_code': existing.project_code if existing else None,
                'errors': p_errors,
                'weeks': [
                    {
                        'week_number': w['week_number'],
                        'title': w['title'],
                        'start_week': w['start_week'],
                        'end_week': w['end_week'],
                        'weight': w['weight'],
                        'completion_percentage': w['completion_percentage'],
                        'tasks_count': len(w['tasks']),
                        'tasks': [f"[{t['task_code']}] {t['title']}" for t in w['tasks']],
                    }
                    for w in norm_sorted_weeks
                ],
            }
            result['projects'].append(preview_entry)

            if not p_errors:
                temp_item.update({
                    'total_tasks': proj_tasks_count,
                    'source_json': json.dumps(proj),
                    'source_json_name': filename,
                    'content_hash': content_hash,
                    'is_duplicate': is_dup,
                    'is_identical': is_identical,
                    'is_conflicting': is_conflicting,
                    'existing_project_id': existing.id if existing else None,
                    'existing_project_code': existing.project_code if existing else None,
                })
                result['parsed_projects'].append(temp_item)

        result['domain_breakdown'] = [
            {
                'canonical': code,
                'label': DomainService.get_display_name(code),
                'count': result['domain_counts'].get(code, 0),
            }
            for code in DomainService.CANONICAL_CODES
        ]
        result['valid'] = (result['invalid_count'] == 0 and len(result['errors']) == 0)
        result['success'] = result['valid']
        return result

    @classmethod
    def commit_batch_import(
        cls,
        validation_result: Dict[str, Any],
        admin_user: Optional[User] = None,
        duplicate_mode: str = 'fail',
    ) -> Dict[str, Any]:
        """
        Atomically import validated projects inside a database transaction.
        duplicate_mode:
          - 'cancel': no-op abort
          - 'fail': fail with ValueError if any duplicate exists
          - 'skip': import new valid projects, skip existing ones safely
          - 'update': import new projects and version-bump update existing master templates
                      (preserving existing employee assignments & snapshots!)
        """
        mode = (duplicate_mode or 'fail').strip().lower()
        if mode == 'cancel':
            return {'success': True, 'cancelled': True, 'imported': [], 'updated': [], 'skipped': []}

        if not validation_result.get('valid'):
            err_msg = '; '.join(validation_result.get('errors') or ['Validation failed.'])
            raise ValueError(err_msg)

        parsed_list = validation_result.get('parsed_projects') or []
        if not parsed_list:
            raise ValueError('No valid projects to import.')

        duplicates = [p for p in parsed_list if p.get('is_duplicate')]
        if duplicates and mode == 'fail':
            codes = ', '.join(p['project_code'] for p in duplicates)
            raise ValueError(f"Duplicate project code(s) already exist in database: {codes}.")

        imported_projects: List[Project] = []
        updated_projects: List[Project] = []
        skipped_codes: List[str] = []

        filename = validation_result.get('filename') or 'projects.json'

        try:
            for item in parsed_list:
                is_dup = bool(item.get('is_duplicate'))
                if is_dup and mode == 'skip':
                    skipped_codes.append(item['project_code'])
                    db.session.add(TaskImportHistory(
                        filename=filename,
                        project_id=item.get('existing_project_id'),
                        project_code=item['project_code'],
                        project_title=item['title'],
                        domain=item['domain'],
                        duration_months=item['duration_months'],
                        total_weeks=item['duration_weeks'],
                        total_tasks=item['total_tasks'],
                        imported_by=admin_user.id if admin_user else None,
                        status='SKIPPED',
                        schema_version=SCHEMA_VERSION,
                        action_mode='SKIP',
                    ))
                    continue

                if is_dup and mode == 'update' and item.get('existing_project_id'):
                    project = db.session.get(Project, item['existing_project_id'])
                    if not project:
                        raise ValueError(f"Existing project {item['project_code']} could not be located.")
                    project.title = item['title']
                    project.domain = item['domain']
                    project.canonical_domain = item.get('canonical_domain')
                    project.content_hash = item.get('content_hash')
                    project.difficulty = item['difficulty']
                    project.description = item['description']
                    project.problem_statement = item['problem_statement']
                    project.expected_outcome = '; '.join(item['expected_deliverables'])
                    project.objectives_json = json.dumps(item['objectives'])
                    project.tech_stack_json = json.dumps(item['technology_stack'])
                    project.requirements_json = json.dumps(item['prerequisites'])
                    project.prerequisites_json = json.dumps(item['prerequisites'])
                    project.expected_deliverables_json = json.dumps(item['expected_deliverables'])
                    project.final_deliverable_json = json.dumps(item['expected_deliverables'])
                    project.duration_weeks = item['duration_weeks']
                    project.duration_months = item['duration_months']
                    project.source_json = item['source_json']
                    project.source_json_name = filename
                    project.is_active = True
                    project.is_archived = False
                    project.version = (getattr(project, 'version', 1) or 1) + 1
                    project.updated_at = datetime.utcnow()

                    # Replace master template weeks/tasks; employee WeeklyMilestone/WeeklyTask copies remain isolated!
                    for old_w in project.project_weeks.all():
                        db.session.delete(old_w)
                    db.session.flush()
                    action_label = 'UPDATED'
                    updated_projects.append(project)
                else:
                    project = Project(
                        project_code=item['project_code'],
                        title=item['title'],
                        domain=item['domain'],
                        canonical_domain=item.get('canonical_domain'),
                        content_hash=item.get('content_hash'),
                        description=item['description'],
                        problem_statement=item['problem_statement'],
                        expected_outcome='; '.join(item['expected_deliverables']),
                        objectives_json=json.dumps(item['objectives']),
                        tech_stack_json=json.dumps(item['technology_stack']),
                        requirements_json=json.dumps(item['prerequisites']),
                        prerequisites_json=json.dumps(item['prerequisites']),
                        expected_deliverables_json=json.dumps(item['expected_deliverables']),
                        final_deliverable_json=json.dumps(item['expected_deliverables']),
                        source_json=item['source_json'],
                        source_json_name=filename,
                        duration_weeks=item['duration_weeks'],
                        duration_months=item['duration_months'],
                        difficulty=item['difficulty'],
                        is_active=True,
                        is_archived=False,
                        version=1,
                    )
                    db.session.add(project)
                    db.session.flush()
                    action_label = 'IMPORTED'
                    imported_projects.append(project)

                for w_data in item['weeks']:
                    pw = ProjectWeek(
                        project_id=project.id,
                        week_number=w_data['week_number'],
                        title=w_data['title'],
                        description=w_data['description'],
                        objective=w_data['objective'],
                        instructions=w_data['instructions'],
                        deliverables_json=w_data.get('deliverables_json', '[]'),
                        completion_percentage=w_data.get('completion_percentage'),
                        goal=w_data.get('goal'),
                        start_week=w_data.get('start_week'),
                        end_week=w_data.get('end_week'),
                        weight=w_data.get('weight'),
                    )
                    db.session.add(pw)
                    db.session.flush()

                    for t_data in w_data.get('tasks', []):
                        pt = ProjectTask(
                            week_id=pw.id,
                            task_code=t_data.get('task_code'),
                            title=t_data['title'],
                            description=t_data.get('description', ''),
                            deliverables_json=json.dumps(t_data.get('deliverables', [])),
                            expected_output=', '.join(t_data.get('deliverables', [])),
                            priority=t_data.get('priority', 'Medium'),
                            estimated_hours=t_data.get('estimated_hours', 4.0),
                            order_num=t_data.get('order_num', 1),
                        )
                        db.session.add(pt)

                db.session.add(TaskImportHistory(
                    filename=filename,
                    project_id=project.id,
                    project_code=project.project_code,
                    project_title=project.title,
                    domain=project.domain,
                    duration_months=project.duration_months,
                    total_weeks=project.duration_weeks,
                    total_tasks=item['total_tasks'],
                    imported_by=admin_user.id if admin_user else None,
                    status=action_label,
                    schema_version=SCHEMA_VERSION,
                    action_mode=mode.upper(),
                ))

            affected_all = imported_projects + updated_projects
            if admin_user:
                short_target_id = (
                    affected_all[0].project_code[:48]
                    if len(affected_all) == 1
                    else f"batch:{len(affected_all)}"
                )
                db.session.add(AuditLog(
                    actor_id=admin_user.id,
                    actor_role=admin_user.role,
                    action='BATCH_IMPORT_PROJECTS_JSON',
                    target_entity='projects',
                    target_id=short_target_id,
                    details_json=json.dumps({
                        'filename': filename,
                        'mode': mode,
                        'created_count': len(imported_projects),
                        'updated_count': len(updated_projects),
                        'skipped_count': len(skipped_codes),
                        'imported_codes': [p.project_code for p in imported_projects],
                        'updated_codes': [p.project_code for p in updated_projects],
                        'skipped_codes': skipped_codes,
                    }),
                ))

            db.session.commit()
            return {
                'success': True,
                'cancelled': False,
                'imported': imported_projects,
                'updated': updated_projects,
                'skipped': skipped_codes,
                'created_count': len(imported_projects),
                'updated_count': len(updated_projects),
                'skipped_count': len(skipped_codes),
                'rejected_count': 0,
            }
        except Exception as exc:
            db.session.rollback()
            raise exc
