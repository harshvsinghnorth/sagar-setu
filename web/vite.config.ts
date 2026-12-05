import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// https://vite.dev/config/
export default defineConfig({
  plugins: [react()],
  // MapLibre loads its GeoJSON parser as a worker via `new URL('./maplibre-gl-worker.mjs',
  // import.meta.url)`. Vite's dependency pre-bundling rewrites the import but does not emit
  // that file into node_modules/.vite/deps, so the worker 404s and EVERY GeoJSON source stays
  // unloaded — no PFZ zones, routes, EEZ or IMBL lines ever draw, with no error in the console
  // (found 2026-12-05). Serving maplibre-gl unbundled keeps the relative worker URL valid.
  optimizeDeps: { exclude: ['maplibre-gl'] },
})
