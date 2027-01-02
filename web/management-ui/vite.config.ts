import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  base: "/manage/",
  plugins: [react()],
  build: {
    outDir: "../management",
    emptyOutDir: true,
    sourcemap: false,
    rollupOptions: {
      output: {
        manualChunks: {
          antd: ["antd", "@ant-design/icons"],
        },
      },
    },
  },
  server: {
    proxy: {
      "/manage/api": "http://127.0.0.1:8765",
    },
  },
});
