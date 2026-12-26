import os
import urllib.parse
import socket
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / '.env')


def normalize_database_url(raw_url: str) -> str:
    """
    Safely parses and normalizes database connection strings for SQLAlchemy & Supabase.
    - Normalizes 'postgres://' to 'postgresql://'.
    - Handles unencoded special characters in passwords (e.g. '@', ':', '#', '%', '+').
    - Handles Supabase IPv6 direct URLs by routing through IPv4 Supabase pooler if needed.
    - Prevents double-encoding.
    """
    if not raw_url:
        return raw_url
    url = raw_url.strip()
    if url.startswith('postgres://'):
        url = 'postgresql://' + url[len('postgres://'):]
    if not url.startswith('postgresql://'):
        return url
    
    scheme, remainder = url.split('://', 1)
    if '@' in remainder:
        # Split on the LAST '@' to isolate host[:port]/database from user:password
        auth_part, host_part = remainder.rsplit('@', 1)
        if ':' in auth_part:
            username, password = auth_part.split(':', 1)
        else:
            username, password = auth_part, ''
        
        # Unquote first to avoid double-encoding pre-encoded components
        username = urllib.parse.unquote(username)
        password = urllib.parse.unquote(password)
        
        host = host_part
        port = 5432
        db_and_query = 'postgres'
        
        if '/' in host_part:
            host_and_port, db_and_query = host_part.split('/', 1)
        else:
            host_and_port = host_part
            
        if ':' in host_and_port:
            host, port_str = host_and_port.split(':', 1)
            try:
                port = int(port_str)
            except ValueError:
                port = 5432
        else:
            host = host_and_port

        # Supabase Direct IPv6 to Pooler IPv4 deterministic translation:
        # Supabase direct hosts (db.*.supabase.co) only resolve to IPv6, which causes
        # 30-40 second TCP connection timeouts on IPv4 serverless/Vercel functions.
        # Deterministically rewrite to the Supabase IPv4 connection pooler without blocking DNS lookups.
        if host.startswith('db.') and host.endswith('.supabase.co'):
            project_ref = host[3:-len('.supabase.co')]
            host = 'aws-0-ap-south-1.pooler.supabase.com'
            if not username.endswith(f'.{project_ref}'):
                username = f"{username}.{project_ref}" if username else f"postgres.{project_ref}"

        # RFC 3986 percent-encode user and password
        encoded_username = urllib.parse.quote(username, safe='')
        encoded_password = urllib.parse.quote(password, safe='')
        
        url = f"{scheme}://{encoded_username}:{encoded_password}@{host}:{port}/{db_and_query}"
    return url


