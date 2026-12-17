"""Browser OIDC login with single-use state, nonce, PKCE and extension handoff."""
import base64
import hashlib
import secrets
from datetime import datetime, timedelta
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, Depends, HTTPException, Header
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy import delete, update
from sqlalchemy.orm import Session
from database.db import get_db
from models import LoginAttempt, AccountSession
from services.account_auth import settings, discovery, verify_identity, account, issue_session, digest, session_user

router = APIRouter(prefix='/auth', tags=['accounts'])


def challenge(value):
    return base64.urlsafe_b64encode(hashlib.sha256(value.encode()).digest()).decode().rstrip('=')


@router.get('/start')
def start(code_challenge: str, db: Session = Depends(get_db)):
    import re
    if not re.fullmatch(r'[A-Za-z0-9_-]{43}', code_challenge):
        raise HTTPException(422, 'Invalid login challenge.')
    from api.leetcode import rate_limit
    rate_limit(0, "login", 20)
    cfg = settings(); metadata = discovery(cfg)
    state, nonce, verifier = (secrets.token_urlsafe(48) for _ in range(3))
    db.query(LoginAttempt).filter(LoginAttempt.expires_at < datetime.utcnow()).delete()
    db.add(LoginAttempt(state_hash=digest(state), nonce=nonce, oidc_verifier=verifier,
                        extension_challenge=code_challenge, expires_at=datetime.utcnow() + timedelta(minutes=5)))
    db.commit()
    query = urlencode(dict(client_id=cfg['OIDC_CLIENT_ID'], redirect_uri=cfg['OIDC_REDIRECT_URI'],
        response_type='code', scope='openid email profile', state=state, nonce=nonce,
        code_challenge=challenge(verifier), code_challenge_method='S256', prompt='select_account'))
    return RedirectResponse(metadata['authorization_endpoint'] + '?' + query, headers={'Cache-Control': 'no-store'})


@router.get('/callback')
def callback(state: str = '', code: str = '', error: str = '', db: Session = Depends(get_db)):
    cfg = settings()
    row = db.query(LoginAttempt).filter_by(state_hash=digest(state)).first()
    if row is None or row.expires_at <= datetime.utcnow() or row.ticket_hash:
        raise HTTPException(400, 'Login expired or was already used. Start again.')
    # Consume before network calls; callback replay cannot issue another session.
    claimed = db.execute(delete(LoginAttempt).where(LoginAttempt.state_hash == row.state_hash))
    nonce, verifier, ext_challenge = row.nonce, row.oidc_verifier, row.extension_challenge
    db.commit()
    if claimed.rowcount != 1 or error or not code:
        raise HTTPException(400, 'Sign-in cancelled or already used.')
    metadata = discovery(cfg)
    try:
        response = httpx.post(metadata['token_endpoint'], data=dict(grant_type='authorization_code',
            code=code, redirect_uri=cfg['OIDC_REDIRECT_URI'], client_id=cfg['OIDC_CLIENT_ID'],
            client_secret=cfg['OIDC_CLIENT_SECRET'], code_verifier=verifier), timeout=10)
        response.raise_for_status()
        raw = response.json()['id_token']
    except Exception:
        raise HTTPException(401, 'The provider could not complete sign-in. Start again.') from None
    claims = verify_identity(raw, cfg, metadata, nonce)
    user = account(db, cfg['OIDC_ISSUER'], claims)
    ticket = secrets.token_urlsafe(48)
    db.add(LoginAttempt(state_hash=digest(secrets.token_urlsafe(48)), nonce='', oidc_verifier='',
        extension_challenge=ext_challenge, ticket_hash=digest(ticket), user_id=user.id,
        expires_at=datetime.utcnow() + timedelta(seconds=60)))
    db.commit()
    # Only a one-time, PKCE-bound ticket crosses the browser redirect, never a session token.
    return RedirectResponse(cfg['AUTH_EXTENSION_REDIRECT_URI'] + '#ticket=' + ticket,
        headers={'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer'})


class Exchange(BaseModel):
    ticket: str = Field(min_length=40, max_length=128)
    verifier: str = Field(min_length=43, max_length=128, pattern=r'^[A-Za-z0-9_-]+$')


@router.post('/exchange')
def exchange(payload: Exchange, db: Session = Depends(get_db)):
    row = db.query(LoginAttempt).filter_by(ticket_hash=digest(payload.ticket)).first()
    if row is None or row.expires_at <= datetime.utcnow() or not secrets.compare_digest(challenge(payload.verifier), row.extension_challenge):
        raise HTTPException(401, 'Invalid or expired login ticket.')
    user_id = row.user_id
    claimed = db.execute(delete(LoginAttempt).where(LoginAttempt.state_hash == row.state_hash))
    db.commit()
    if claimed.rowcount != 1:
        raise HTTPException(401, 'Login ticket was already used.')
    from models import User
    user = db.get(User, user_id)
    return {'token': issue_session(db, user), 'user': {'id': user.id, 'email': user.email, 'name': user.name}}


@router.get('/me')
def me(authorization: str | None = Header(default=None), db: Session = Depends(get_db)):
    user = session_user(db, authorization)
    return {'id': user.id, 'email': user.email, 'name': user.name}


@router.post('/logout')
def logout(authorization: str | None = Header(default=None), db: Session = Depends(get_db)):
    session_user(db, authorization)
    db.query(AccountSession).filter_by(token_hash=digest(authorization[7:])).delete()
    db.commit()
    return {'signed_out': True}


class ImportProfile(BaseModel):
    profile_token: str = Field(min_length=32, max_length=128, pattern=r'^[A-Za-z0-9_-]+$')


@router.post('/import-profile')
def import_profile(payload: ImportProfile, authorization: str | None = Header(default=None), db: Session = Depends(get_db)):
    from models import User, Session as TutorSession, RevisionJournal, MistakeObservation, ConceptProgress
    user = session_user(db, authorization)
    source = db.query(User).filter_by(token_hash=digest(payload.profile_token), auth_identity=None).first()
    if source is None:
        raise HTTPException(404, 'No unclaimed history was found for this installation.')
    # First-login import only. Do not overwrite or merge conflicting journals.
    for model in (TutorSession, RevisionJournal, MistakeObservation, ConceptProgress):
        if db.query(model).filter_by(user_id=user.id).first():
            raise HTTPException(409, 'Your account already has history. Automatic import would risk conflicts; no notes were changed.')
    claimed = db.execute(update(User).where(User.id == source.id, User.token_hash == digest(payload.profile_token),
        User.auth_identity.is_(None)).values(token_hash=None))
    if claimed.rowcount != 1:
        db.rollback()
        raise HTTPException(409, 'This history has already been claimed.')
    for model in (TutorSession, RevisionJournal, MistakeObservation, ConceptProgress):
        db.query(model).filter_by(user_id=source.id).update({'user_id': user.id}, synchronize_session=False)
    db.commit()
    return {'imported': True}
