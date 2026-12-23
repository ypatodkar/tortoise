// The standalone results site for GitHub Pages: `npm run build:results`, then
// `node scripts/results-data.mjs` adds the benchmark data. RESULTS_BASE is the site's path.
import { defineConfig } from "vite";

export default defineConfig({
  base: process.env.RESULTS_BASE || "/tortoise/",
  define: { "import.meta.env.VITE_RESULTS_STATIC": JSON.stringify("1") },
  build: {
    outDir: "dist-results",
    emptyOutDir: true,
    rollupOptions: { input: "results.html" },
  },
});
