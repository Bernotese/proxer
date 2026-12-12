import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// The production build is served by the FastAPI backend from backend/proxer/static.
export default defineConfig({
  plugins: [react()],
  build: { outDir: '../backend/proxer/static', emptyOutDir: true },
  server: { proxy: { '/api': 'http://127.0.0.1:8080' } },
})
