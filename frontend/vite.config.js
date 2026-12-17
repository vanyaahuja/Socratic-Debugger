import { defineConfig, loadEnv } from 'vite'
import { readFileSync, writeFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { deploymentManifest } from './extensionManifest.js'
import react from '@vitejs/plugin-react'

export default defineConfig(({ mode }) => {
  const env = { ...loadEnv(mode, process.cwd(), 'VITE_'), ...process.env }
  return {
    plugins: [react(), {
      name: 'configure-extension-backend',
      closeBundle() {
        const manifest = JSON.parse(readFileSync(resolve('public/manifest.json'), 'utf8'))
        writeFileSync(resolve('dist/manifest.json'), JSON.stringify(
          deploymentManifest(manifest, env.VITE_API_URL, env.VITE_EXTENSION_PUBLIC_KEY), null, 2) + '\n')
      },
    }],
    // Relative asset URLs so the same build works as a packaged extension page.
    base: './',
    build: { target: 'chrome114' },
    server: {
      port: 5173,
      // Cloud IDEs (Codespaces, Gitpod) proxy the dev server from outside the
      // container -- bind to all interfaces, not just 127.0.0.1, or the
      // forwarded URL will fail to connect. Harmless for local dev too.
      host: true,
    },
  }
})
