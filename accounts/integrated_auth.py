"""ERP JWT sessions isolated from the existing HR/marketing token login."""
from datetime import timedelta
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework import serializers
from rest_framework.authentication import BaseAuthentication, get_authorization_header
from rest_framework.exceptions import AuthenticationFailed
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import AnonRateThrottle
from rest_framework.views import APIView
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.tokens import Token
from .models import User, ERPSession


class ERPAccessToken(Token):
    token_type = 'erp_access'
    lifetime = timedelta(minutes=15)


class ERPRefreshToken(Token):
    token_type = 'erp_refresh'
    lifetime = timedelta(days=1)


def tokens_for(user, session):
    payload = {'user_id': str(user.pk), 'session_id': str(session.pk), 'scope': 'erp'}
    access, refresh = ERPAccessToken(), ERPRefreshToken()
    for key, value in payload.items():
        access[key] = refresh[key] = value
    session.refresh_jti = refresh['jti']
    session.save(update_fields=['refresh_jti'])
    return {'access': str(access), 'refresh': str(refresh)}


class ERPAuthentication(BaseAuthentication):
    def authenticate_header(self, request):
        return 'Bearer'

    def authenticate(self, request):
        header = get_authorization_header(request).split()
        if not header:
            return None
        if len(header) != 2 or header[0].lower() != b'bearer':
            raise AuthenticationFailed('Use an ERP bearer token.')
        try:
            token = ERPAccessToken(header[1].decode())
            if token.get('scope') != 'erp':
                raise AuthenticationFailed('Invalid ERP token scope.')
            session = ERPSession.objects.select_related('user', 'user__assigned_role').get(
                pk=token['session_id'], user_id=token['user_id'], revoked=False,
                expires_at__gt=timezone.now(), user__is_active=True,
            )
            if not session.user.effective_role:
                raise AuthenticationFailed('Your ERP role is inactive.')
        except (TokenError, UnicodeError, KeyError, ValueError, ERPSession.DoesNotExist):
            raise AuthenticationFailed('ERP session expired. Please sign in again.')
        return session.user, token


class ERPLoginThrottle(AnonRateThrottle):
    scope = 'erp_login'


class ERPLoginView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [ERPLoginThrottle]

    def get_authenticate_header(self, request):
        return 'Bearer'

    def post(self, request):
        from .views import UserSerializer
        username, password = request.data.get('username', ''), request.data.get('password', '')
        if not isinstance(username, str) or not isinstance(password, str):
            raise serializers.ValidationError({'detail': 'Enter a username/email and password.'})
        candidates = User.objects.filter(Q(username__iexact=username.strip()) | Q(email__iexact=username.strip())).distinct()
        user = candidates.first() if candidates.count() == 1 else None
        if user is None:
            User().set_password(password)
        if user is None or not user.check_password(password) or not user.is_active or not user.effective_role:
            raise AuthenticationFailed('No active ERP account found with the given credentials.')
        session = ERPSession.objects.create(user=user, expires_at=timezone.now() + ERPRefreshToken.lifetime)
        return Response({**tokens_for(user, session), 'user': UserSerializer(user).data})


class ERPRefreshView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [ERPLoginThrottle]

    def get_authenticate_header(self, request):
        return 'Bearer'

    @transaction.atomic
    def post(self, request):
        try:
            refresh = ERPRefreshToken(request.data.get('refresh', ''))
            if refresh.get('scope') != 'erp':
                raise AuthenticationFailed('Invalid ERP refresh token.')
            session = ERPSession.objects.select_for_update().select_related('user').get(
                pk=refresh['session_id'], user_id=refresh['user_id'], refresh_jti=refresh['jti'],
                revoked=False, expires_at__gt=timezone.now(), user__is_active=True,
            )
            if not session.user.effective_role:
                raise AuthenticationFailed('Your ERP role is inactive.')
        except (TokenError, KeyError, ValueError, TypeError, ERPSession.DoesNotExist):
            raise AuthenticationFailed('ERP session expired. Please sign in again.')
        return Response(tokens_for(session.user, session))


class ERPLogoutView(APIView):
    authentication_classes = [ERPAuthentication]
    permission_classes = [IsAuthenticated]

    def post(self, request):
        ERPSession.objects.filter(pk=request.auth['session_id'], user=request.user).update(revoked=True)
        return Response(status=204)
