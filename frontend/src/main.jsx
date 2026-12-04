// src/main.jsx — React entry point
//
// Imports order matters for CSS cascade:
//   tokens (vars) → app (layout) → pages (route shells) → extras (overlays)
//   → rich-blocks (markdown render bits) → animations (keyframes)
// app.css references tokens, pages.css references app+tokens, etc.

import React from 'react';
import { createRoot } from 'react-dom/client';
import App from './App.jsx';

import './styles/tokens.css';
import './styles/app.css';
import './styles/pages.css';
import './styles/extras.css';
import './styles/rich-blocks.css';
import './styles/animations.css';

createRoot(document.getElementById('root')).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>
);
