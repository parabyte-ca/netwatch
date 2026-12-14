/// <reference types="vitest/config" />
import react from '@vitejs/plugin-react';
import { readFileSync, writeFileSync } from 'node:fs';
import { defineConfig, type Plugin } from 'vite';

const version: string = JSON.parse(readFileSync('./package.json', 'utf8')).version;

/** Puts the app version into the service worker's cache names. */
function swVersion(): Plugin {
  return {
    name: 'netwatch-sw-version',
    apply: 'build',
    closeBundle() {
      const file = 'dist/sw.js';
      writeFileSync(file, readFileSync(file, 'utf8').replace('__VERSION__', `v${version}`));
    },
  };
}

const api = process.env.NETWATCH_API ?? 'http://127.0.0.1:8090';

export default defineConfig({
  plugins: [react(), swVersion()],
  server: {
    proxy: {
      '/api': api,
      '/health': api,
    },
  },
  build: {
    outDir: 'dist',
    sourcemap: false,
  },
  test: {
    environment: 'jsdom',
    setupFiles: ['./src/test/setup.ts'],
    css: false,
  },
});
