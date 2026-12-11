import { defineConfig } from "vite";

export default defineConfig({
  base: "./",
  worker: { format: "es" },
  optimizeDeps: { exclude: ["@relate/relate-wasm"] },
  build: { target: "es2022" },
});
