"""OIDC account verification and opaque, revocable application sessions."""
import hashlib
import os
import secrets
from datetime import datetime, timedelta
from urllib.parse import urlsplit

import httpx
import jwt
from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError
from models import AccountSession, User


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def settings():
    keys = ('OIDC_ISSUER', 'OIDC_CLIENT_ID', 'OIDC_CLIENT_SECRET', 'OIDC_REDIRECT_URI', 'AUTH_EXTENSION_REDIRECT_URI')
    cfg = {k: os.getenv(k, '').strip() for k in keys}
    if not all(cfg.values()):
        raise HTTPException(503, 'Account sign-in is not configured on the backend.')
    for key in ('OIDC_ISSUER', 'OIDC_REDIRECT_URI', 'AUTH_EXTENSION_REDIRECT_URI'):
        u = urlsplit(cfg[key])
        if u.scheme != 'https' and not (u.scheme == 'http' and u.hostname in ('localhost', '127.0.0.1')):
            raise HTTPException(503, 'Account URLs require HTTPS (except local development).')
        if u.query or u.fragment or u.username:
            raise HTTPException(503, 'Account URLs must not contain credentials, queries or fragments.')
    return cfg


def discovery(cfg):
    try:
        r = httpx.get(cfg['OIDC_ISSUER'].rstrip('/') + '/.well-known/openid-configuration', timeout=10)
        r.raise_for_status()
        data = r.json()
        if data['issuer'] != cfg['OIDC_ISSUER']:
            raise ValueError('issuer')
        for key in ('authorization_endpoint', 'token_endpoint', 'jwks_uri'):
            if urlsplit(data[key]).scheme != 'https':
                raise ValueError('HTTPS required')
        return data
    except Exception:
        raise HTTPException(503, 'The identity provider is unavailable or misconfigured.') from None


def verify_identity(raw, cfg, metadata, nonce):
    # Fixed algorithm allowlist: never accept a token's choice of algorithm.
    try:
        key = jwt.PyJWKClient(metadata['jwks_uri'], timeout=10).get_signing_key_from_jwt(raw).key
        claims = jwt.decode(raw, key, algorithms=['RS256'], audience=cfg['OIDC_CLIENT_ID'],
                            issuer=cfg['OIDC_ISSUER'], options={'require': ['exp', 'iat', 'sub', 'iss', 'aud', 'nonce']})
        if not secrets.compare_digest(claims['nonce'], nonce) or not claims['sub']:
            raise ValueError('nonce')
        if claims.get('azp', cfg['OIDC_CLIENT_ID']) != cfg['OIDC_CLIENT_ID']:
            raise ValueError('authorized party')
        if not isinstance(claims.get('email'), str) or claims.get('email_verified') is not True:
            raise ValueError('verified email required')
        return claims
    except Exception:
        raise HTTPException(401, 'Sign-in could not be verified. Please start again.') from None


def account(db, issuer, claims):
    identity = digest(issuer + '\n' + claims['sub'])
    user = db.query(User).filter_by(auth_identity=identity).first()
    if user is None:
        user = User(auth_identity=identity, name=claims.get('name', claims['email'])[:120], email=claims['email'][:320])
        db.add(user)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            user = db.query(User).filter_by(auth_identity=identity).one()
    return user


def issue_session(db, user):
    token = secrets.token_urlsafe(48)
    db.add(AccountSession(token_hash=digest(token), user_id=user.id,
                          expires_at=datetime.utcnow() + timedelta(days=7)))
    db.commit()
    return token


def session_user(db, authorization):
    if not authorization or not authorization.startswith('Bearer '):
        raise HTTPException(401, 'Sign in to your account.')
    row = db.query(AccountSession).filter_by(token_hash=digest(authorization[7:])).first()
    if row is None or row.expires_at <= datetime.utcnow():
        raise HTTPException(401, 'Your session expired. Sign in again.')
    return row.user
