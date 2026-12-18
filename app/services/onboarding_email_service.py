"""Anti-Matrix Onboarding & Credential Activation Email Service.

Manages the admin-editable Employee Onboarding Email Template with strict
placeholder & HTML/script validation, escapes all user-provided values before
HTML rendering, and dispatches onboarding emails containing single-use
activation links (never permanent plaintext passwords) via Brevo API v3 or SMTP.
"""

import html
import json
import logging
import os
import re
import smtplib
from datetime import datetime, timezone
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import Any, Dict, List, Optional, Tuple
import requests
from flask import current_app

from app.extensions import db
from app.models import AuditLog, OnboardingEmailTemplate, User

logger = logging.getLogger(__name__)

BREVO_API_URL = 'https://api.brevo.com/v3/smtp/email'
ONBOARDING_TEMPLATE_KEY = 'employee_onboarding'

SUPPORTED_PLACEHOLDERS: Tuple[str, ...] = (
    'candidate_name',
    'employee_name',
    'user_id',
    'employee_id',
    'internship_role',
    'internship_duration',
    'portal_url',
    'activation_link',
    'activation_expiry',
    'support_email',
)

DEFAULT_ONBOARDING_SUBJECT = "Welcome to Anti-Matrix — Your Internship Portal Credentials"

DEFAULT_ONBOARDING_BODY = """Dear {{employee_name}},

Congratulations! Your internship offer with Anti-Matrix has been confirmed and your Internship Portal account is ready for activation.

Your onboarding details and Internship Portal credentials are presented below. Use the single-use activation link (valid for {{activation_expiry}}) to set your password and activate your account.

Activation Link:
{{activation_link}}

Getting Started:
1. Open the activation link above and set a strong password (minimum 8 characters).
2. Visit {{portal_url}}/login after activating your account.
3. Sign in using your Login User ID ({{user_id}}) or Employee ID ({{employee_id}}) and your chosen password.

For assistance, please contact {{support_email}}."""

_PLACEHOLDER_TOKEN_RE = re.compile(r'\{\{\s*([a-zA-Z0-9_]+)\s*\}\}')
_HTML_TAG_RE = re.compile(r'<\s*/?\s*[a-zA-Z!][^>]*>')
_DANGEROUS_PATTERN_RE = re.compile(
    r'(javascript\s*:|vbscript\s*:|data\s*:\s*text/html|on[a-z]+\s*=)',
    re.IGNORECASE,
)


