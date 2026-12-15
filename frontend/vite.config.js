import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

export default defineConfig({
  base: './',  // relative asset URLs: the portal mounts the app under /vendor-reconciliation/
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:5000',
        changeOrigin: true,
        rewrite: (path) => '/vendor-reconciliation' + path,  // dev only: matches dev_server.py
      },
    },
  },
});
