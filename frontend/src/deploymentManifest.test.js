import test from 'node:test'
import assert from 'node:assert/strict'
import { deploymentManifest } from '../extensionManifest.js'

const source = { host_permissions: ['https://leetcode.com/problems/*', 'http://localhost:8000/*'] }
test('hosted build permits exactly the configured backend without modifying the source', () => {
  assert.deepEqual(deploymentManifest(source, 'https://backend.example.test').host_permissions,
    ['https://leetcode.com/problems/*', 'https://backend.example.test/*'])
  assert.equal(source.host_permissions[1], 'http://localhost:8000/*')
  assert.equal(deploymentManifest(source).host_permissions[1], 'http://localhost:8000/*')
})
test('rejects insecure, credential-bearing or non-origin deployment addresses', () => {
  for (const value of ['http://backend.example.test', 'https://user:password@backend.example.test', 'https://backend.example.test/path', 'https://backend.example.test?token=private']) {
    assert.throws(() => deploymentManifest(source, value))
  }
})
