import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// The customer chat app is served at /c/ from the dashboard's own dist folder,
// so it ships with the existing deploy and needs no new vhost on the VM.
// Build it AFTER the dashboard (whose build empties frontend/dist).
export default defineConfig({
  base: '/c/',
  plugins: [react()],
  build: { outDir: '../frontend/dist/c', emptyOutDir: true },
  server: {
    port: 5175,
    proxy: {
      '/api': {
        target: process.env.API_TARGET || 'http://127.0.0.1:8001',
        rewrite: (p) => p.replace(/^\/api/, ''),
      },
      '/media': process.env.API_TARGET || 'http://127.0.0.1:8001',
    },
  },
})
