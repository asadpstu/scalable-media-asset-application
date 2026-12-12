import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

export default defineConfig({
  plugins: [react()],
  resolve: { alias: { "@": decodeURIComponent(new URL("./src", import.meta.url).pathname) } },
  server: {
    // `npm run dev` against the local stack's gateway
    proxy: { "/api": "http://localhost:8000", "/health": "http://localhost:8000" },
  },
  build: {
    // maps are generated for error tooling but never shipped or referenced from the bundle
    sourcemap: "hidden",
    rollupOptions: {
      // long-lived vendor chunks: app deploys don't invalidate the cached React/icon bundles
      output: {
        manualChunks: (id: string) =>
          id.includes("node_modules/lucide-react") ? "icons" : /node_modules\/(react|react-dom|scheduler)\//.test(id) ? "react" : undefined,
      },
    },
  },
  test: {
    environment: "node",
    globals: true,
    include: ["src/**/*.test.ts"],
  },
});
