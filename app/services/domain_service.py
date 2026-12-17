import re
from typing import Any, Dict, List, Optional, Tuple

CANONICAL_AIML = 'AIML'
CANONICAL_FULLSTACK = 'FULLSTACK'
CANONICAL_APPDEV = 'APPDEV'
CANONICAL_DATA_ANALYTICS = 'DATA_ANALYTICS'

CANONICAL_DOMAINS: Tuple[str, ...] = (
    CANONICAL_AIML,
    CANONICAL_FULLSTACK,
    CANONICAL_APPDEV,
    CANONICAL_DATA_ANALYTICS,
)

CANONICAL_DISPLAY_NAMES: Dict[str, str] = {
    CANONICAL_AIML: 'AI & ML',
    CANONICAL_FULLSTACK: 'Full Stack Development',
    CANONICAL_APPDEV: 'App Development',
    CANONICAL_DATA_ANALYTICS: 'Data Analytics',
}

CANONICAL_ALIASES: Dict[str, Tuple[str, ...]] = {
    CANONICAL_AIML: (
        'aiml',
        'ai',
        'ml',
        'ai/ml',
        'ai & ml',
        'ai and ml',
        'ai & machine learning',
        'ai and machine learning',
        'artificial intelligence and machine learning',
        'artificial intelligence & machine learning',
        'artificial intelligence',
        'machine learning',
        'artificial intelligence & data science',
        'artificial intelligence and data science',
        'data science & ai',
        'data science and ai',
        'deep learning',
        'nlp',
        'computer vision',
        'generative ai',
        'ai engineer',
        'ai/ml intern',
        'machine learning intern',
    ),
    CANONICAL_FULLSTACK: (
        'fullstack',
        'full stack',
        'full stack development',
        'fullstack development',
        'full-stack development',
        'full-stack',
        'web development',
        'full stack web development',
        'fullstack web development',
        'full-stack web development',
        'web dev',
        'web',
        'web application',
        'web application development',
        'full stack developer',
        'web developer',
        'python flask developer',
        'python flask developer intern',
        'python flask web development',
        'flask developer',
        'frontend',
        'backend',
        'mern',
        'mean',
    ),
    CANONICAL_APPDEV: (
        'appdev',
        'app dev',
        'app development',
        'application development',
        'mobile app development',
        'mobile application development',
        'mobile development',
        'mobile',
        'android development',
        'android',
        'ios development',
        'ios',
        'flutter',
        'react native',
        'mobile app',
    ),
    CANONICAL_DATA_ANALYTICS: (
        'data_analytics',
        'data analytics',
        'data analysis',
        'data analytics internship',
        'data analyst',
        'analytics',
        'business intelligence',
        'power bi',
        'tableau',
    ),
}

GENERIC_NON_DOMAIN_VALUES = {
    '', 'intern', 'internship', 'project intern', 'professional intern',
    '1 month project intern', '3 month professional intern', 'software intern',
    'trainee', 'associate intern', 'engineering & technology', 'engineering',
    'technology', 'general', 'other', 'n/a', 'none', 'na',
}


def _clean_domain_key(value: Optional[str]) -> str:
    if not value:
        return ''
    s = str(value).strip().lower()
    for prefix in ('1 month project ', '3 month professional ', '1-month ', '3-month ', '1 month ', '3 months ', '3 month '):
        if s.startswith(prefix):
            s = s[len(prefix):].strip()
    for suffix in (' internship', ' intern', ' track'):
        if s.endswith(suffix) and len(s) > len(suffix) + 1:
            candidate = s[:-len(suffix)].strip()
            # Preserve exact alias like "data analytics internship" before stripping
            if s != 'data analytics internship':
                s = candidate
    s = re.sub(r'\s+', ' ', s)
    return s


def _punct_normalized(key: str) -> str:
    # Unify slashes/ampersands/hyphens/underscores to spaces for robust punctuation matching
    normalized = re.sub(r'[\s/_&-]+', ' ', key).strip()
    return normalized


_EXACT_LOOKUP: Dict[str, str] = {}
_PUNCT_LOOKUP: Dict[str, str] = {}
for _canon, _aliases in CANONICAL_ALIASES.items():
    for _alias in _aliases:
        _k = _alias.strip().lower()
        _EXACT_LOOKUP[_k] = _canon
        _PUNCT_LOOKUP[_punct_normalized(_k)] = _canon


