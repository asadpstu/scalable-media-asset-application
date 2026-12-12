import js from "@eslint/js";
import reactHooks from "eslint-plugin-react-hooks";
import globals from "globals";
import tseslint from "typescript-eslint";

export default tseslint.config(
  { ignores: ["dist"] },
  {
    extends: [js.configs.recommended, ...tseslint.configs.recommended],
    files: ["src/**/*.{ts,tsx}"],
    languageOptions: { ecmaVersion: 2022, globals: { ...globals.browser, ...globals.vitest } },
    plugins: { "react-hooks": reactHooks },
    rules: {
      ...reactHooks.configs.recommended.rules,
      "@typescript-eslint/no-unused-vars": ["error", { argsIgnorePattern: "^_" }],
      // Feature modules talk to the backend only through their typed api.ts
      "no-restricted-globals": ["error", { name: "localStorage", message: "Tokens stay in sessionStorage (see app/useSession.ts)." }],
      "no-restricted-properties": [
        "error",
        { object: "window", property: "localStorage", message: "Only shared/lib/preferences.ts may use localStorage, and only for UI preferences." },
      ],
    },
  },
  // Layers: app -> features -> entities -> shared. Imports only point down; features
  // never import each other (shared building blocks live in entities/).
  {
    files: ["src/features/**/*.{ts,tsx}"],
    rules: {
      "no-restricted-imports": ["error", { patterns: [
        { group: ["@/app/*", "@/features/*"], message: "A feature may use entities/ and shared/ only; move shared pieces to entities/." },
        { group: ["../*"], message: "Use @/ imports across folders; relative imports stay inside the feature." },
      ] }],
    },
  },
  {
    files: ["src/entities/**/*.{ts,tsx}"],
    rules: {
      "no-restricted-imports": ["error", { patterns: [
        { group: ["@/app/*", "@/features/*"], message: "Entities may depend on shared/ and other entities only." },
      ] }],
    },
  },
  {
    files: ["src/shared/**/*.{ts,tsx}"],
    rules: {
      "no-restricted-imports": ["error", { patterns: [
        { group: ["@/app/*", "@/features/*", "@/entities", "@/entities/*"], message: "shared/ is domain-free: it must not import app, features or entities." },
      ] }],
    },
  },
);
