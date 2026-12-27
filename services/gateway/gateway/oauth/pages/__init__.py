"""Login, consent and error pages."""
from .consent import consent_page
from .error import error_page
from .login import login_page

__all__ = ["consent_page", "error_page", "login_page"]
