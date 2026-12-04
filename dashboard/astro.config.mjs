import tailwindcss from "@tailwindcss/vite";
import { defineConfig } from "astro/config";
import { fileURLToPath } from "node:url";

// A static build served by the Vahak server. Its Content-Security-Policy allows
// no inline script or style, so nothing may be inlined into the page.
export default defineConfig({
  output: "static",
  outDir: "../src/vahak/dashboard/static",
  build: { inlineStylesheets: "never" },
  devToolbar: { enabled: false },
  vite: {
    plugins: [tailwindcss()],
    resolve: { alias: { "@": fileURLToPath(new URL("./src", import.meta.url)) } },
    build: { assetsInlineLimit: 0 },
    // For `npm run dev` against a server on this machine.
    server: { proxy: { "/api": "http://127.0.0.1:8000" } },
  },
});
