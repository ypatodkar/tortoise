// The standalone results site for GitHub Pages: `npm run build:results`, then
// `node scripts/results-data.mjs` adds the benchmark data. RESULTS_BASE is the site's path: "/" at
// its own domain (tortoise.ypatodkar.com), "/tortoise/" at a github.io project address.
import { defineConfig } from "vite";

export default defineConfig({
  base: process.env.RESULTS_BASE || "/",
  define: { "import.meta.env.VITE_RESULTS_STATIC": JSON.stringify("1") },
  build: {
    outDir: "dist-results",
    emptyOutDir: true,
    rollupOptions: { input: "results.html" },
  },
});
