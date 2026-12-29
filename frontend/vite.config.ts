/// <reference types="vitest/config" />
import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  test: { include: ["src/**/*.test.ts"] },
  server: {
    // In development the app calls /api on its own origin and Vite forwards it to FastAPI: no CORS needed.
    proxy: { "/api": "http://localhost:8000" },
  },
});
