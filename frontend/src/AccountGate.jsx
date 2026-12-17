import { useEffect, useState } from 'react'
import ExtensionApp from './ExtensionApp'
import { extConfig } from './api/client'

export async function authRequest(path, body, token) {
  const { base } = await extConfig()
  const res = await fetch(`${base}/auth${path}`, {
    method: body === undefined ? 'GET' : 'POST',
    headers: { 'Content-Type': 'application/json', ...(token ? { Authorization: `Bearer ${token}` } : {}) },
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  if (!res.ok) {
    const data = await res.json().catch(() => ({}))
    const error = new Error(data.detail || 'Account request failed. Please retry.')
    error.status = res.status
    throw error
  }
  return res.json()
}

export async function signIn() {
  const { base } = await extConfig()
  const bytes = crypto.getRandomValues(new Uint8Array(48))
  const verifier = Array.from(bytes, b => b.toString(16).padStart(2, '0')).join('')
  const hash = new Uint8Array(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(verifier)))
  const challenge = btoa(String.fromCharCode(...hash)).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '')
  const returned = await chrome.identity.launchWebAuthFlow({ url: `${base}/auth/start?code_challenge=${challenge}`, interactive: true })
  const result = new URL(returned)
  const expected = new URL(chrome.identity.getRedirectURL('account'))
  if (result.origin !== expected.origin || result.pathname !== expected.pathname) throw new Error('Unexpected sign-in redirect.')
  const ticket = new URLSearchParams(result.hash.slice(1)).get('ticket')
  if (!ticket) throw new Error('Sign-in did not complete. Please retry.')
  const session = await authRequest('/exchange', { ticket, verifier })
  await chrome.storage.local.set({ accountSession: session })
  return session
}

export default function AccountGate() {
  const [session, setSession] = useState(null)
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [legacy, setLegacy] = useState(false)
  useEffect(() => {
    let live = true
    let generation = 0
    const load = async () => {
      const current = ++generation
      setLoading(true); setSession(null)
      try {
        const { accountSession } = await chrome.storage.local.get('accountSession')
        if (accountSession?.token) {
          const user = await authRequest('/me', undefined, accountSession.token)
          if (live && current === generation) setSession({ ...accountSession, user })
        }
      } catch (e) {
        if (e.status === 401) await chrome.storage.local.remove('accountSession')
        if (live && current === generation) setError(e.message)
      } finally { if (live && current === generation) setLoading(false) }
    }
    const changed = changes => { if (changes.accountSession) load() }
    chrome.storage.local.get('profileToken').then(v => { if (live) setLegacy(!!v.profileToken) })
    load()
    chrome.storage.onChanged.addListener(changed)
    window.addEventListener('socratic-account-changed', load)
    return () => { live = false; chrome.storage.onChanged.removeListener(changed); window.removeEventListener('socratic-account-changed', load) }
  }, [])
  const login = async () => {
    setBusy(true); setError('')
    try { setSession(await signIn()) } catch (e) { setError(e.message) }
    finally { setBusy(false) }
  }
  const logout = async () => {
    setBusy(true); setError('')
    try {
      await authRequest('/logout', {}, session.token)
      await chrome.storage.local.remove('accountSession')
      setSession(null)
    } catch (e) {
      if (e.status === 401) { await chrome.storage.local.remove('accountSession'); setSession(null) }
      else setError('Could not revoke your session. Check your connection and retry sign-out.')
    } finally { setBusy(false) }
  }
  const importNotes = async () => {
    if (busy || !window.confirm('Move the old installation history into the signed-in account? This can be done once, into an empty account.')) return
    setBusy(true); setError('')
    try {
      const { profileToken } = await chrome.storage.local.get('profileToken')
      await authRequest('/import-profile', { profile_token: profileToken }, session.token)
      await chrome.storage.local.remove('profileToken')
      setLegacy(false)
      window.dispatchEvent(new Event('socratic-account-changed'))
    } catch (e) { setError(e.message) }
    finally { setBusy(false) }
  }
  if (loading) return <main><p>Checking your account…</p></main>
  return <>
    <section className="privacy" aria-label="Account">
      <p>{session ? `Signed in as ${session.user.email}` : 'Sign in to keep your conversations and mistake notebook together across devices.'}</p>
      {error && <p role="alert">{error}</p>}
      <button disabled={busy} onClick={session ? logout : login}>{busy ? 'Please wait…' : session ? 'Sign out' : 'Sign in with Google'}</button>
      {session && legacy && <button disabled={busy} onClick={importNotes}>Import this installation's old notes</button>}
    </section>
    {session && <ExtensionApp key={session.user.id} />}
  </>
}