class DomainService:
    """
    Single authoritative normalization & integrity boundary for the four supported Anti-Matrix domains:
      - AIML
      - FULLSTACK
      - APPDEV
      - DATA_ANALYTICS
    Never silently maps unknown/generic/conflicting strings to a default domain.
    """

    CANONICAL_CODES = CANONICAL_DOMAINS
    DISPLAY_NAMES = CANONICAL_DISPLAY_NAMES

    @classmethod
    def normalize_domain(cls, raw_domain: Optional[str]) -> Optional[str]:
        if raw_domain is None:
            return None
        raw_str = str(raw_domain).strip()
        if not raw_str:
            return None

        raw_lower = re.sub(r'\s+', ' ', raw_str.lower())
        if raw_lower in GENERIC_NON_DOMAIN_VALUES:
            return None

        # Direct lookup before suffix stripping (e.g. DATA_ANALYTICS or Data Analytics Internship)
        upper_token = raw_str.upper().replace('-', '_').replace(' ', '_')
        if upper_token in CANONICAL_DOMAINS:
            return upper_token
        if raw_lower in _EXACT_LOOKUP:
            return _EXACT_LOOKUP[raw_lower]

        cleaned = _clean_domain_key(raw_str)
        if not cleaned or cleaned in GENERIC_NON_DOMAIN_VALUES:
            return None

        if cleaned in _EXACT_LOOKUP:
            return _EXACT_LOOKUP[cleaned]

        pnorm = _punct_normalized(cleaned)
        if pnorm in _PUNCT_LOOKUP:
            return _PUNCT_LOOKUP[pnorm]

        # Word-boundary fallback for compound phrases (e.g., "Senior AI & ML Project")
        # Evaluate DATA_ANALYTICS before AIML so "Data Analytics" is never misclassified.
        matched = set()
        for canon in (CANONICAL_DATA_ANALYTICS, CANONICAL_FULLSTACK, CANONICAL_APPDEV, CANONICAL_AIML):
            for alias in CANONICAL_ALIASES[canon]:
                a_norm = _punct_normalized(alias)
                if len(a_norm) <= 2:
                    # Only match short tokens like 'ai' / 'ml' with strict token boundaries
                    if re.search(rf'(?:^|\s){re.escape(a_norm)}(?:\s|$)', pnorm):
                        matched.add(canon)
                        break
                else:
                    if re.search(rf'(?:^|\s){re.escape(a_norm)}(?:\s|$)', pnorm):
                        matched.add(canon)
                        break

        # If ambiguous across multiple canonical families (and not just Data Science + AI), do not guess
        if len(matched) == 1:
            return next(iter(matched))
        return None

    @classmethod
    def get_display_name(cls, canonical_or_raw: Optional[str]) -> str:
        if not canonical_or_raw:
            return 'Unclassified / Review Required'
        canon = cls.normalize_domain(canonical_or_raw)
        if canon:
            return CANONICAL_DISPLAY_NAMES[canon]
        return str(canonical_or_raw).strip()

    @classmethod
    def resolve_candidate_domain(
        cls,
        department: Optional[str] = None,
        offered_role: Optional[str] = None,
    ) -> Tuple[Optional[str], bool, Optional[str], Optional[str]]:
        """
        Inspect candidate/registration domain signals safely.
        Returns: (canonical_domain, domain_review_required, review_reason, preserved_registered_domain)
        """
        dep_raw = (department or '').strip() or None
        role_raw = (offered_role or '').strip() or None

        dep_canon = cls.normalize_domain(dep_raw)
        role_canon = cls.normalize_domain(role_raw)

        preserved = role_raw if (role_canon and not dep_canon) else (dep_raw or role_raw)

        if dep_canon and role_canon:
            if dep_canon != role_canon:
                return (
                    None,
                    True,
                    f"Conflicting domain signals between department ('{dep_raw}' -> {dep_canon}) and role ('{role_raw}' -> {role_canon}).",
                    preserved,
                )
            return dep_canon, False, None, preserved

        if dep_canon or role_canon:
            chosen = dep_canon or role_canon
            return chosen, False, None, preserved

        if dep_raw or role_raw:
            return (
                None,
                True,
                f"Unrecognized internship domain ('{preserved or dep_raw or role_raw}'). Admin review required.",
                preserved,
            )

        return None, True, "Missing registered internship domain. Admin review required.", None

    @classmethod
    def supported_domains_reference(cls) -> List[Dict[str, Any]]:
        return [
            {
                'canonical': CANONICAL_AIML,
                'display': CANONICAL_DISPLAY_NAMES[CANONICAL_AIML],
                'aliases': ['AI', 'ML', 'AI/ML', 'AI & ML', 'AI and ML', 'AI and Machine Learning', 'Artificial Intelligence and Machine Learning'],
            },
            {
                'canonical': CANONICAL_FULLSTACK,
                'display': CANONICAL_DISPLAY_NAMES[CANONICAL_FULLSTACK],
                'aliases': ['Full Stack', 'Full Stack Development', 'Fullstack Development', 'Full-Stack Development', 'Web Development', 'Full Stack Web Development'],
            },
            {
                'canonical': CANONICAL_APPDEV,
                'display': CANONICAL_DISPLAY_NAMES[CANONICAL_APPDEV],
                'aliases': ['App Development', 'Application Development', 'Mobile App Development', 'Mobile Application Development', 'Android Development', 'iOS Development'],
            },
            {
                'canonical': CANONICAL_DATA_ANALYTICS,
                'display': CANONICAL_DISPLAY_NAMES[CANONICAL_DATA_ANALYTICS],
                'aliases': ['Data Analytics', 'Data Analysis', 'Data Analytics Internship'],
            },
        ]
