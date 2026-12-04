// 2026-05-08 Phase E2 (Bug #13): ESLint flat config for React 18 + Vite + JSX.
//
// 设计原则:
//   - 用 flat config (eslint.config.js, ESLint 9+ 推荐)
//   - React + react-hooks 插件覆盖核心 React 风险
//   - 真错误 (no-debugger / no-undef / hooks rules) = error, 风格类降 warn
//   - lint script 加 --max-warnings 给 baseline 容忍 (避免历史代码塞满)

import js from '@eslint/js';
import react from 'eslint-plugin-react';
import reactHooks from 'eslint-plugin-react-hooks';
import globals from 'globals';

export default [
  {
    ignores: [
      'dist/**',
      'node_modules/**',
      '_design_refs/**',
      'src/_proto/**',
      'src/_proto_jsx/**',
      'src/templates/**',  // HTML/inline templates, 不适合 ESLint
      'public/**',
      'scripts/lint.mjs',  // 老自定义 lint, 跳过
    ],
  },
  {
    files: ['src/**/*.{js,jsx,mjs}', 'test/**/*.{js,mjs}'],
    languageOptions: {
      ecmaVersion: 2024,
      sourceType: 'module',
      globals: {
        ...globals.browser,
        ...globals.node,
      },
      parserOptions: {
        ecmaFeatures: { jsx: true },
      },
    },
    plugins: {
      react,
      'react-hooks': reactHooks,
    },
    settings: {
      react: { version: '18.3' },
    },
    rules: {
      ...js.configs.recommended.rules,
      ...react.configs.recommended.rules,

      // React 17+ JSX runtime 自动 import
      'react/react-in-jsx-scope': 'off',
      'react/jsx-uses-react': 'off',
      'react/prop-types': 'off',

      // === 真错误 (error) ===
      'no-debugger': 'error',
      'no-undef': 'error',
      'react-hooks/rules-of-hooks': 'error',
      'no-cond-assign': ['error', 'except-parens'],

      // === 风格类 (warn) ===
      'react-hooks/exhaustive-deps': 'warn',
      'no-unused-vars': ['warn', {
        argsIgnorePattern: '^_',
        varsIgnorePattern: '^_',
        caughtErrors: 'none',
      }],
      'no-empty': ['warn', { allowEmptyCatch: true }],
      'no-constant-condition': ['warn', { checkLoops: false }],
      'react/no-unescaped-entities': 'warn',
      'react/display-name': 'off',

      // === 历史代码遗留, 降 warn 不阻塞 lint ===
      // regex 里转义 \\" / \' 不影响功能, 只是 ESLint 的风格洁癖
      'no-useless-escape': 'warn',
      // Number(tc?.index) 这种, ESLint 保守报但不真崩
      'no-unsafe-optional-chaining': 'warn',
    },
  },
];
