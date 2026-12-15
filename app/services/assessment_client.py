"""Server-to-server integration client for the Anti-Matrix Assessment Site.

Fetches candidates whose offer letters have already been issued and revalidates
individual candidate offer status prior to creating Internship Portal accounts.
Never fabricates candidate data, never exposes service credentials to the browser,
and enforces strict eligibility validation on offer issuance status.
"""

import hashlib
import hmac
import logging
import time
from typing import Any, Dict, List, Optional, Tuple
import requests
from flask import current_app

logger = logging.getLogger(__name__)

# Only offer letters with confirmed dispatch/issuance status on the Assessment Site qualify.
# Shortlisted, Approved (not yet sent), Pending Approval, Rejected, Reissued, and Failed are excluded.
VALID_OFFER_ISSUED_STATUSES = {'ISSUED', 'EMAIL_SENT'}
DISQUALIFYING_EMAIL_STATUSES = {'FAILED'}


class AssessmentSiteClient:
    """Authenticated HTTP client for https://assessment.antimatrix.co.in server APIs."""

    @staticmethod
    def _get_config() -> Dict[str, Any]:
        cfg = current_app.config if current_app else {}
        return {
            'base_url': str(cfg.get('ASSESSMENT_SITE_URL') or 'https://assessment.antimatrix.co.in').rstrip('/'),
            'api_key': str(cfg.get('ASSESSMENT_API_KEY') or '').strip(),
            'sync_secret': str(cfg.get('ASSESSMENT_SYNC_SECRET') or '').strip(),
            'timeout': int(cfg.get('ASSESSMENT_API_TIMEOUT') or 10),
            'endpoint': str(cfg.get('ASSESSMENT_OFFER_CANDIDATES_ENDPOINT') or '/api/v1/offer-issued-candidates').strip(),
        }

    @classmethod
    def _build_auth_headers(cls, canonical_message: str = '') -> Dict[str, str]:
        cfg = cls._get_config()
        headers = {
            'Accept': 'application/json',
            'User-Agent': 'AntiMatrix-InternshipPortal/1.0',
        }
        if cfg['api_key']:
            headers['Authorization'] = f"Bearer {cfg['api_key']}"
            headers['X-API-Key'] = cfg['api_key']

        if cfg['sync_secret']:
            ts = str(int(time.time()))
            payload = f"{ts}.{canonical_message}".encode('utf-8')
            sig = hmac.new(cfg['sync_secret'].encode('utf-8'), payload, hashlib.sha256).hexdigest()
            headers['X-Sync-Timestamp'] = ts
            headers['X-Sync-Signature'] = sig

        return headers

    @staticmethod
    def is_offer_issued(raw_candidate: Optional[Dict[str, Any]]) -> bool:
        """Strictly verify whether an Assessment Site candidate record has an issued offer letter."""
        if not raw_candidate or not isinstance(raw_candidate, dict):
            return False

        # Prefer explicit offer_status / offer_letter_status; do NOT accept generic recruitment status alone
        offer_status = str(
            raw_candidate.get('offer_status')
            or raw_candidate.get('offer_letter_status')
            or ''
        ).strip().upper()

        if offer_status not in VALID_OFFER_ISSUED_STATUSES:
            return False

        email_status = str(raw_candidate.get('email_status') or '').strip().upper()
        if email_status in DISQUALIFYING_EMAIL_STATUSES:
            return False

        return True

    @staticmethod
    def parse_duration_months(raw_duration: Any) -> int:
        """Normalize Assessment Site duration string to supported Internship Portal track (1 or 3 months)."""
        text = str(raw_duration or '').strip().lower()
        if '3' in text or 'three' in text or 'professional' in text:
            return 3
        return 1

    @classmethod
    def normalize_candidate(cls, raw: Dict[str, Any]) -> Dict[str, Any]:
        """Normalize Assessment Site candidate payload fields to a clean canonical dictionary."""
        candidate_id = str(
            raw.get('candidate_id')
            or raw.get('application_id')
            or raw.get('user_id')
            or ''
        ).strip().upper()

        application_id = str(raw.get('application_id') or candidate_id).strip().upper()
        full_name = str(raw.get('candidate_name') or raw.get('full_name') or '').strip()
        email = str(raw.get('email') or raw.get('candidate_email') or '').strip().lower()
        phone = str(raw.get('mobile') or raw.get('phone') or raw.get('candidate_phone') or '').strip()
        offered_role = str(
            raw.get('offered_role')
            or raw.get('job_role')
            or raw.get('job_title')
            or raw.get('applied_role')
            or 'Intern'
        ).strip()
        raw_duration = str(
            raw.get('duration')
            or raw.get('internship_duration')
            or ''
        ).strip()

        offer_status = str(
            raw.get('offer_status')
            or raw.get('offer_letter_status')
            or ''
        ).strip().upper()

        return {
            'candidate_id': candidate_id,
            'application_id': application_id,
            'candidate_name': full_name,
            'email': email,
            'mobile': phone,
            'offered_role': offered_role,
            'duration': raw_duration or '1 Month',
            'duration_months': cls.parse_duration_months(raw_duration),
            'offer_status': offer_status,
            'offer_status_display': 'Issued' if cls.is_offer_issued(raw) else offer_status.title(),
            'offer_letter_number': str(raw.get('offer_letter_number') or '').strip(),
            'offer_issued_at': raw.get('offer_issued_at') or raw.get('sent_at') or raw.get('issue_date'),
            'email_status': str(raw.get('email_status') or '').strip().upper(),
            'department': str(raw.get('department') or '').strip(),
        }

    @classmethod
    def _handle_http_error(cls, resp: requests.Response, target_url: str) -> Dict[str, Any]:
        code = resp.status_code
        if code in (401, 403):
            logger.warning("Assessment Site API authentication rejected (HTTP %s).", code)
            return {
                'success': False,
                'error_code': 'AUTH_FAILED',
                'status_code': code,
                'error': (
                    'Assessment Site API authentication failed. Please verify '
                    'ASSESSMENT_API_KEY and ASSESSMENT_SYNC_SECRET configuration.'
                ),
            }
        if code == 404:
            logger.warning("Assessment Site endpoint not found: %s", target_url)
            return {
                'success': False,
                'error_code': 'ENDPOINT_NOT_FOUND',
                'status_code': 404,
                'error': (
                    'Requested Assessment Site endpoint or candidate was not found '
                    '(HTTP 404). Ensure the offer-issued candidates API is deployed on the Assessment Site.'
                ),
            }
        logger.error("Assessment Site API returned unexpected status HTTP %s.", code)
        return {
            'success': False,
            'error_code': 'UPSTREAM_ERROR',
            'status_code': code,
            'error': f'Assessment Site returned an unexpected error (HTTP {code}). Please try again later.',
        }

    @classmethod
    def fetch_offer_issued_candidates(
        cls,
        page: int = 1,
        per_page: int = 20,
        search: str = '',
    ) -> Dict[str, Any]:
        """
        Retrieve paginated list of offer-issued candidates from the Assessment Site API.
        Never caches or invents fake records; reports clear upstream errors if unavailable.
        """
        cfg = cls._get_config()
        endpoint = cfg['endpoint'] if cfg['endpoint'].startswith('/') else f"/{cfg['endpoint']}"
        url = f"{cfg['base_url']}{endpoint}"

        params = {
            'page': max(1, int(page)),
            'per_page': min(100, max(1, int(per_page))),
        }
        if search:
            params['search'] = search.strip()

        canonical = f"GET:{endpoint}?page={params['page']}&per_page={params['per_page']}"
        headers = cls._build_auth_headers(canonical)

        try:
            resp = requests.get(url, params=params, headers=headers, timeout=cfg['timeout'])
        except requests.Timeout:
            logger.warning("Assessment Site API timed out after %ss.", cfg['timeout'])
            return {
                'success': False,
                'error_code': 'TIMEOUT',
                'status_code': 504,
                'error': 'Assessment Site API request timed out. Please retry in a few moments.',
                'candidates': [],
            }
        except requests.RequestException as exc:
            logger.warning("Unable to connect to Assessment Site API: %s", exc.__class__.__name__)
            return {
                'success': False,
                'error_code': 'UNAVAILABLE',
                'status_code': 503,
                'error': 'Assessment Site service is currently unavailable. Please verify connectivity or use manual Application ID lookup.',
                'candidates': [],
            }

        if resp.status_code != 200:
            err = cls._handle_http_error(resp, url)
            err['candidates'] = []
            return err

        try:
            body = resp.json()
        except ValueError:
            return {
                'success': False,
                'error_code': 'INVALID_RESPONSE',
                'status_code': 502,
                'error': 'Assessment Site returned a non-JSON response.',
                'candidates': [],
            }

        if isinstance(body, dict) and body.get('success') is False:
            return {
                'success': False,
                'error_code': 'API_REJECTED',
                'status_code': 502,
                'error': body.get('error') or 'Assessment Site rejected the candidate query.',
                'candidates': [],
            }

        raw_list: List[Dict[str, Any]] = []
        if isinstance(body, dict):
            raw_list = body.get('candidates') or body.get('items') or body.get('data') or []
            pagination = body.get('pagination') or {}
        elif isinstance(body, list):
            raw_list = body
            pagination = {}
        else:
            raw_list = []
            pagination = {}

        # Strict defense-in-depth eligibility filter: keep ONLY verified offer-issued candidates
        eligible_candidates = [
            cls.normalize_candidate(item)
            for item in raw_list
            if isinstance(item, dict) and cls.is_offer_issued(item)
        ]

        total = int(pagination.get('total') if 'total' in pagination else body.get('total', len(eligible_candidates)))
        total_pages = int(
            pagination.get('pages')
            or pagination.get('total_pages')
            or max(1, (total + params['per_page'] - 1) // params['per_page'])
        )

        return {
            'success': True,
            'candidates': eligible_candidates,
            'pagination': {
                'page': int(pagination.get('page', params['page'])),
                'per_page': int(pagination.get('per_page', params['per_page'])),
                'total': total,
                'pages': total_pages,
            },
        }

    @classmethod
    def fetch_candidate_by_id(cls, candidate_id: str) -> Tuple[bool, Optional[Dict[str, Any]], Optional[str]]:
        """
        Revalidate an individual candidate directly from the Assessment Site before credential issuance.
        Returns: (ok: bool, normalized_candidate: dict | None, error_message: str | None)
        """
        cid = str(candidate_id or '').strip()
        if not cid:
            return False, None, 'Candidate ID is required.'

        cfg = cls._get_config()
        endpoint = cfg['endpoint'] if cfg['endpoint'].startswith('/') else f"/{cfg['endpoint']}"
        detail_path = f"{endpoint.rstrip('/')}/{cid}"
        url = f"{cfg['base_url']}{detail_path}"
        headers = cls._build_auth_headers(f"GET:{detail_path}")

        try:
            resp = requests.get(url, headers=headers, timeout=cfg['timeout'])
        except requests.Timeout:
            return False, None, 'Assessment Site validation timed out. Account creation aborted.'
        except requests.RequestException:
            return False, None, 'Assessment Site is currently unavailable. Cannot verify offer status.'

        if resp.status_code != 200:
            err = cls._handle_http_error(resp, url)
            return False, None, err.get('error')

        try:
            body = resp.json()
        except ValueError:
            return False, None, 'Assessment Site returned invalid JSON while verifying candidate offer.'

        raw_cand = body.get('candidate') if isinstance(body, dict) and 'candidate' in body else body
        if not isinstance(raw_cand, dict):
            return False, None, 'Candidate record format returned by Assessment Site is invalid.'

        if not cls.is_offer_issued(raw_cand):
            return False, None, (
                'Candidate is not eligible: no verified issued offer letter found on the Assessment Site.'
            )

        normalized = cls.normalize_candidate(raw_cand)
        if not normalized.get('candidate_id'):
            normalized['candidate_id'] = cid.upper()
        return True, normalized, None
