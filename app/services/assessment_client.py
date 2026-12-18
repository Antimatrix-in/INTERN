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
DISQUALIFYING_EMAIL_STATUSES = {'FAILED', 'BOUNCED', 'ERROR'}


class AssessmentSiteClient:
    """Authenticated HTTP client for Assessment Site server APIs."""

    @staticmethod
    def _get_config() -> Dict[str, Any]:
        cfg = current_app.config if current_app else {}
        return {
            'base_url': str(cfg.get('ASSESSMENT_SITE_URL') or 'https://assessment.antimatrix.co.in').rstrip('/'),
            'api_key': str(cfg.get('ASSESSMENT_API_KEY') or '').strip(),
            'sync_secret': str(cfg.get('ASSESSMENT_SYNC_SECRET') or '').strip(),
            'timeout': int(cfg.get('ASSESSMENT_API_TIMEOUT') or 10),
            'endpoint': str(cfg.get('ASSESSMENT_OFFER_CANDIDATES_ENDPOINT') or '/api/v1/offer-issued-candidates').strip(),
            'passed_endpoint': str(cfg.get('ASSESSMENT_PASSED_CANDIDATES_ENDPOINT') or '/api/v1/passed-candidates').strip(),
        }

    @classmethod
    def _build_auth_headers(cls, canonical_message: Any = '') -> Dict[str, str]:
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
            if isinstance(canonical_message, (bytes, bytearray)):
                payload = f"{ts}.".encode('utf-8') + bytes(canonical_message)
            else:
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

    @staticmethod
    def is_candidate_passed(raw_candidate: Optional[Dict[str, Any]]) -> bool:
        """Verify whether raw candidate payload represents an officially completed and passed assessment."""
        if not raw_candidate or not isinstance(raw_candidate, dict):
            return False
        if raw_candidate.get('passed') is True:
            comp = str(raw_candidate.get('assessment_completion_status') or 'COMPLETED').strip().upper()
            pf = str(raw_candidate.get('pass_fail_status') or 'PASSED').strip().upper()
            return comp == 'COMPLETED' and pf == 'PASSED'
        pf = str(raw_candidate.get('pass_fail_status') or '').strip().upper()
        comp = str(raw_candidate.get('assessment_completion_status') or '').strip().upper()
        return pf == 'PASSED' and comp in ('', 'COMPLETED')

    @classmethod
    def _format_offer_status_display(cls, raw: Dict[str, Any], offer_issued: bool) -> str:
        if offer_issued:
            return 'Issued'
        offer_status = str(raw.get('offer_status') or raw.get('offer_letter_status') or '').strip().upper()
        email_status = str(raw.get('email_status') or '').strip().upper()
        if email_status in DISQUALIFYING_EMAIL_STATUSES or offer_status == 'EMAIL_FAILED':
            return 'Failed Email'
        if offer_status in ('PENDING_APPROVAL', 'GENERATED', 'APPROVED'):
            return 'Pending Approval'
        if offer_status == 'REISSUED':
            return 'Reissued (Pending)'
        if offer_status in ('', 'NOT_ISSUED', 'NOT_GENERATED', 'PENDING'):
            return 'Offer Pending'
        return offer_status.replace('_', ' ').title()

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
            raw.get('internship_role')
            or raw.get('offered_role')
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
        duration_months = cls.parse_duration_months(raw_duration)
        duration_display = '3 Months' if duration_months == 3 else '1 Month'

        offer_status = str(
            raw.get('offer_status')
            or raw.get('offer_letter_status')
            or 'NOT_ISSUED'
        ).strip().upper()
        offer_issued = cls.is_offer_issued(raw)

        domain_val = str(
            raw.get('internship_domain')
            or raw.get('department')
            or ''
        ).strip()

        raw_score = raw.get('assessment_score')
        if raw_score is None:
            raw_score = raw.get('assessment_percentage')
        assessment_score = float(raw_score) if raw_score is not None else None
        passed_flag = cls.is_candidate_passed(raw)
        comp_status = str(
            raw.get('assessment_completion_status')
            or ('COMPLETED' if (passed_flag or offer_issued) else '')
        ).strip().upper()
        pf_status = str(
            raw.get('pass_fail_status')
            or ('PASSED' if (passed_flag or offer_issued) else '')
        ).strip().upper()

        return {
            'candidate_id': candidate_id,
            'application_id': application_id,
            'candidate_name': full_name,
            'email': email,
            'mobile': phone,
            'offered_role': offered_role,
            'internship_role': offered_role,
            'internship_domain': domain_val,
            'department': domain_val,
            'duration': duration_display,
            'raw_duration': raw_duration,
            'duration_months': duration_months,
            'assessment_score': assessment_score,
            'assessment_percentage': assessment_score,
            'pass_percentage': raw.get('pass_percentage'),
            'assessment_completion_status': comp_status,
            'pass_fail_status': pf_status,
            'assessment_status': 'Passed' if pf_status == 'PASSED' else (pf_status.title() if pf_status else 'Unknown'),
            'assessment_completed_at': raw.get('assessment_completed_at'),
            'offer_issued': offer_issued,
            'offer_status': offer_status,
            'offer_status_display': cls._format_offer_status_display(raw, offer_issued),
            'offer_letter_number': str(raw.get('offer_letter_number') or '').strip(),
            'offer_issued_at': raw.get('offer_issued_at') or raw.get('sent_at') or raw.get('issue_date'),
            'email_status': str(raw.get('email_status') or '').strip().upper(),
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
    def _fetch_candidates_page(
        cls,
        endpoint_path: str,
        page: int = 1,
        per_page: int = 25,
        search: str = '',
        eligibility_fn=None,
        extra_params: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Shared paginated GET helper with HMAC signing, fail-closed error mapping, and filtering."""
        cfg = cls._get_config()
        endpoint = endpoint_path if endpoint_path.startswith('/') else f"/{endpoint_path}"
        url = f"{cfg['base_url']}{endpoint}"

        params: Dict[str, Any] = {
            'page': max(1, int(page)),
            'per_page': min(100, max(1, int(per_page))),
        }
        if search:
            params['search'] = search.strip()
        if extra_params:
            for k, v in extra_params.items():
                if v is not None and str(v).strip() != '':
                    params[k] = str(v).strip()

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

        check_fn = eligibility_fn or cls.is_offer_issued
        eligible_candidates = [
            cls.normalize_candidate(item)
            for item in raw_list
            if isinstance(item, dict) and check_fn(item)
        ]

        total = int(pagination.get('total') if 'total' in pagination else body.get('total', len(eligible_candidates)))
        total_pages = int(
            pagination.get('pages')
            or pagination.get('total_pages')
            or (max(1, (total + params['per_page'] - 1) // params['per_page']) if total > 0 else 1)
        )

        return {
            'success': True,
            'candidates': eligible_candidates,
            'pagination': {
                'page': int(pagination.get('page', params['page'])),
                'per_page': int(pagination.get('per_page', params['per_page'])),
                'total': total,
                'pages': max(1, total_pages),
            },
        }

    @classmethod
    def fetch_offer_issued_candidates(
        cls,
        page: int = 1,
        per_page: int = 20,
        search: str = '',
    ) -> Dict[str, Any]:
        """Retrieve paginated list of offer-issued candidates from the Assessment Site API."""
        cfg = cls._get_config()
        return cls._fetch_candidates_page(
            endpoint_path=cfg['endpoint'],
            page=page,
            per_page=per_page,
            search=search,
            eligibility_fn=cls.is_offer_issued,
        )

    @classmethod
    def fetch_passed_candidates(
        cls,
        page: int = 1,
        per_page: int = 25,
        search: str = '',
        offer_status: str = '',
        domain: str = '',
        duration: str = '',
    ) -> Dict[str, Any]:
        """Retrieve paginated list of officially passed Assessment candidates (offer-issued or offer-pending)."""
        cfg = cls._get_config()
        return cls._fetch_candidates_page(
            endpoint_path=cfg['passed_endpoint'],
            page=page,
            per_page=per_page,
            search=search,
            eligibility_fn=lambda raw: cls.is_candidate_passed(raw) or cls.is_offer_issued(raw),
            extra_params={
                'offer_status': offer_status,
                'domain': domain,
                'duration': duration,
            },
        )

    @classmethod
    def fetch_all_passed_candidates(
        cls,
        search: str = '',
        per_page: int = 100,
        max_pages: int = 25,
    ) -> Dict[str, Any]:
        """
        Retrieve ALL officially passed candidates across all pages so pagination never silently omits candidates.
        Falls back cleanly to /offer-issued-candidates only if /passed-candidates returns HTTP 404.
        """
        collected: List[Dict[str, Any]] = []
        seen_ids = set()
        use_legacy_offer_only = False

        for pg in range(1, max_pages + 1):
            if use_legacy_offer_only:
                res = cls.fetch_offer_issued_candidates(page=pg, per_page=per_page, search=search)
            else:
                res = cls.fetch_passed_candidates(page=pg, per_page=per_page, search=search)
                if pg == 1 and not res.get('success') and res.get('error_code') == 'ENDPOINT_NOT_FOUND':
                    use_legacy_offer_only = True
                    res = cls.fetch_offer_issued_candidates(page=pg, per_page=per_page, search=search)

            if not res.get('success'):
                return res

            for item in res.get('candidates') or []:
                cid = (item.get('candidate_id') or '').strip().upper()
                if cid and cid in seen_ids:
                    continue
                if cid:
                    seen_ids.add(cid)
                collected.append(item)

            pg_meta = res.get('pagination') or {}
            total_pages = int(pg_meta.get('pages') or 1)
            if pg >= total_pages or not (res.get('candidates') or []):
                break

        return {
            'success': True,
            'candidates': collected,
            'total': len(collected),
            'source_endpoint': 'offer_issued' if use_legacy_offer_only else 'passed_candidates',
        }

    @classmethod
    def _fetch_single_from_endpoint(
        cls,
        endpoint_path: str,
        candidate_id: str,
        require_offer_issued: bool = True,
    ) -> Tuple[bool, Optional[Dict[str, Any]], Optional[str]]:
        cid = str(candidate_id or '').strip()
        if not cid:
            return False, None, 'Candidate ID is required.'

        cfg = cls._get_config()
        endpoint = endpoint_path if endpoint_path.startswith('/') else f"/{endpoint_path}"
        detail_path = f"{endpoint.rstrip('/')}/{cid}"
        url = f"{cfg['base_url']}{detail_path}"
        headers = cls._build_auth_headers(f"GET:{detail_path}")

        try:
            resp = requests.get(url, headers=headers, timeout=cfg['timeout'])
        except requests.Timeout:
            return False, None, 'Assessment Site validation timed out. Account creation aborted.'
        except requests.RequestException:
            return False, None, 'Assessment Site is currently unavailable. Cannot verify candidate status.'

        if resp.status_code != 200:
            err = cls._handle_http_error(resp, url)
            return False, None, err.get('error')

        try:
            body = resp.json()
        except ValueError:
            return False, None, 'Assessment Site returned invalid JSON while verifying candidate.'

        raw_cand = body.get('candidate') if isinstance(body, dict) and 'candidate' in body else body
        if not isinstance(raw_cand, dict):
            return False, None, 'Candidate record format returned by Assessment Site is invalid.'

        if require_offer_issued and not cls.is_offer_issued(raw_cand):
            return False, None, (
                'Candidate is not eligible: no verified issued offer letter found on the Assessment Site.'
            )
        if not require_offer_issued and not (cls.is_candidate_passed(raw_cand) or cls.is_offer_issued(raw_cand)):
            return False, None, 'Candidate has not officially passed the assessment.'

        normalized = cls.normalize_candidate(raw_cand)
        if not normalized.get('candidate_id'):
            normalized['candidate_id'] = cid.upper()
        return True, normalized, None

    @classmethod
    def fetch_candidate_by_id(cls, candidate_id: str) -> Tuple[bool, Optional[Dict[str, Any]], Optional[str]]:
        """Revalidate individual offer-issued candidate directly from Assessment Site before credential issuance."""
        cfg = cls._get_config()
        return cls._fetch_single_from_endpoint(cfg['endpoint'], candidate_id, require_offer_issued=True)

    @classmethod
    def fetch_passed_candidate_by_id(cls, candidate_id: str) -> Tuple[bool, Optional[Dict[str, Any]], Optional[str]]:
        """Verify individual passed candidate directly from Assessment Site passed-candidates API."""
        cfg = cls._get_config()
        return cls._fetch_single_from_endpoint(cfg['passed_endpoint'], candidate_id, require_offer_issued=False)

    @classmethod
    def issue_offer_for_candidate(
        cls,
        candidate_id: str,
        *,
        confirm_approval: bool = False,
        joining_date: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Invoke Assessment Portal's authenticated server-to-server POST offer-issuance endpoint
        using existing offer templates, approval gates, and Brevo email delivery.
        """
        import json as _json

        cid = str(candidate_id or '').strip()
        if not cid:
            return {'success': False, 'status_code': 400, 'error': 'Candidate ID is required.'}

        cfg = cls._get_config()
        endpoint_path = f"/api/v1/candidates/{cid}/issue-offer"
        url = f"{cfg['base_url']}{endpoint_path}"

        payload_dict: Dict[str, Any] = {'confirm_approval': bool(confirm_approval)}
        if joining_date:
            payload_dict['joining_date'] = str(joining_date).strip()

        raw_body = _json.dumps(payload_dict, separators=(',', ':')).encode('utf-8')
        headers = cls._build_auth_headers(raw_body)
        headers['Content-Type'] = 'application/json'

        try:
            resp = requests.post(
                url,
                data=raw_body,
                headers=headers,
                timeout=max(int(cfg['timeout'] or 10), 35),
            )
        except requests.Timeout:
            return {
                'success': False,
                'error_code': 'TIMEOUT',
                'status_code': 504,
                'error': 'Assessment Site timed out while generating or dispatching the offer letter.',
            }
        except requests.RequestException:
            return {
                'success': False,
                'error_code': 'UNAVAILABLE',
                'status_code': 503,
                'error': 'Assessment Site is currently unavailable. Could not dispatch offer letter.',
            }

        try:
            body = resp.json() if resp.text else {}
        except ValueError:
            body = {}

        if resp.status_code in (401, 403):
            err = cls._handle_http_error(resp, url)
            return err

        if isinstance(body, dict):
            raw_cand = body.get('candidate')
            norm_cand = cls.normalize_candidate(raw_cand) if isinstance(raw_cand, dict) else None
            if resp.status_code == 200 and body.get('success'):
                return {
                    'success': True,
                    'status_code': 200,
                    'already_issued': bool(body.get('already_issued')),
                    'offer_issued': bool(body.get('offer_issued', True)),
                    'offer_id': body.get('offer_id'),
                    'offer_letter_number': body.get('offer_letter_number'),
                    'offer_status': body.get('offer_status'),
                    'email_status': body.get('email_status'),
                    'message': body.get('message') or 'Offer letter issued and emailed successfully.',
                    'candidate': norm_cand,
                }
            return {
                'success': False,
                'status_code': resp.status_code,
                'error_code': body.get('error_code') or ('APPROVAL_REQUIRED' if resp.status_code == 409 else 'OFFER_ISSUANCE_FAILED'),
                'approval_required': bool(body.get('approval_required')),
                'approval_url': body.get('approval_url'),
                'offer_id': body.get('offer_id'),
                'offer_letter_number': body.get('offer_letter_number'),
                'offer_status': body.get('offer_status'),
                'email_status': body.get('email_status'),
                'error': body.get('error') or body.get('message') or f'Assessment Site returned HTTP {resp.status_code}.',
                'candidate': norm_cand,
            }

        err = cls._handle_http_error(resp, url)
        return err
