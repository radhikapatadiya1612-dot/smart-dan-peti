import React, { useState, useEffect } from 'react';
import { AuthProvider, useAuth } from './context/AuthContext';
import { NotificationProvider } from './context/NotificationContext';
import CountingDashboard from './pages/CountingDashboard';
import OnlinePaymentsPage from './pages/OnlinePaymentsPage';
import AdminAuthPage from './pages/AdminAuthPage';
import MobileCameraScanner from './pages/MobileCameraScanner';
import {
  Landmark,
  LogOut,
  ShieldCheck,
  Banknote,
  CreditCard,
  UserPlus,
  Sparkles,
  Layers,
  Calendar,
  Camera
} from 'lucide-react';
import './App.css';

function MainApp() {
  const { user, logout } = useAuth();
  const [activeTab, setActiveTab] = useState('counting'); // 'counting' | 'online' | 'scanner'
  const [isScannerRoute, setIsScannerRoute] = useState(() => {
    return (
      window.location.pathname === '/scanner' ||
      window.location.hash === '#scanner' ||
      new URLSearchParams(window.location.search).get('mode') === 'scanner'
    );
  });

  useEffect(() => {
    // Clear any obsolete slate/dark mode settings
    localStorage.removeItem('sdp_theme_mode');
    document.documentElement.setAttribute('data-theme', 'sandstone');
  }, []);

  // Listen to popstate for clean back navigation
  useEffect(() => {
    const handlePopState = () => {
      setIsScannerRoute(
        window.location.pathname === '/scanner' ||
        window.location.hash === '#scanner' ||
        new URLSearchParams(window.location.search).get('mode') === 'scanner'
      );
    };
    window.addEventListener('popstate', handlePopState);
    return () => window.removeEventListener('popstate', handlePopState);
  }, []);

  // Direct standalone scanner view (e.g. when opened from mobile phone via QR code)
  if (isScannerRoute) {
    return (
      <MobileCameraScanner
        onBackToDashboard={() => {
          setIsScannerRoute(false);
          setActiveTab('counting');
          window.history.pushState({}, '', '/');
        }}
      />
    );
  }

  // If administrator is not logged in, render the dedicated Admin Portal
  if (!user) {
    return <AdminAuthPage onLoginSuccess={() => {}} />;
  }

  const currentDateStr = new Date().toLocaleDateString('en-IN', {
    weekday: 'short',
    day: 'numeric',
    month: 'short',
    year: 'numeric'
  });

  return (
    <div className="app-container">
      {/* Responsive Top Navigation Bar */}
      <header className="main-header">
        {/* Brand / Logo */}
        <div style={{ display: 'flex', alignItems: 'center', gap: '12px', minWidth: 0 }}>
          <div
            style={{
              width: '42px',
              height: '42px',
              borderRadius: '12px',
              background: 'linear-gradient(135deg, var(--gold-primary) 0%, var(--gold-hover) 100%)',
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
              color: 'var(--gold-btn-text)',
              boxShadow: '0 4px 14px rgba(245, 158, 11, 0.35)',
              flexShrink: 0
            }}
          >
            <Landmark size={23} strokeWidth={2.4} />
          </div>
          <div style={{ minWidth: 0 }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap' }}>
              <span style={{ fontWeight: 800, fontSize: '1.1rem', color: 'var(--text-primary)', letterSpacing: '-0.02em', whiteSpace: 'nowrap' }}>
                Smart Dan Peti
              </span>
              <span
                style={{
                  display: 'inline-flex',
                  alignItems: 'center',
                  gap: '4px',
                  padding: '2px 8px',
                  borderRadius: '999px',
                  background: 'var(--emerald-card-bg)',
                  border: '1px solid var(--emerald-card-border)',
                  color: 'var(--emerald)',
                  fontSize: '0.68rem',
                  fontWeight: 800
                }}
              >
                <span className="live-indicator-dot" style={{ width: '6px', height: '6px' }} />
                LIVE
              </span>
            </div>
            <div className="admin-identity-text" style={{ fontSize: '0.74rem', color: 'var(--text-gold)', fontWeight: 700, letterSpacing: '0.01em' }}>
              Sri Maha Mandir Trust • IoT Financial Governance
            </div>
          </div>
        </div>

        {/* Center Mode Switcher: Cash Counting vs Online Payments vs Scanner */}
        <div className="main-header-tabs">
          <button
            onClick={() => setActiveTab('counting')}
            className="main-header-tab-btn"
            style={{
              background: activeTab === 'counting' ? 'var(--gold-primary)' : 'transparent',
              color: activeTab === 'counting' ? 'var(--gold-btn-text)' : 'var(--text-secondary)',
              fontWeight: activeTab === 'counting' ? 800 : 600,
              boxShadow: activeTab === 'counting' ? '0 4px 14px rgba(245, 158, 11, 0.3)' : 'none'
            }}
          >
            <Banknote size={17} />
            <span>Cash & Denomination Counting</span>
          </button>

          <button
            onClick={() => setActiveTab('online')}
            className="main-header-tab-btn"
            style={{
              background: activeTab === 'online' ? 'var(--gold-primary)' : 'transparent',
              color: activeTab === 'online' ? 'var(--gold-btn-text)' : 'var(--text-secondary)',
              fontWeight: activeTab === 'online' ? 800 : 600,
              boxShadow: activeTab === 'online' ? '0 4px 14px rgba(245, 158, 11, 0.3)' : 'none'
            }}
          >
            <CreditCard size={17} />
            <span>Online Payments & UPI</span>
          </button>

          <button
            onClick={() => setActiveTab('scanner')}
            className="main-header-tab-btn"
            style={{
              background: activeTab === 'scanner' ? 'var(--gold-primary)' : 'transparent',
              color: activeTab === 'scanner' ? 'var(--gold-btn-text)' : 'var(--text-secondary)',
              fontWeight: activeTab === 'scanner' ? 800 : 600,
              boxShadow: activeTab === 'scanner' ? '0 4px 14px rgba(245, 158, 11, 0.3)' : 'none'
            }}
          >
            <Camera size={17} />
            <span>Mobile Camera Scanner</span>
          </button>
        </div>

        {/* Right Area: Admin Profile & Controls */}
        <div style={{ display: 'flex', alignItems: 'center', gap: '10px', flexShrink: 0 }}>
          {/* Admin Identity Pill */}
          <div
            style={{
              display: 'flex',
              alignItems: 'center',
              gap: '8px',
              padding: '5px 10px 5px 6px',
              borderRadius: '12px',
              background: 'var(--card-bg)',
              border: '1px solid var(--border-color)'
            }}
          >
            <div
              style={{
                width: '32px',
                height: '32px',
                borderRadius: '8px',
                background: 'var(--gold-primary)',
                color: 'var(--gold-btn-text)',
                fontWeight: 800,
                fontSize: '0.88rem',
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'center'
              }}
            >
              {user.name?.charAt(0) || 'A'}
            </div>
            <div className="admin-identity-text">
              <div style={{ fontSize: '0.82rem', fontWeight: 700, color: 'var(--text-primary)' }}>
                {user.name}
              </div>
              <div style={{ display: 'flex', alignItems: 'center', gap: '4px' }}>
                <ShieldCheck size={12} color="var(--gold-primary)" />
                <span style={{ fontSize: '0.66rem', fontWeight: 800, color: 'var(--text-gold)', letterSpacing: '0.04em' }}>
                  ADMINISTRATOR
                </span>
              </div>
            </div>
          </div>

          {/* Admin Sign Out */}
          <button
            onClick={logout}
            title="Log out of Administrator Session"
            style={{
              background: 'var(--card-bg)',
              border: '1px solid var(--border-color)',
              color: 'var(--text-secondary)',
              cursor: 'pointer',
              padding: '8px 12px',
              borderRadius: '10px',
              display: 'flex',
              alignItems: 'center',
              gap: '6px',
              fontSize: '0.78rem',
              fontWeight: 700,
              transition: 'all 0.15s ease'
            }}
            onMouseEnter={(e) => {
              e.currentTarget.style.color = '#ef4444';
              e.currentTarget.style.borderColor = '#ef4444';
            }}
            onMouseLeave={(e) => {
              e.currentTarget.style.color = 'var(--text-secondary)';
              e.currentTarget.style.borderColor = 'var(--border-color)';
            }}
          >
            <LogOut size={15} />
            <span className="admin-identity-text">Sign Out</span>
          </button>
        </div>
      </header>

      {/* Main Page Area */}
      <main className="page-wrapper" style={activeTab === 'scanner' ? { padding: 0, maxWidth: '100%' } : undefined}>
        {activeTab === 'counting' && (
          <CountingDashboard onOpenScanner={() => setActiveTab('scanner')} />
        )}
        {activeTab === 'online' && <OnlinePaymentsPage />}
        {activeTab === 'scanner' && (
          <MobileCameraScanner onBackToDashboard={() => setActiveTab('counting')} />
        )}
      </main>
    </div>
  );
}

export default function App() {
  return (
    <AuthProvider>
      <NotificationProvider>
        <MainApp />
      </NotificationProvider>
    </AuthProvider>
  );
}
