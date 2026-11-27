"""Session-backed ERP token fixtures for disposable test databases."""
from django.utils import timezone
from .integrated_auth import ERPRefreshToken, tokens_for
from .models import ERPSession


def issue_test_access(user):
    session = ERPSession.objects.create(user=user, expires_at=timezone.now() + ERPRefreshToken.lifetime)
    return tokens_for(user, session)['access']
