// src/App.jsx — top-level shell: providers + router + protected/public routes
//
// Routing strategy: HashRouter
//   FastAPI mounts frontend/dist/ as StaticFiles, which 404s on any path
//   that isn't a real file. Hash routing keeps everything client-side
//   (URL = /index.html#/whatever) so the static mount keeps working
//   without backend catch-all routing.
//
// Auth strategy: ProtectedRoute wrapper
//   - LoginPage and SharePage are public (no auth required).
//   - All other routes require an authenticated user (any role).
//   - /admin/sources additionally requires user.role === 'admin'.
//   - While AuthProvider hydrates, we block rendering with a tiny
//     loading shell so we don't flash <Login> before /me resolves.

import { HashRouter, Routes, Route, Navigate, useLocation } from 'react-router-dom';

import { AuthProvider, useAuth } from './state/auth.jsx';
import { SettingsProvider } from './state/settings.jsx';
import AuthedLayout from './components/AuthedLayout.jsx';

import LoginPage from './pages/LoginPage.jsx';
import HomePage from './pages/HomePage.jsx';
import HistoryPage from './pages/HistoryPage.jsx';
import ResultPage from './pages/ResultPage.jsx';
import ChatPage from './pages/ChatPage.jsx';
import SharePage from './pages/SharePage.jsx';
import SkillsPage from './pages/SkillsPage.jsx';
import KbPage from './pages/KbPage.jsx';
import SourceProbePage from './pages/SourceProbePage.jsx';
import PolicyGraphPage from './pages/PolicyGraphPage.jsx';
import MePage from './pages/MePage.jsx';
import RegisterPage from './pages/RegisterPage.jsx';
import AdminHomePage from './pages/AdminHomePage.jsx';
import AdminUsersPage from './pages/AdminUsersPage.jsx';
import AdminUsagePage from './pages/AdminUsagePage.jsx';
import AgentRuntimeShowcase from './_design_drafts/agent-runtime/AgentRuntimeShowcase.jsx';

function HydrationGate({ children }) {
  const { hydrated } = useAuth();
  if (!hydrated) {
    // Minimal loading state during /auth/me bootstrap. Uses tokens so it
    // respects current theme. Kept inline to avoid an extra component file
    // for what is effectively a 200-millisecond visual.
    return (
      <div style={{
        minHeight: '100vh',
        display: 'grid',
        placeItems: 'center',
        background: 'var(--bg-base)',
        color: 'var(--text-tertiary)',
        fontFamily: 'var(--font-sans)',
        fontSize: 13,
      }}>
        正在加载…
      </div>
    );
  }
  return children;
}

function ProtectedRoute({ children, requireAdmin = false }) {
  const { user } = useAuth();
  const location = useLocation();
  if (!user) {
    // Preserve where they were trying to go so login can bounce back.
    const next = encodeURIComponent(location.pathname + location.search);
    return <Navigate to={`/login?next=${next}`} replace />;
  }
  if (requireAdmin && user.role !== 'admin') {
    return <Navigate to="/" replace />;
  }
  // Wrap authed pages with the AuthedLayout (FloatingNav + .app/.app-main shell)
  return <AuthedLayout>{children}</AuthedLayout>;
}

function AppRoutes() {
  return (
    <HydrationGate>
      <Routes>
        {/* Public routes ---------------------------------------------- */}
        <Route path="/login" element={<LoginPage />} />
        <Route path="/register" element={<RegisterPage />} />
        <Route path="/share/:token" element={<SharePage />} />
        <Route path="/__designs/agent-runtime" element={<AgentRuntimeShowcase />} />

        {/* Authenticated routes --------------------------------------- */}
        <Route path="/"             element={<ProtectedRoute><HomePage /></ProtectedRoute>} />
        <Route path="/history"      element={<ProtectedRoute><HistoryPage /></ProtectedRoute>} />
        <Route path="/result/:jobId" element={<ProtectedRoute><ResultPage /></ProtectedRoute>} />
        <Route path="/chat"         element={<ProtectedRoute><ChatPage /></ProtectedRoute>} />
        <Route path="/chat/:sessId" element={<ProtectedRoute><ChatPage /></ProtectedRoute>} />
        <Route path="/skills"       element={<ProtectedRoute><SkillsPage /></ProtectedRoute>} />
        <Route path="/skills/:skillId" element={<ProtectedRoute><SkillsPage /></ProtectedRoute>} />
        <Route path="/kb"           element={<ProtectedRoute><KbPage /></ProtectedRoute>} />
        <Route path="/policy-graph" element={<ProtectedRoute><PolicyGraphPage /></ProtectedRoute>} />
        <Route path="/me"           element={<ProtectedRoute><MePage /></ProtectedRoute>} />

        {/* Admin-only ------------------------------------------------- */}
        <Route path="/admin" element={
          <ProtectedRoute requireAdmin><AdminHomePage /></ProtectedRoute>
        } />
        <Route path="/admin/sources" element={
          <ProtectedRoute requireAdmin><SourceProbePage /></ProtectedRoute>
        } />
        <Route path="/admin/users" element={
          <ProtectedRoute requireAdmin><AdminUsersPage /></ProtectedRoute>
        } />
        <Route path="/admin/usage" element={
          <ProtectedRoute requireAdmin><AdminUsagePage /></ProtectedRoute>
        } />

        {/* Catch-all → home ------------------------------------------- */}
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
    </HydrationGate>
  );
}

export default function App() {
  // Provider order: settings outer (no deps), auth inner (uses api/client
  // which has no dep on settings). Both can be at the same level —
  // the only constraint is they must wrap <HashRouter> so hooks like
  // useAuth/useSettings are accessible inside route components.
  return (
    <SettingsProvider>
      <AuthProvider>
        <HashRouter>
          <AppRoutes />
        </HashRouter>
      </AuthProvider>
    </SettingsProvider>
  );
}
