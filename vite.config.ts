import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// Dev only: Vite proxies /api to the FastAPI app. In the one-process mode (npm run build &&
// npm start) the Python app serves the bundle and /api from the same origin.
export default defineConfig({
  plugins: [react()],
  // No `data:` URIs: the CSP's img-src and font-src are 'self' only.
  build: { assetsInlineLimit: 0 },
  server: {
    host: '127.0.0.1',
    proxy: { '/api': { target: 'http://127.0.0.1:8000' } },
  },
})
