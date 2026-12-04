// src/components/AuthedLayout.jsx — chrome shell for all logged-in pages
//
// Replaces what proto's app-main.jsx did:
//   <div class="app">
//     <div class="app-main">{page}</div>
//     <FloatingNav route navigate role />
//   </div>
//
// Login + Share are public routes and don't render this shell — they have
// their own full-bleed layouts (login-page, share-page).

import { useNavigate, useLocation } from 'react-router-dom';
import { useEffect, useState } from 'react';
import { FloatingNav } from '../_proto_jsx/app-core.jsx';
import { useAuth } from '../state/auth.jsx';

export default function AuthedLayout({ children }) {
  const navigate = useNavigate();
  const location = useLocation();
  const { user } = useAuth();
  const [immersiveResult, setImmersiveResult] = useState(false);

  // Derive screen label so CSS can per-screen tweak (e.g. data-screen-label="home")
  const screenLabel = (location.pathname.split('/')[1] || 'home');
  const showFloatingNav = !immersiveResult;

  useEffect(() => {
    const sync = () => setImmersiveResult(document.body.classList.contains('result-immersive-active'));
    sync();
    const observer = new MutationObserver(sync);
    observer.observe(document.body, { attributes: true, attributeFilter: ['class'] });
    return () => observer.disconnect();
  }, []);

  // FloatingNav still expects a `navigate(path)` callable + `route` string.
  // react-router's useNavigate is already a function with that signature,
  // so we can pass it through. `route` becomes our pathname.
  return (
    <div className="app" data-screen-label={screenLabel}>
      <div className="app-main">
        {children}
      </div>
      {showFloatingNav && (
        <FloatingNav
          route={location.pathname}
          navigate={navigate}
          role={user?.role || 'user'}
          user={user}
        />
      )}
    </div>
  );
}
