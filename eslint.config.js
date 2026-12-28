import js from "@eslint/js";
import globals from "globals";

export default [
  js.configs.recommended,
  {
    files: ["web/**/*.js", "chrome-sync/**/*.js", "toinex/**/*.js"],
    languageOptions: { globals: globals.browser }
  },
  {
    files: ["chrome-sync/worker.js"],
    languageOptions: { globals: { chrome: "readonly" } }
  },
  {
    files: ["chrome-sync/**/*.mjs", "eslint.config.js"],
    languageOptions: { globals: globals.node }
  }
];