class Config:
    SECRET_KEY = os.environ.get('SECRET_KEY', 'anti-matrix-super-secret-key-2026-production')
    
    # Handle database URL for Supabase / PostgreSQL / SQLite
    raw_db_url = os.environ.get('DATABASE_URL') or os.environ.get('SUPABASE_DATABASE_URL')
    if raw_db_url:
        SQLALCHEMY_DATABASE_URI = normalize_database_url(raw_db_url)
        is_sqlite = SQLALCHEMY_DATABASE_URI.startswith('sqlite')
        SQLALCHEMY_ENGINE_OPTIONS = {
            'pool_pre_ping': True,
        }
        if not is_sqlite:
            SQLALCHEMY_ENGINE_OPTIONS.update({
                'pool_recycle': 300,
                'pool_size': 5,
                'max_overflow': 10,
                'pool_timeout': 10,
                'connect_args': {
                    'connect_timeout': 5,
                    'keepalives': 1,
                    'keepalives_idle': 30,
                    'keepalives_interval': 5,
                    'keepalives_count': 3,
                }
            })
    else:
        is_serverless = bool(
            os.environ.get('VERCEL') or
            os.environ.get('VERCEL_ENV') or
            os.environ.get('VERCEL_REGION') or
            os.environ.get('AWS_LAMBDA_FUNCTION_NAME') or
            os.environ.get('LAMBDA_TASK_ROOT') or
            str(BASE_DIR).startswith('/var/task')
        )
        if is_serverless:
            import tempfile
            instance_dir = Path(tempfile.gettempdir()) / 'antimatrix' / 'instance'
        else:
            instance_dir = BASE_DIR / 'instance'
        try:
            os.makedirs(instance_dir, exist_ok=True)
        except OSError:
            import tempfile
            instance_dir = Path(tempfile.gettempdir()) / 'antimatrix' / 'instance'
            try:
                os.makedirs(instance_dir, exist_ok=True)
            except OSError:
                pass
        SQLALCHEMY_DATABASE_URI = f"sqlite:///{instance_dir / 'antimatrix.db'}"
        SQLALCHEMY_ENGINE_OPTIONS = {}
    
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    
    # Supabase API Integration (Optional REST / Client Integration)
    SUPABASE_URL = os.environ.get('SUPABASE_URL', '')
    SUPABASE_KEY = os.environ.get('SUPABASE_SERVICE_ROLE_KEY') or os.environ.get('SUPABASE_KEY', '')
    SUPABASE_SERVICE_ROLE_KEY = os.environ.get('SUPABASE_SERVICE_ROLE_KEY', '')
    SUPABASE_ANON_KEY = os.environ.get('SUPABASE_ANON_KEY', '')
    
    # Upload storage (environment-aware: writable temp storage on serverless/Vercel; local repo paths on dev/Render)
    is_serverless = bool(
        os.environ.get('VERCEL') or
        os.environ.get('VERCEL_ENV') or
        os.environ.get('VERCEL_REGION') or
        os.environ.get('AWS_LAMBDA_FUNCTION_NAME') or
        os.environ.get('LAMBDA_TASK_ROOT') or
        str(BASE_DIR).startswith('/var/task')
    )
    if is_serverless:
        import tempfile
        _default_upload = str(Path(tempfile.gettempdir()) / 'antimatrix' / 'uploads')
        _default_video = str(Path(tempfile.gettempdir()) / 'antimatrix' / 'uploads' / 'videos')
        _env_upload = os.environ.get('UPLOAD_FOLDER')
        if not _env_upload or 'app/static/uploads' in _env_upload.replace('\\', '/') or _env_upload.startswith('/var/task'):
            UPLOAD_FOLDER = _default_upload
        else:
            UPLOAD_FOLDER = _env_upload
        _env_video = os.environ.get('VIDEO_UPLOAD_FOLDER')
        if not _env_video or 'uploads/videos' in _env_video.replace('\\', '/') or _env_video.startswith('/var/task'):
            VIDEO_UPLOAD_FOLDER = _default_video
        else:
            VIDEO_UPLOAD_FOLDER = _env_video
    else:
        _default_upload = str(BASE_DIR / 'app' / 'static' / 'uploads')
        _default_video = str(BASE_DIR / 'instance' / 'uploads' / 'videos')
        UPLOAD_FOLDER = os.environ.get('UPLOAD_FOLDER', _default_upload)
        VIDEO_UPLOAD_FOLDER = os.environ.get('VIDEO_UPLOAD_FOLDER', _default_video)
    MAX_VIDEO_SIZE_MB = int(os.environ.get('MAX_VIDEO_SIZE_MB', 100))
    ALLOWED_VIDEO_EXTENSIONS = {'mp4', 'mov', 'webm'}
    MAX_CONTENT_LENGTH = int(os.environ.get('MAX_CONTENT_LENGTH', 120 * 1024 * 1024)) # 120 MB
    
    # Base URL & Timezone
    BASE_URL = os.environ.get('BASE_URL', 'http://localhost:5050')
    APP_TIMEZONE = os.environ.get('APP_TIMEZONE', 'UTC')

    # Security & Session Management
    SESSION_COOKIE_NAME = os.environ.get('SESSION_COOKIE_NAME', 'anti_matrix_session')
    REMEMBER_COOKIE_NAME = os.environ.get('REMEMBER_COOKIE_NAME', 'anti_matrix_remember')
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = 'Lax'
    SESSION_COOKIE_PATH = '/'
    # Host-only cookies for intern.antimatrix.co.in by default to prevent cross-subdomain bleeding
    SESSION_COOKIE_DOMAIN = os.environ.get('SESSION_COOKIE_DOMAIN', None)
    REMEMBER_COOKIE_DOMAIN = os.environ.get('REMEMBER_COOKIE_DOMAIN', None)
    REMEMBER_COOKIE_PATH = '/'
    # Enforce secure cookies in production/HTTPS while allowing dev/testing
    _cookie_secure_env = os.environ.get('SESSION_COOKIE_SECURE')
    if _cookie_secure_env is not None:
        SESSION_COOKIE_SECURE = _cookie_secure_env.strip().lower() in ('1', 'true', 'yes')
    else:
        SESSION_COOKIE_SECURE = os.environ.get('FLASK_ENV') == 'production' or not os.environ.get('FLASK_DEBUG', '1') == '1'
    REMEMBER_COOKIE_HTTPONLY = True
    REMEMBER_COOKIE_SECURE = SESSION_COOKIE_SECURE
    REMEMBER_COOKIE_DURATION = 60 * 60 * 24 * 7 # 7 days

    # Primary Administrator Configuration
    ADMIN_EMAIL = os.environ.get('ADMIN_EMAIL', 'admin@antimatrix.ai').strip()
    ADMIN_PASSWORD = os.environ.get('ADMIN_PASSWORD', 'Admin@AntiMatrix2026!')

    # Cashfree Payment Gateway Settings
    CASHFREE_APP_ID = os.environ.get('CASHFREE_APP_ID', '').strip()
    CASHFREE_SECRET_KEY = os.environ.get('CASHFREE_SECRET_KEY', '').strip()
    CASHFREE_ENV = os.environ.get('CASHFREE_ENV', 'TEST').strip().upper()  # 'TEST' (sandbox) or 'PROD' (production)
    CASHFREE_API_VERSION = os.environ.get('CASHFREE_API_VERSION', '2023-08-01').strip()
    CASHFREE_WEBHOOK_SECRET = os.environ.get('CASHFREE_WEBHOOK_SECRET', '').strip()

    # Post-Internship Completion Fee Configuration (Base Fee + 18% GST)
    COMPLETION_FEE_1_MONTH = float(os.environ.get('COMPLETION_FEE_1_MONTH', '199.00'))
    COMPLETION_FEE_3_MONTH = float(os.environ.get('COMPLETION_FEE_3_MONTH', '499.00'))
    COMPLETION_GST_PERCENT = float(os.environ.get('COMPLETION_GST_PERCENT', '18.00'))

    # Two-Application Payment Architecture: Anti-Matrix External Payment Handoff
    USE_EXTERNAL_PAYMENT_HANDOFF = os.environ.get('USE_EXTERNAL_PAYMENT_HANDOFF', 'true').strip().lower() in ('1', 'true', 'yes', 'on')
    INTERNSHIP_REQUIRE_PRODUCTION_PAYMENT = os.environ.get('INTERNSHIP_REQUIRE_PRODUCTION_PAYMENT', 'false').strip().lower() in ('1', 'true', 'yes', 'on')
    RESTRICT_TEMP_FEE_TO_TEST_ACCOUNT = os.environ.get('RESTRICT_TEMP_FEE_TO_TEST_ACCOUNT', 'false').strip().lower() in ('1', 'true', 'yes', 'on')
    TEST_PAYMENT_ALLOWED_EMAILS = [
        e.strip().lower() for e in os.environ.get('TEST_PAYMENT_ALLOWED_EMAILS', 'test.completion@antimatrix.co.in').split(',') if e.strip()
    ]
    TEST_PAYMENT_ALLOWED_USER_IDS = [
        u.strip().upper() for u in os.environ.get('TEST_PAYMENT_ALLOWED_USER_IDS', '').split(',') if u.strip()
    ]
    EXTERNAL_PAYMENT_SECRET = os.environ.get('EXTERNAL_PAYMENT_SECRET', 'antimatrix-ext-pay-secret-2026-production-v1').strip()
    MAIN_WEBSITE_PAYMENT_URL = os.environ.get('MAIN_WEBSITE_PAYMENT_URL', 'https://antimatrix.co.in/payment/internship').strip()
    EXTERNAL_HANDOFF_EXPIRY_MINUTES = int(os.environ.get('EXTERNAL_HANDOFF_EXPIRY_MINUTES', '10'))
    ALLOWLISTED_RETURN_URL = os.environ.get('ALLOWLISTED_RETURN_URL', 'https://intern.antimatrix.co.in/documents').strip()

    # Assessment Site Integration (Server-to-Server API Client)
    ASSESSMENT_SITE_URL = os.environ.get('ASSESSMENT_SITE_URL', 'https://assessment.antimatrix.co.in').rstrip('/')
    ASSESSMENT_API_KEY = os.environ.get('ASSESSMENT_API_KEY', '').strip()
    ASSESSMENT_SYNC_SECRET = os.environ.get('ASSESSMENT_SYNC_SECRET', '').strip()
    ASSESSMENT_API_TIMEOUT = int(os.environ.get('ASSESSMENT_API_TIMEOUT', '10'))
    ASSESSMENT_OFFER_CANDIDATES_ENDPOINT = os.environ.get('ASSESSMENT_OFFER_CANDIDATES_ENDPOINT', '/api/v1/offer-issued-candidates').strip()

    # Onboarding Email Delivery & Activation Link Settings
    BREVO_API_KEY = os.environ.get('BREVO_API_KEY', '').strip()
    BREVO_SENDER_EMAIL = os.environ.get('BREVO_SENDER_EMAIL', os.environ.get('SENDER_EMAIL', 'info@antimatrix.co.in')).strip()
    BREVO_SENDER_NAME = os.environ.get('BREVO_SENDER_NAME', 'Anti-Matrix').strip()
    SMTP_SERVER = os.environ.get('SMTP_SERVER', '').strip()
    _smtp_port_raw = str(os.environ.get('SMTP_PORT', '587')).strip()
    SMTP_PORT = int(_smtp_port_raw) if _smtp_port_raw.isdigit() else 587
    SMTP_USER = os.environ.get('SMTP_USER', '').strip()
    SMTP_PASSWORD = os.environ.get('SMTP_PASSWORD', '').strip()
    SUPPORT_EMAIL = os.environ.get('SUPPORT_EMAIL', os.environ.get('BREVO_SENDER_EMAIL', 'info@antimatrix.co.in')).strip()
    COMPANY_WEBSITE = os.environ.get('COMPANY_WEBSITE', 'https://antimatrix.co.in').strip()
    INTERNSHIP_PORTAL_URL = os.environ.get('INTERNSHIP_PORTAL_URL', 'https://intern.antimatrix.co.in').rstrip('/')
    ACTIVATION_TOKEN_EXPIRY_HOURS = int(os.environ.get('ACTIVATION_TOKEN_EXPIRY_HOURS', '48'))
    MAIL_SUPPRESS_SEND = os.environ.get('MAIL_SUPPRESS_SEND', 'false').strip().lower() in ('1', 'true', 'yes')

