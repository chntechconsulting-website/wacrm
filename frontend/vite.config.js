import { resolve } from 'node:path'
import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// Serves the separate Super Admin entry at /superadmin in local development.
// Every request under that prefix returns admin.html, so direct links and
// browser refreshes behave like the production admin domain (try_files).
function superAdminDevEntry() {
  return {
    name: 'superadmin-dev-entry',
    configureServer(server) {
      server.middlewares.use((req, _res, next) => {
        const path = (req.url || '').split('?')[0]
        if (path === '/superadmin' || path.startsWith('/superadmin/')) {
          req.url = '/admin.html'
        }
        next()
      })
    },
  }
}

// Local overrides let a disposable demo backend run beside the normal dev
// server without changing the default production-development behavior.
const apiTarget = process.env.VITE_API_TARGET || 'http://127.0.0.1:8000'
const wsTarget = apiTarget.replace(/^http/, 'ws')

// https://vite.dev/config/
export default defineConfig({
  plugins: [react(), superAdminDevEntry()],
  build: {
    rollupOptions: {
      input: {
        // Company CRM (https://wapluscrm.in)
        main: resolve(__dirname, 'index.html'),
        // Super Admin platform console (https://admin.wapluscrm.in)
        admin: resolve(__dirname, 'admin.html'),
      },
    },
  },
  server: {
    port: 5173,
    proxy: {
      '/api': {
        target: apiTarget,
        changeOrigin: true
      },
      '/uploads': {
        target: apiTarget,
        changeOrigin: true
      },
      '/ws': {
        target: wsTarget,
        ws: true
      }
    }
  }
})