class OnboardingEmailService:
    """Manages onboarding email templates, safe rendering, and provider dispatch."""

    @staticmethod
    def _get_mail_config() -> Dict[str, Any]:
        cfg = current_app.config if current_app else {}
        sender_email = str(
            cfg.get('BREVO_SENDER_EMAIL')
            or cfg.get('SUPPORT_EMAIL')
            or os.environ.get('BREVO_SENDER_EMAIL')
            or 'info@antimatrix.co.in'
        ).strip()
        support_email = str(
            cfg.get('SUPPORT_EMAIL')
            or sender_email
            or 'info@antimatrix.co.in'
        ).strip()
        return {
            'brevo_api_key': str(cfg.get('BREVO_API_KEY') or os.environ.get('BREVO_API_KEY') or '').strip(),
            'sender_email': sender_email,
            'sender_name': str(cfg.get('BREVO_SENDER_NAME') or os.environ.get('BREVO_SENDER_NAME') or 'Anti-Matrix').strip(),
            'support_email': support_email,
            'company_website': str(cfg.get('COMPANY_WEBSITE') or 'https://antimatrix.co.in').strip(),
            'portal_url': str(cfg.get('INTERNSHIP_PORTAL_URL') or 'https://intern.antimatrix.co.in').rstrip('/'),
            'smtp_server': str(cfg.get('SMTP_SERVER') or os.environ.get('SMTP_SERVER') or '').strip(),
            'smtp_port': int(cfg.get('SMTP_PORT') or os.environ.get('SMTP_PORT') or 587),
            'smtp_user': str(cfg.get('SMTP_USER') or os.environ.get('SMTP_USER') or '').strip(),
            'smtp_password': str(cfg.get('SMTP_PASSWORD') or os.environ.get('SMTP_PASSWORD') or '').strip(),
            'suppress_send': bool(cfg.get('MAIL_SUPPRESS_SEND', False)),
            'expiry_hours': int(cfg.get('ACTIVATION_TOKEN_EXPIRY_HOURS') or 48),
        }

    @classmethod
    def validate_template_content(cls, subject: str, body_template: str) -> Tuple[bool, str]:
        """
        Validate onboarding email subject and plain-text body template:
        - Reject empty values or CR/LF header injection in subject
        - Reject raw HTML tags and script/URI payloads
        - Reject malformed {{...}} braces or unsupported placeholders
        - Require {{activation_link}} in body_template
        """
        subj = str(subject or '').strip()
        body = str(body_template or '').strip()

        if not subj:
            return False, 'Email subject is required.'
        if len(subj) > 255:
            return False, 'Email subject must be 255 characters or fewer.'
        if '\r' in subj or '\n' in subj:
            return False, 'Email subject cannot contain newline characters.'
        if not body:
            return False, 'Email body template is required.'

        for label, content in (('Subject', subj), ('Email body', body)):
            if _HTML_TAG_RE.search(content) or _DANGEROUS_PATTERN_RE.search(content):
                return False, (
                    f'{label} cannot contain raw HTML tags or executable script patterns. '
                    'Use plain text with supported {{placeholder}} variables.'
                )

            # Verify balanced {{ and }} tokens without unclosed or unexpected single braces
            stripped = _PLACEHOLDER_TOKEN_RE.sub('', content)
            if '{{' in stripped or '}}' in stripped or '{' in stripped or '}' in stripped:
                return False, (
                    f'{label} contains malformed or invalid placeholder syntax. '
                    f'Allowed placeholders: {", ".join("{{" + p + "}}" for p in SUPPORTED_PLACEHOLDERS)}.'
                )

            found_tokens = _PLACEHOLDER_TOKEN_RE.findall(content)
            invalid_tokens = [tok for tok in found_tokens if tok not in SUPPORTED_PLACEHOLDERS]
            if invalid_tokens:
                return False, (
                    f'{label} contains unsupported placeholder(s): '
                    + ', '.join('{{' + t + '}}' for t in sorted(set(invalid_tokens)))
                    + '. Allowed placeholders: '
                    + ', '.join('{{' + p + '}}' for p in SUPPORTED_PLACEHOLDERS)
                    + '.'
                )

        body_tokens = set(_PLACEHOLDER_TOKEN_RE.findall(body))
        if 'activation_link' not in body_tokens:
            return False, 'Email body must include the {{activation_link}} placeholder.'

        return True, ''

    @classmethod
    def get_default_template_dict(cls) -> Dict[str, Any]:
        return {
            'template_key': ONBOARDING_TEMPLATE_KEY,
            'name': 'Employee Onboarding Email Template',
            'subject': DEFAULT_ONBOARDING_SUBJECT,
            'body_template': DEFAULT_ONBOARDING_BODY,
            'is_default': True,
            'supported_placeholders': list(SUPPORTED_PLACEHOLDERS),
            'updated_at': None,
            'updated_by_name': None,
        }

    @classmethod
    def get_active_template(cls) -> Dict[str, Any]:
        """Return saved active Employee Onboarding Email Template, or default if none saved."""
        try:
            rec = OnboardingEmailTemplate.query.filter_by(
                template_key=ONBOARDING_TEMPLATE_KEY,
                is_active=True,
            ).first()
            if rec:
                d = rec.to_dict()
                d['is_default'] = False
                d['supported_placeholders'] = list(SUPPORTED_PLACEHOLDERS)
                return d
        except Exception as exc:
            logger.debug("Using default onboarding email template (DB read note: %s)", exc.__class__.__name__)
        return cls.get_default_template_dict()

    @classmethod
    def save_template(
        cls,
        subject: str,
        body_template: str,
        template_name: Optional[str] = None,
        admin_user: Optional[User] = None,
        raw_ip: Optional[str] = None,
    ) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
        """Validate and persist updated Employee Onboarding Email Template."""
        name_clean = str(template_name or 'Employee Onboarding Email Template').strip()[:120]
        if not name_clean:
            name_clean = 'Employee Onboarding Email Template'
        if _HTML_TAG_RE.search(name_clean) or _DANGEROUS_PATTERN_RE.search(name_clean):
            return False, 'Template name cannot contain HTML tags or script syntax.', None

        subj_clean = str(subject or '').strip()
        body_clean = str(body_template or '').strip()

        ok, err = cls.validate_template_content(subj_clean, body_clean)
        if not ok:
            return False, err, None

        rec = OnboardingEmailTemplate.query.filter_by(template_key=ONBOARDING_TEMPLATE_KEY).first()
        now = datetime.utcnow()
        if not rec:
            rec = OnboardingEmailTemplate(
                template_key=ONBOARDING_TEMPLATE_KEY,
                name=name_clean,
                subject=subj_clean,
                body_template=body_clean,
                is_active=True,
                updated_by_id=admin_user.id if admin_user else None,
                created_at=now,
                updated_at=now,
            )
            db.session.add(rec)
        else:
            rec.name = name_clean
            rec.subject = subj_clean
            rec.body_template = body_clean
            rec.is_active = True
            rec.updated_by_id = admin_user.id if admin_user else rec.updated_by_id
            rec.updated_at = now

        if admin_user:
            db.session.add(AuditLog(
                actor_id=admin_user.id,
                actor_role=admin_user.role,
                action='SAVE_ONBOARDING_EMAIL_TEMPLATE',
                target_entity='onboarding_email_templates',
                target_id=ONBOARDING_TEMPLATE_KEY,
                details_json=json.dumps({'name': name_clean, 'subject_length': len(subj_clean), 'body_length': len(body_clean)}),
                ip_address=raw_ip,
            ))

        db.session.commit()
        data = rec.to_dict()
        data['is_default'] = False
        data['supported_placeholders'] = list(SUPPORTED_PLACEHOLDERS)
        return True, 'Employee Onboarding Email Template saved successfully.', data

    @classmethod
    def restore_default_template(
        cls,
        admin_user: Optional[User] = None,
        raw_ip: Optional[str] = None,
    ) -> Tuple[bool, str, Dict[str, Any]]:
        """Restore the default Employee Onboarding Email Template cleanly."""
        rec = OnboardingEmailTemplate.query.filter_by(template_key=ONBOARDING_TEMPLATE_KEY).first()
        now = datetime.utcnow()
        if rec:
            rec.subject = DEFAULT_ONBOARDING_SUBJECT
            rec.body_template = DEFAULT_ONBOARDING_BODY
            rec.is_active = True
            rec.updated_by_id = admin_user.id if admin_user else rec.updated_by_id
            rec.updated_at = now
        else:
            rec = OnboardingEmailTemplate(
                template_key=ONBOARDING_TEMPLATE_KEY,
                name='Employee Onboarding Email Template',
                subject=DEFAULT_ONBOARDING_SUBJECT,
                body_template=DEFAULT_ONBOARDING_BODY,
                is_active=True,
                updated_by_id=admin_user.id if admin_user else None,
                created_at=now,
                updated_at=now,
            )
            db.session.add(rec)

        if admin_user:
            db.session.add(AuditLog(
                actor_id=admin_user.id,
                actor_role=admin_user.role,
                action='RESTORE_DEFAULT_ONBOARDING_EMAIL_TEMPLATE',
                target_entity='onboarding_email_templates',
                target_id=ONBOARDING_TEMPLATE_KEY,
                details_json=json.dumps({'restored_default': True}),
                ip_address=raw_ip,
            ))

        db.session.commit()
        data = rec.to_dict()
        data['is_default'] = True
        data['supported_placeholders'] = list(SUPPORTED_PLACEHOLDERS)
        return True, 'Default Employee Onboarding Email Template restored.', data

    @staticmethod
    def _substitute_placeholders(template_text: str, values: Dict[str, str], escape_html: bool = False) -> str:
        """Substitute validated placeholders with optional strict HTML escaping."""
        base = html.escape(template_text) if escape_html else template_text

        def _replace(match):
            key = match.group(1)
            raw_val = str(values.get(key, '') or '')
            return html.escape(raw_val) if escape_html else raw_val

        return _PLACEHOLDER_TOKEN_RE.sub(_replace, base)

    @staticmethod
    def normalize_duration_display(raw_duration: Optional[str]) -> str:
        """Normalize raw database duration values (e.g. '1_month', '3_months') for human-readable display."""
        txt = str(raw_duration or '').strip()
        low = txt.lower()
        if '3' in low or 'three' in low:
            return '3 Months'
        if '1' in low or 'one' in low:
            return '1 Month'
        return txt or '1 Month'

    @staticmethod
    def resolve_authoritative_role(offered_role: Optional[str], department: Optional[str] = None) -> str:
        """Resolve authoritative role and internship domain rather than generic 'Internship' placeholder."""
        from app.services.domain_service import DomainService

        role_txt = str(offered_role or '').strip()
        dept_txt = str(department or '').strip()
        generic = {'', 'intern', 'internship', 'engineering & technology', 'general'}
        if role_txt.lower() not in generic:
            canon = DomainService.normalize_domain(dept_txt)
            if canon:
                disp = DomainService.get_display_name(canon)
                if disp.lower() not in role_txt.lower() and canon.lower() not in role_txt.lower():
                    return f"{role_txt} ({disp})"
            return role_txt

        canon, _, _, _ = DomainService.resolve_candidate_domain(dept_txt, role_txt)
        if canon:
            return f"{DomainService.get_display_name(canon)} Intern"
        if dept_txt and dept_txt.lower() not in generic:
            return f"{dept_txt} Intern"
        return 'Intern'

    @classmethod
    def build_onboarding_email(
        cls,
        *,
        candidate_name: str,
        offered_role: str,
        internship_duration: Optional[str],
        candidate_id: str,
        employee_id: str,
        activation_url: str,
        user_id: Optional[str] = None,
        employee_name: Optional[str] = None,
        username: Optional[str] = None,
        department: Optional[str] = None,
        subject_override: Optional[str] = None,
        body_override: Optional[str] = None,
    ) -> Tuple[str, str, str]:
        """
        Build (subject, plain_text_body, html_body) using the active saved template
        (or validated overrides for live admin preview).
        Uses the official Anti-Matrix logo on a clean white header and a two-column
        presentation table; all user-provided values are HTML-escaped and plaintext
        passwords are never exposed.
        """
        mcfg = cls._get_mail_config()
        portal_url = mcfg['portal_url']
        support_email = mcfg['support_email']
        company_website = mcfg['company_website']
        expiry_hours = mcfg['expiry_hours']
        logo_url = f"{portal_url}/static/img/official_logo.png"

        cand_name_clean = str(candidate_name or 'Candidate').strip()
        emp_name_clean = str(employee_name or cand_name_clean or 'Employee').strip()
        role_clean = cls.resolve_authoritative_role(offered_role, department=department)
        duration_clean = cls.normalize_duration_display(internship_duration)
        cand_id_clean = str(candidate_id or '').strip()
        emp_id_clean = str(employee_id or '').strip()
        login_uid_clean = str(user_id or username or emp_id_clean).strip()
        username_clean = str(username or login_uid_clean).strip()
        expiry_label = f"{expiry_hours} hours"

        context: Dict[str, str] = {
            'candidate_name': cand_name_clean,
            'employee_name': emp_name_clean,
            'user_id': login_uid_clean,
            'employee_id': emp_id_clean,
            'internship_role': role_clean,
            'internship_duration': duration_clean,
            'portal_url': portal_url,
            'activation_link': str(activation_url or '').strip(),
            'activation_expiry': expiry_label,
            'support_email': support_email,
        }

        if subject_override is not None and body_override is not None:
            tmpl_subject = str(subject_override).strip()
            tmpl_body = str(body_override).strip()
        else:
            active_tmpl = cls.get_active_template()
            tmpl_subject = str(active_tmpl.get('subject') or DEFAULT_ONBOARDING_SUBJECT).strip()
            tmpl_body = str(active_tmpl.get('body_template') or DEFAULT_ONBOARDING_BODY).strip()

        rendered_subject = cls._substitute_placeholders(tmpl_subject, context, escape_html=False)
        rendered_subject = rendered_subject.replace('\r', ' ').replace('\n', ' ').strip()

        rendered_plain_message = cls._substitute_placeholders(tmpl_body, context, escape_html=False)
        text_body = (
            f"{rendered_plain_message}\n\n"
            f"Onboarding Credentials Summary\n"
            f"Candidate Name       : {cand_name_clean}\n"
            f"Login User ID        : {login_uid_clean}\n"
            f"Employee ID          : {emp_id_clean}\n"
            f"Username             : {username_clean}\n"
            f"Candidate Ref ID     : {cand_id_clean}\n"
            f"Internship Role      : {role_clean}\n"
            f"Internship Duration  : {duration_clean}\n"
            f"Internship Portal URL: {portal_url}\n\n"
            f"Best Regards,\n"
            f"Anti-Matrix Internship Team\n"
            f"{support_email}\n"
            f"{company_website}\n"
        )

        # Strip legacy markdown hyphen bullets from plain-text paragraphs in HTML rendering
        # because structured candidate details appear in the aligned two-column HTML table.
        escaped_body_text = cls._substitute_placeholders(tmpl_body, context, escape_html=True)
        body_blocks = []
        for raw_block in escaped_body_text.split('\n\n'):
            lines = [ln for ln in raw_block.split('\n') if ln.strip()]
            cleaned_lines = [ln[2:].strip() if ln.lstrip().startswith('- ') else ln for ln in lines]
            if cleaned_lines:
                body_blocks.append('<br>'.join(cleaned_lines))

        paragraphs_html = "".join(
            f'<p style="font-size:14px;line-height:1.65;color:#334155;margin:0 0 14px;">{blk}</p>'
            for blk in body_blocks
        )

        e_cand_name = html.escape(cand_name_clean)
        e_role = html.escape(role_clean)
        e_duration = html.escape(duration_clean)
        e_cand_id = html.escape(cand_id_clean)
        e_emp_id = html.escape(emp_id_clean)
        e_user_id = html.escape(login_uid_clean)
        e_username = html.escape(username_clean)
        e_portal = html.escape(portal_url)
        e_activation = html.escape(str(activation_url or '').strip())
        e_expiry = html.escape(expiry_label)
        e_support = html.escape(support_email)
        e_website = html.escape(company_website)
        e_logo_url = html.escape(logo_url)

        html_body = f"""<!DOCTYPE html>
<html lang="en">
<head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1.0"></head>
<body style="margin:0;padding:0;background-color:#f1f5f9;font-family:'Segoe UI',Arial,Helvetica,sans-serif;color:#1e293b;">
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="background-color:#f1f5f9;width:100%;">
    <tr>
      <td align="center" style="padding:28px 14px;">
        <table role="presentation" width="640" cellpadding="0" cellspacing="0" border="0" style="max-width:640px;width:100%;background-color:#ffffff;border-radius:12px;border:1px solid #e2e8f0;overflow:hidden;">
          <!-- Clean White Header with Official Anti-Matrix Logo -->
          <tr>
            <td align="center" style="background-color:#ffffff;padding:28px 32px 22px;border-bottom:1px solid #e2e8f0;">
              <img src="{e_logo_url}" alt="Anti-Matrix Official Logo" width="220" style="display:block;margin:0 auto;width:220px;max-width:100%;height:auto;border:0;">
              <div style="font-size:11px;font-weight:700;color:#475569;margin-top:10px;letter-spacing:0.14em;text-transform:uppercase;">INTERNSHIP PORTAL ONBOARDING</div>
            </td>
          </tr>

          <!-- Main Body -->
          <tr>
            <td style="padding:30px 32px;">
              {paragraphs_html}

              <!-- Aligned Two-Column Onboarding Details Table -->
              <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="width:100%;background-color:#f8fafc;border:1px solid #e2e8f0;border-radius:10px;margin:20px 0 24px;">
                <tr>
                  <td colspan="2" style="padding:14px 18px 10px;font-size:11px;font-weight:700;text-transform:uppercase;letter-spacing:0.08em;color:#475569;border-bottom:1px solid #e2e8f0;">
                    Internship Portal Account Details
                  </td>
                </tr>
                <tr>
                  <td width="42%" style="width:42%;padding:10px 18px;color:#64748b;font-size:13px;font-weight:600;border-bottom:1px solid #e2e8f0;vertical-align:top;">Candidate Name</td>
                  <td width="58%" align="right" style="width:58%;padding:10px 18px;color:#0f172a;font-size:13px;font-weight:700;text-align:right;border-bottom:1px solid #e2e8f0;vertical-align:top;">{e_cand_name}</td>
                </tr>
                <tr>
                  <td width="42%" style="width:42%;padding:10px 18px;color:#64748b;font-size:13px;font-weight:600;border-bottom:1px solid #e2e8f0;vertical-align:top;">Login User ID</td>
                  <td width="58%" align="right" style="width:58%;padding:10px 18px;color:#15803d;font-size:14px;font-weight:800;font-family:'Consolas','Courier New',monospace;text-align:right;border-bottom:1px solid #e2e8f0;vertical-align:top;">{e_user_id}</td>
                </tr>
                <tr>
                  <td width="42%" style="width:42%;padding:10px 18px;color:#64748b;font-size:13px;font-weight:600;border-bottom:1px solid #e2e8f0;vertical-align:top;">Employee ID</td>
                  <td width="58%" align="right" style="width:58%;padding:10px 18px;color:#0f172a;font-size:13px;font-weight:700;font-family:'Consolas','Courier New',monospace;text-align:right;border-bottom:1px solid #e2e8f0;vertical-align:top;">{e_emp_id}</td>
                </tr>
                <tr>
                  <td width="42%" style="width:42%;padding:10px 18px;color:#64748b;font-size:13px;font-weight:600;border-bottom:1px solid #e2e8f0;vertical-align:top;">Username</td>
                  <td width="58%" align="right" style="width:58%;padding:10px 18px;color:#0f172a;font-size:13px;font-weight:600;text-align:right;border-bottom:1px solid #e2e8f0;vertical-align:top;word-break:break-all;">{e_username}</td>
                </tr>
                <tr>
                  <td width="42%" style="width:42%;padding:10px 18px;color:#64748b;font-size:13px;font-weight:600;border-bottom:1px solid #e2e8f0;vertical-align:top;">Application Reference ID</td>
                  <td width="58%" align="right" style="width:58%;padding:10px 18px;color:#0f172a;font-size:13px;font-weight:700;font-family:'Consolas','Courier New',monospace;text-align:right;border-bottom:1px solid #e2e8f0;vertical-align:top;">{e_cand_id}</td>
                </tr>
                <tr>
                  <td width="42%" style="width:42%;padding:10px 18px;color:#64748b;font-size:13px;font-weight:600;border-bottom:1px solid #e2e8f0;vertical-align:top;">Internship Role</td>
                  <td width="58%" align="right" style="width:58%;padding:10px 18px;color:#0f172a;font-size:13px;font-weight:700;text-align:right;border-bottom:1px solid #e2e8f0;vertical-align:top;">{e_role}</td>
                </tr>
                <tr>
                  <td width="42%" style="width:42%;padding:10px 18px;color:#64748b;font-size:13px;font-weight:600;border-bottom:1px solid #e2e8f0;vertical-align:top;">Internship Duration</td>
                  <td width="58%" align="right" style="width:58%;padding:10px 18px;color:#0f172a;font-size:13px;font-weight:700;text-align:right;border-bottom:1px solid #e2e8f0;vertical-align:top;">{e_duration}</td>
                </tr>
                <tr>
                  <td width="42%" style="width:42%;padding:11px 18px;color:#64748b;font-size:13px;font-weight:600;vertical-align:top;">Internship Portal URL</td>
                  <td width="58%" align="right" style="width:58%;padding:11px 18px;font-size:13px;font-weight:700;text-align:right;vertical-align:top;word-break:break-all;"><a href="{e_portal}" style="color:#15803d;text-decoration:none;">{e_portal}</a></td>
                </tr>
              </table>

              <!-- Activation Section -->
              <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="width:100%;margin:22px 0;">
                <tr>
                  <td align="center" style="padding:6px 0 12px;">
                    <a href="{e_activation}" style="display:inline-block;background-color:#15803d;color:#ffffff;font-weight:700;font-size:15px;padding:14px 30px;border-radius:8px;text-decoration:none;">
                      Activate My Account
                    </a>
                  </td>
                </tr>
                <tr>
                  <td align="center" style="font-size:12px;color:#64748b;padding-top:4px;">
                    This single-use activation link expires in {e_expiry}.
                  </td>
                </tr>
              </table>

              <p style="font-size:12px;color:#64748b;line-height:1.55;word-break:break-all;margin:0 0 16px;">
                If the button above does not work, copy and open this fallback activation URL:<br>
                <a href="{e_activation}" style="color:#15803d;">{e_activation}</a>
              </p>

              <p style="font-size:13px;color:#334155;margin:0;">
                Need assistance? Reach us at <a href="mailto:{e_support}" style="color:#15803d;font-weight:600;">{e_support}</a>.
              </p>
            </td>
          </tr>

          <!-- Official Footer -->
          <tr>
            <td align="center" style="background-color:#f8fafc;border-top:1px solid #e2e8f0;padding:18px 32px;text-align:center;font-size:12px;color:#64748b;line-height:1.6;">
              <strong style="color:#0f172a;">Anti-Matrix Internship Team</strong><br>
              <a href="mailto:{e_support}" style="color:#15803d;text-decoration:none;">{e_support}</a> &bull;
              <a href="{e_website}" style="color:#475569;text-decoration:none;">{e_website}</a>
            </td>
          </tr>
        </table>
      </td>
    </tr>
  </table>
</body>
</html>"""

        return rendered_subject, text_body, html_body

    @classmethod
    def preview_template(
        cls,
        subject: Optional[str] = None,
        body_template: Optional[str] = None,
    ) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
        """Validate draft subject/body and render a safe sample preview without sending."""
        active = cls.get_active_template()
        subj = active['subject'] if subject is None else subject
        body = active['body_template'] if body_template is None else body_template

        ok, err = cls.validate_template_content(subj, body)
        if not ok:
            return False, err, None

        mcfg = cls._get_mail_config()
        year = datetime.utcnow().year
        rendered_subj, rendered_txt, rendered_html = cls.build_onboarding_email(
            candidate_name='Priya Sharma',
            employee_name='Priya Sharma',
            offered_role='AI & ML Intern',
            internship_duration='3 Months',
            candidate_id=f'AM-APP-{year}-0001',
            employee_id='AM-INT-0001',
            user_id=f'AIM{year}0001',
            activation_url=f"{mcfg['portal_url']}/activate/sample-single-use-token-preview",
            subject_override=subj,
            body_override=body,
        )
        return True, '', {
            'subject': rendered_subj,
            'text_body': rendered_txt,
            'html_body': rendered_html,
        }

    @classmethod
    def send_via_provider(
        cls,
        *,
        recipient_email: str,
        recipient_name: str,
        subject: str,
        text_body: str,
        html_body: str,
    ) -> Tuple[bool, str, Optional[str]]:
        """
        Dispatch email via configured provider (Brevo API v3 or SMTP relay).
        Only returns True when provider confirms successful acceptance/submission.
        """
        mcfg = cls._get_mail_config()

        if mcfg['suppress_send']:
            sim_id = f"suppressed_{int(datetime.now(timezone.utc).timestamp())}"
            logger.info("Onboarding email dispatch suppressed (MAIL_SUPPRESS_SEND=True).")
            return True, "Suppressed send in test mode", sim_id

        # 1. Brevo Transactional Email API v3
        if mcfg['brevo_api_key']:
            headers = {
                'accept': 'application/json',
                'api-key': mcfg['brevo_api_key'],
                'content-type': 'application/json',
            }
            payload = {
                'sender': {'name': mcfg['sender_name'], 'email': mcfg['sender_email']},
                'to': [{'email': recipient_email.strip().lower(), 'name': recipient_name or recipient_email}],
                'subject': subject,
                'textContent': text_body,
                'htmlContent': html_body,
            }
            try:
                resp = requests.post(BREVO_API_URL, headers=headers, json=payload, timeout=15)
                if resp.status_code in (200, 201, 202):
                    data = resp.json() if resp.text else {}
                    msg_id = data.get('messageId') or f"brevo_{resp.status_code}"
                    return True, 'Onboarding email accepted by Brevo API', msg_id
                return False, f"Email provider error (HTTP {resp.status_code})", None
            except requests.RequestException as exc:
                logger.error("Network error sending onboarding email via Brevo: %s", exc.__class__.__name__)
                return False, f"Network error connecting to email provider: {exc.__class__.__name__}", None

        # 2. SMTP Relay fallback
        if mcfg['smtp_server'] and mcfg['smtp_user'] and mcfg['smtp_password']:
            try:
                msg = MIMEMultipart('alternative')
                msg['From'] = f"{mcfg['sender_name']} <{mcfg['sender_email']}>"
                msg['To'] = recipient_email.strip().lower()
                msg['Subject'] = subject
                msg.attach(MIMEText(text_body, 'plain', 'utf-8'))
                msg.attach(MIMEText(html_body, 'html', 'utf-8'))

                if mcfg['smtp_port'] == 465:
                    with smtplib.SMTP_SSL(mcfg['smtp_server'], mcfg['smtp_port'], timeout=15) as server:
                        server.login(mcfg['smtp_user'], mcfg['smtp_password'])
                        server.send_message(msg)
                else:
                    with smtplib.SMTP(mcfg['smtp_server'], mcfg['smtp_port'], timeout=15) as server:
                        server.ehlo()
                        server.starttls()
                        server.ehlo()
                        server.login(mcfg['smtp_user'], mcfg['smtp_password'])
                        server.send_message(msg)

                msg_id = f"smtp_{int(datetime.now(timezone.utc).timestamp())}"
                return True, 'Onboarding email sent via SMTP', msg_id
            except Exception as exc:
                logger.error("SMTP dispatch error: %s", exc.__class__.__name__)
                return False, f"SMTP email delivery failed: {exc.__class__.__name__}", None

        return False, 'Email provider is not configured (BREVO_API_KEY or SMTP credentials missing).', None

    @classmethod
    def send_activation_email(
        cls,
        *,
        recipient_email: str,
        recipient_name: str,
        offered_role: str,
        internship_duration: Optional[str],
        candidate_id: str,
        employee_id: str,
        activation_url: str,
        user_id: Optional[str] = None,
        username: Optional[str] = None,
        department: Optional[str] = None,
    ) -> Tuple[bool, str, Optional[str]]:
        """Build from saved onboarding template and send candidate activation email without logging secrets."""
        subject, text_body, html_body = cls.build_onboarding_email(
            candidate_name=recipient_name,
            employee_name=recipient_name,
            offered_role=offered_role,
            internship_duration=internship_duration,
            candidate_id=candidate_id,
            employee_id=employee_id,
            user_id=user_id,
            activation_url=activation_url,
            username=username or recipient_email,
            department=department,
        )
        return cls.send_via_provider(
            recipient_email=recipient_email,
            recipient_name=recipient_name,
            subject=subject,
            text_body=text_body,
            html_body=html_body,
        )

    @classmethod
    def verify_provider_connection(cls) -> Dict[str, Any]:
        """
        Read-only verification of configured email provider (Brevo API v3 or SMTP).
        Never exposes API keys or SMTP passwords.
        """
        mcfg = cls._get_mail_config()
        if mcfg['brevo_api_key']:
            headers = {'accept': 'application/json', 'api-key': mcfg['brevo_api_key']}
            try:
                acc_resp = requests.get('https://api.brevo.com/v3/account', headers=headers, timeout=10)
                if acc_resp.status_code != 200:
                    return {
                        'configured': True,
                        'provider': 'Brevo API v3',
                        'connected': False,
                        'sender_email': mcfg['sender_email'],
                        'sender_verified': False,
                        'message': f'Brevo API authentication failed (HTTP {acc_resp.status_code}).',
                    }
                acc_data = acc_resp.json() if acc_resp.text else {}
                senders_resp = requests.get('https://api.brevo.com/v3/senders', headers=headers, timeout=10)
                active_senders = []
                if senders_resp.status_code == 200 and senders_resp.text:
                    active_senders = [
                        (s.get('email') or '').strip().lower()
                        for s in (senders_resp.json().get('senders') or [])
                        if s.get('active')
                    ]
                sender_verified = mcfg['sender_email'].lower() in active_senders
                return {
                    'configured': True,
                    'provider': 'Brevo API v3',
                    'connected': True,
                    'account_email': acc_data.get('email'),
                    'company_name': acc_data.get('companyName'),
                    'sender_email': mcfg['sender_email'],
                    'sender_verified': sender_verified,
                    'message': 'Brevo API connected and sender verified.' if sender_verified else 'Brevo API connected; sender email not active in senders list.',
                }
            except requests.RequestException as exc:
                return {
                    'configured': True,
                    'provider': 'Brevo API v3',
                    'connected': False,
                    'sender_email': mcfg['sender_email'],
                    'sender_verified': False,
                    'message': f'Network error checking Brevo API: {exc.__class__.__name__}',
                }

        if mcfg['smtp_server'] and mcfg['smtp_user'] and mcfg['smtp_password']:
            return {
                'configured': True,
                'provider': 'SMTP Relay',
                'connected': True,
                'sender_email': mcfg['sender_email'],
                'sender_verified': True,
                'message': f"SMTP relay configured ({mcfg['smtp_server']}:{mcfg['smtp_port']}).",
            }

        return {
            'configured': False,
            'provider': 'None',
            'connected': False,
            'sender_email': mcfg['sender_email'],
            'sender_verified': False,
            'message': 'Email provider is not configured (BREVO_API_KEY or SMTP credentials missing).',
        }

    @classmethod
    def send_test_email(
        cls,
        recipient_email: str,
        subject: Optional[str] = None,
        body_template: Optional[str] = None,
        admin_user: Optional[User] = None,
        raw_ip: Optional[str] = None,
    ) -> Tuple[bool, str, Optional[str]]:
        """
        Send a safe sample test email to an admin-specified address using the draft or saved template.
        Never creates database accounts or real activation tokens.
        """
        recip = str(recipient_email or '').strip().lower()
        if not recip or '@' not in recip or '.' not in recip.split('@', 1)[-1]:
            return False, 'Please enter a valid recipient email address for the test email.', None

        ok, err, rendered = cls.preview_template(subject=subject, body_template=body_template)
        if not ok or not rendered:
            return False, err or 'Template validation failed.', None

        test_subject = f"[TEST] {rendered['subject']}"
        sent_ok, sent_msg, provider_id = cls.send_via_provider(
            recipient_email=recip,
            recipient_name=(admin_user.full_name if admin_user else 'Admin Test'),
            subject=test_subject,
            text_body=rendered['text_body'],
            html_body=rendered['html_body'],
        )
        if sent_ok and admin_user:
            db.session.add(AuditLog(
                actor_id=admin_user.id,
                actor_role=admin_user.role,
                action='SEND_TEST_ONBOARDING_EMAIL',
                target_entity='onboarding_email_templates',
                target_id=ONBOARDING_TEMPLATE_KEY,
                details_json=json.dumps({'recipient': recip, 'provider_id': provider_id}),
                ip_address=raw_ip,
            ))
            db.session.commit()
        return sent_ok, sent_msg, provider_id
