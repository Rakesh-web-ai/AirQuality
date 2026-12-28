from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta, timezone

import jwt
from django.conf import settings
from django.contrib.auth import get_user_model
from ninja.security import APIKeyHeader, HttpBearer, SessionAuth

from airquality.models import APIKey

User = get_user_model()


def _hash_key(raw_key: str) -> str:
    return hashlib.sha256(raw_key.encode('utf-8')).hexdigest()


def create_token_pair(user) -> dict[str, str | int]:
    """Generate short-lived JWT access token and longer-lived refresh token."""
    now = datetime.now(timezone.utc)
    access_ttl = settings.JWT_ACCESS_MINUTES * 60
    refresh_ttl = settings.JWT_REFRESH_DAYS * 86400

    access_payload = {
        'sub': str(user.id),
        'username': user.username,
        'type': 'access',
        'iat': int(now.timestamp()),
        'exp': int((now + timedelta(seconds=access_ttl)).timestamp()),
    }
    refresh_payload = {
        'sub': str(user.id),
        'username': user.username,
        'type': 'refresh',
        'iat': int(now.timestamp()),
        'exp': int((now + timedelta(seconds=refresh_ttl)).timestamp()),
    }
    return {
        'access_token': jwt.encode(access_payload, settings.SECRET_KEY, algorithm='HS256'),
        'refresh_token': jwt.encode(refresh_payload, settings.SECRET_KEY, algorithm='HS256'),
        'token_type': 'bearer',
        'expires_in': access_ttl,
    }


def decode_jwt_token(token: str, expected_type: str = 'access'):
    """Verify JWT signature, expiry, and token type; return active User or None."""
    try:
        payload = jwt.decode(token, settings.SECRET_KEY, algorithms=['HS256'])
    except jwt.PyJWTError:
        return None

    if payload.get('type') != expected_type:
        return None

    user_id = payload.get('sub')
    if not user_id:
        return None

    return User.objects.filter(id=user_id, is_active=True).first()


def create_api_key_for_user(user, name: str) -> tuple[APIKey, str]:
    """Create a hashed API key record and return (model_instance, plaintext_once)."""
    raw_key = f'aq_live_{secrets.token_urlsafe(32)}'
    obj = APIKey.objects.create(
        user=user,
        name=name.strip(),
        prefix=raw_key[:12],
        key_hash=_hash_key(raw_key),
        is_active=True,
    )
    return obj, raw_key


def authenticate_api_key(raw_key: str):
    """Authenticate a client API key by SHA-256 digest without storing plaintext keys."""
    if not raw_key:
        return None
    digest = _hash_key(raw_key.strip())
    api_key = (
        APIKey.objects.select_related('user')
        .filter(key_hash=digest, is_active=True, user__is_active=True)
        .first()
    )
    if api_key is None:
        return None
    APIKey.objects.filter(id=api_key.id).update(last_used_at=datetime.now(timezone.utc))
    return api_key.user


class JWTBearerAuth(HttpBearer):
    """Authenticates Authorization: Bearer <jwt> requests."""

    def authenticate(self, request, token: str):
        return decode_jwt_token(token, expected_type='access')


class APIKeyHeaderAuth(APIKeyHeader):
    """Authenticates X-API-Key: <key> requests."""

    param_name = 'X-API-Key'

    def authenticate(self, request, key: str):
        return authenticate_api_key(key)


class DjangoSessionAuth(SessionAuth):
    """Authenticates logged-in Django session users (for dashboard browser requests)."""


MULTI_AUTH = [JWTBearerAuth(), APIKeyHeaderAuth(), DjangoSessionAuth()]


def authenticate_http_request(request):
    """Resolve authenticated User from Bearer JWT, X-API-Key, query token, or Django session."""
    auth_header = request.headers.get('Authorization', '')
    if auth_header.lower().startswith('bearer '):
        user = decode_jwt_token(auth_header[7:].strip(), expected_type='access')
        if user is not None:
            return user

    api_key = request.headers.get('X-API-Key', '').strip()
    if api_key:
        user = authenticate_api_key(api_key)
        if user is not None:
            return user

    query_token = request.GET.get('token', '').strip()
    if query_token:
        user = decode_jwt_token(query_token, expected_type='access')
        if user is not None:
            return user

    session_user = getattr(request, 'user', None)
    if session_user is not None and session_user.is_authenticated:
        return session_user

    return None
