"""Shared test configuration for ANTI MATRIX portal test suites."""
from config import Config


class TestConfig(Config):
    TESTING = True
    WTF_CSRF_ENABLED = False
    RESTRICT_TEMP_FEE_TO_TEST_ACCOUNT = False
    COMPLETION_GST_PERCENT = 0.0
    SQLALCHEMY_DATABASE_URI = 'sqlite:///:memory:'
    SQLALCHEMY_ENGINE_OPTIONS = {}
    SECRET_KEY = 'test-secret-key-do-not-use-in-production'
    SESSION_COOKIE_SECURE = False
    REMEMBER_COOKIE_SECURE = False
