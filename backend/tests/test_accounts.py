from datetime import datetime, timedelta
import pytest
from test_extension_api import client, fresh, H, body
from database.db import SessionLocal
from models import User, LoginAttempt, AccountSession
from services.account_auth import account, issue_session, digest
from api.accounts import challenge


def login(email='one@example.test', subject='one'):
    with SessionLocal() as db:
        user = account(db, 'https://issuer.example.test', {'sub': subject, 'email': email})
        return issue_session(db, user), user.id


def test_accounts_stable_across_devices_and_not_email(client):
    a, uid = login()
    b, same = login()
    c, other = login(subject='different')
    assert uid == same and other != uid and a != b
    for token in (a, b):
        assert client.get('/auth/me', headers={'Authorization': 'Bearer ' + token}).json()['id'] == uid


def test_no_anonymous_fallback_and_practice_routes_disabled(client, monkeypatch):
    monkeypatch.delenv('AUTH_ALLOW_LEGACY', raising=False)
    assert client.get('/ext/journal', headers=H()).status_code == 401
    assert client.get('/ext/journal', headers={**H(), 'Authorization': 'Bearer forged'}).status_code == 401
    assert client.get('/users/1/progress').status_code == 404


def test_logout_revokes_only_current_device_and_expiry(client):
    a, _ = login(); b, _ = login()
    h = {'Authorization': 'Bearer ' + a}
    assert client.post('/auth/logout', headers=h).status_code == 200
    assert client.get('/auth/me', headers=h).status_code == 401
    assert client.get('/auth/me', headers={'Authorization': 'Bearer ' + b}).status_code == 200
    with SessionLocal() as db:
        db.query(AccountSession).filter_by(token_hash=digest(b)).update({'expires_at': datetime.utcnow() - timedelta(seconds=1)})
        db.commit()
    assert client.get('/auth/me', headers={'Authorization': 'Bearer ' + b}).status_code == 401


def test_ticket_pkce_and_single_use(client):
    _, uid = login()
    verifier = 'v' * 64; ticket = 't' * 64
    with SessionLocal() as db:
        db.add(LoginAttempt(state_hash='state', nonce='', oidc_verifier='', extension_challenge=challenge(verifier),
            expires_at=datetime.utcnow() + timedelta(minutes=1), ticket_hash=digest(ticket), user_id=uid))
        db.commit()
    assert client.post('/auth/exchange', json={'ticket': ticket, 'verifier': 'x' * 64}).status_code == 401
    result = client.post('/auth/exchange', json={'ticket': ticket, 'verifier': verifier})
    assert result.status_code == 200 and result.json()['user']['id'] == uid
    assert client.post('/auth/exchange', json={'ticket': ticket, 'verifier': verifier}).status_code == 401


def test_import_preserves_notes_and_invalidates_old_token(client):
    assert client.post('/ext/analyze', headers=H(), json=body()).status_code == 200
    token, _ = login(); auth = {'Authorization': 'Bearer ' + token}
    assert client.post('/auth/import-profile', headers=auth, json={'profile_token': 'a' * 40}).status_code == 200
    assert len(client.get('/ext/journal', headers=auth).json()) == 1
    assert client.post('/auth/import-profile', headers=auth, json={'profile_token': 'a' * 40}).status_code == 404
    other, _ = login(subject='other')
    assert client.get('/ext/journal', headers={'Authorization': 'Bearer ' + other}).json() == []


def test_unconfigured_login_fails_closed(client, monkeypatch):
    monkeypatch.delenv('OIDC_CLIENT_SECRET', raising=False)
    assert client.get('/auth/start', params={'code_challenge': 'x' * 43}).status_code == 503
    assert client.get('/auth/start', params={'code_challenge': 'short'}).status_code == 422


def test_real_signature_claim_validation(monkeypatch):
    import jwt
    from cryptography.hazmat.primitives.asymmetric import rsa
    from services.account_auth import verify_identity
    from fastapi import HTTPException
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    cfg = {'OIDC_CLIENT_ID': 'client', 'OIDC_ISSUER': 'https://issuer.example.test'}
    class Keys:
        def __init__(self, *a, **kw): pass
        def get_signing_key_from_jwt(self, raw):
            class Public: pass
            value = Public(); value.key = key.public_key(); return value
    monkeypatch.setattr(jwt, 'PyJWKClient', Keys)
    now = datetime.utcnow()
    claims = dict(sub='stable', iss=cfg['OIDC_ISSUER'], aud='client', nonce='nonce',
        iat=now, exp=now + timedelta(minutes=1), email='a@example.test', email_verified=True)
    def verify(data, signing_key=key, algorithm='RS256'):
        return verify_identity(jwt.encode(data, signing_key, algorithm=algorithm), cfg, {'jwks_uri': 'https://keys.example.test'}, 'nonce')
    assert verify(claims)['sub'] == 'stable'
    for patch in ({'aud': 'attacker'}, {'iss': 'https://wrong.example.test'}, {'nonce': 'wrong'},
                  {'email_verified': False}, {'exp': now - timedelta(seconds=5)}, {'azp': 'wrong'}):
        with pytest.raises(HTTPException): verify({**claims, **patch})
    with pytest.raises(HTTPException): verify(claims, rsa.generate_private_key(public_exponent=65537, key_size=2048))
    with pytest.raises(HTTPException): verify(claims, 'secret', 'HS256')


def test_browser_callback_state_and_handoff(client, monkeypatch):
    import api.accounts as routes
    from urllib.parse import urlsplit, parse_qs
    cfg = dict(OIDC_ISSUER='https://issuer.example.test', OIDC_CLIENT_ID='client', OIDC_CLIENT_SECRET='secret',
        OIDC_REDIRECT_URI='https://backend.example.test/auth/callback', AUTH_EXTENSION_REDIRECT_URI='https://extension.example.test/account')
    monkeypatch.setattr(routes, 'settings', lambda: cfg)
    monkeypatch.setattr(routes, 'discovery', lambda c: {'authorization_endpoint': 'https://issuer.example.test/authorize', 'token_endpoint': 'https://issuer.example.test/token'})
    monkeypatch.setattr(routes, 'verify_identity', lambda *a: {'sub': 'one', 'email': 'one@example.test'})
    class Response:
        def raise_for_status(self): pass
        def json(self): return {'id_token': 'verified-by-test-double'}
    monkeypatch.setattr(routes.httpx, 'post', lambda *a, **kw: Response())
    start = client.get('/auth/start', params={'code_challenge': challenge('v' * 64)}, follow_redirects=False)
    assert start.status_code == 307
    state = parse_qs(urlsplit(start.headers['location']).query)['state'][0]
    assert client.get('/auth/callback', params={'state': 'wrong', 'code': 'code'}).status_code == 400
    result = client.get('/auth/callback', params={'state': state, 'code': 'code'}, follow_redirects=False)
    assert result.status_code == 307
    target = urlsplit(result.headers['location'])
    assert target.hostname == 'extension.example.test'
    ticket = parse_qs(target.fragment)['ticket'][0]
    assert 'token=' not in result.headers['location']
    assert client.get('/auth/callback', params={'state': state, 'code': 'code'}).status_code == 400
    assert client.post('/auth/exchange', json={'ticket': ticket, 'verifier': 'v' * 64}).status_code == 200
