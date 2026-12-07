import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

// Dev server on :5173 forwards API calls to the gateway, so the browser stays same-origin.
export default defineConfig({
  plugins: [react()],
  server: { proxy: { "/api": process.env.VITE_API_BASE || "http://localhost:8080" } },
  test: { environment: "jsdom" },
});
