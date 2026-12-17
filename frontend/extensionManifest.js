export function deploymentManifest(manifest, rawURL, publicKey) {
  const result = structuredClone(manifest)
  if (rawURL) {
    const url = new URL(rawURL)
    if (url.protocol !== 'https:' && !(url.protocol === 'http:' && ['localhost', '127.0.0.1'].includes(url.hostname))) {
      throw new Error('VITE_API_URL must use HTTPS outside local development.')
    }
    if (url.username || url.password || url.search || url.hash || (url.pathname !== '/' && url.pathname !== '')) {
      throw new Error('VITE_API_URL must be a backend origin without credentials, path, query or fragment.')
    }
    result.host_permissions = [...new Set([
      ...result.host_permissions.filter(permission => !permission.startsWith('http://localhost:')),
      `${url.origin}/*`,
    ])]
  }
  if (publicKey) result.key = publicKey.trim()
  return result
}
