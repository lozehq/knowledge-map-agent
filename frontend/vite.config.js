// vite.config.js — production-grade React build for FastAPI static mount
//
// Key decisions:
// - outDir: 'dist' (FastAPI mounts frontend/dist/ — keep path stable)
// - base: './' so the built index.html uses relative asset paths; this lets
//   FastAPI serve it at any mount point without rewriting URLs.
// - server.proxy: forward /api/* to local FastAPI on :8091 during dev so the
//   frontend dev server can talk to the real backend without CORS dance.
// - JSX: @vitejs/plugin-react handles .jsx automatically; no separate babel.

import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

export default defineConfig({
  plugins: [react()],

  // FastAPI serves `frontend/dist/` at /<mount>/ — relative URLs work everywhere.
  base: './',

  build: {
    outDir: 'dist',
    assetsDir: 'assets',
    sourcemap: false,        // keep dist small; flip to true if a prod bug needs it
    cssCodeSplit: true,
    chunkSizeWarningLimit: 800,
    emptyOutDir: true,
  },

  server: {
    host: '127.0.0.1',
    port: 5173,
    strictPort: true,        // fail fast if 5173 is taken (orphan vite from before)
    proxy: {
      // All API calls go to FastAPI on :8091 (pm2-managed km-chat-backend)
      '/api': {
        target: 'http://127.0.0.1:8091',
        changeOrigin: true,
        // SSE streaming endpoints need this — without it, proxy buffers responses
        // and SSE chunks never reach the browser until connection closes.
        ws: false,
        configure: (proxy) => {
          proxy.on('proxyReq', (proxyReq) => {
            proxyReq.setHeader('X-Forwarded-Host', '127.0.0.1:5173');
          });
        },
      },
      '/static': {
        target: 'http://127.0.0.1:8091',
        changeOrigin: true,
      },
    },
  },

  preview: {
    port: 4173,
    strictPort: true,
  },
});
