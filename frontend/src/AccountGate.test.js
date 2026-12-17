import test, { before, after } from 'node:test'
import assert from 'node:assert/strict'
import { webcrypto } from 'node:crypto'
import { createServer } from 'vite'

let server, signIn
before(async () => {
  server = await createServer({ server: { middlewareMode: true, watch: null, ws: false }, appType: 'custom' })
  signIn = (await server.ssrLoadModule('/src/AccountGate.jsx')).signIn
})
after(async () => { await server.close() })

test('sign-in exchanges a PKCE-bound ticket and stores only the application session', async () => {
  let saved, sent, authorizationURL
  globalThis.chrome = {
    storage: { local: { get: async () => ({ apiBase: 'https://backend.example.test' }), set: async v => { saved = v } } },
    identity: { getRedirectURL: () => 'https://extension.example.test/account', launchWebAuthFlow: async ({ url }) => {
      authorizationURL = new URL(url)
      return 'https://extension.example.test/account#ticket=one-time'
    } },
  }
  const original = globalThis.fetch
  globalThis.fetch = async (url, options) => {
    assert.equal(url, 'https://backend.example.test/auth/exchange')
    sent = JSON.parse(options.body)
    return { ok: true, json: async () => ({ token: 'session', user: { id: 1 } }) }
  }
  try {
    await signIn()
    assert.equal(sent.ticket, 'one-time')
    const bytes = await webcrypto.subtle.digest('SHA-256', new TextEncoder().encode(sent.verifier))
    assert.equal(authorizationURL.searchParams.get('code_challenge'), Buffer.from(bytes).toString('base64url'))
    assert.equal(saved.accountSession.token, 'session')
    chrome.identity.launchWebAuthFlow = async () => 'https://attacker.example.test/account#ticket=wrong'
    await assert.rejects(signIn(), /Unexpected sign-in redirect/)
    chrome.identity.launchWebAuthFlow = async () => { throw new Error('Cancelled') }
    await assert.rejects(signIn(), /Cancelled/)
  } finally { globalThis.fetch = original; delete globalThis.chrome }
})
