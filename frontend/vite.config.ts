import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

const api = process.env.SENTINEL_API ?? 'http://localhost:8000'

export default defineConfig({
  plugins: [react()],
  worker: { format: 'es' },
  build: {
    // MapLibre + deck.gl are ~2 MB on their own; they load only on routes that render a map.
    chunkSizeWarningLimit: 2500,
  },
  server: {
    proxy: {
      '/api': api,
      '/ws': { target: api.replace(/^http/, 'ws'), ws: true },
    },
  },
})
