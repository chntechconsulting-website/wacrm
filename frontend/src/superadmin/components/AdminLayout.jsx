import React, { useEffect, useMemo, useRef, useState } from 'react';
import { NavLink, Outlet, useLocation, useNavigate } from 'react-router-dom';
import {
  Bell,
  Building2,
  Cable,
  ChevronLeft,
  ChevronRight,
  CreditCard,
  Gauge,
  Globe,
  Headphones,
  HeartPulse,
  LayoutDashboard,
  LogOut,
  Menu,
  Package,
  Puzzle,
  Receipt,
  ScrollText,
  Settings,
  ShieldCheck,
  Users,
  X,
} from 'lucide-react';
import { useAdminAuth } from '../AuthContext';
import { initials } from '../format';

export const NAV_SECTIONS = [
  {
    label: 'Overview',
    items: [
      { label: 'Dashboard', path: '/dashboard', icon: LayoutDashboard },
    ],
  },
  {
    label: 'Tenant & Plans',
    items: [
      { label: 'Companies', path: '/companies', icon: Building2 },
      { label: 'Subscriptions', path: '/subscriptions', icon: CreditCard },
      { label: 'Plans', path: '/plans', icon: Package },
      { label: 'Module Management', path: '/modules', icon: Puzzle },
      { label: 'Users', path: '/users', icon: Users },
    ],
  },
  {
    label: 'Finance & Usage',
    items: [
      { label: 'Billing & Payments', path: '/billing', icon: Receipt },
      { label: 'Usage Monitoring', path: '/usage', icon: Gauge },
    ],
  },
  {
    label: 'Platform & Channels',
    items: [
      { label: 'Domains & Branding', path: '/domains', icon: Globe },
      { label: 'Integrations', path: '/integrations', icon: Cable },
      { label: 'Notifications', path: '/notifications', icon: Bell },
    ],
  },
  {
    label: 'Operations & Health',
    items: [
      { label: 'Support Management', path: '/support', icon: Headphones },
      { label: 'Audit Logs', path: '/audit-logs', icon: ScrollText },
      { label: 'System Health', path: '/system-health', icon: HeartPulse },
      { label: 'Platform Settings', path: '/settings', icon: Settings },
    ],
  },
];

const TITLES = {
  '/dashboard': { title: 'Dashboard', eyebrow: 'Platform overview & metrics' },
  '/companies': { title: 'Companies', eyebrow: 'Registered tenant directory' },
  '/subscriptions': { title: 'Subscriptions', eyebrow: 'Lifecycle & renewals' },
  '/plans': { title: 'Plans', eyebrow: 'Commercial tier packages' },
  '/modules': { title: 'Module Management', eyebrow: 'Feature gates & access control' },
  '/users': { title: 'Users', eyebrow: 'Platform & cross-tenant users' },
  '/billing': { title: 'Billing & Payments', eyebrow: 'Revenue, invoices & transactions' },
  '/usage': { title: 'Usage Monitoring', eyebrow: 'Storage, leads & API consumption' },
  '/domains': { title: 'Domains & Branding', eyebrow: 'Tenant subdomains & custom DNS' },
  '/integrations': { title: 'Integrations', eyebrow: 'WhatsApp, Meta, IVR & partners' },
  '/notifications': { title: 'Notifications', eyebrow: 'Broadcast announcements' },
  '/support': { title: 'Support Management', eyebrow: 'Customer tickets & temporary access' },
  '/audit-logs': { title: 'Audit Logs', eyebrow: 'Immutable security event trail' },
  '/system-health': { title: 'System Health', eyebrow: 'Runtime telemetry & uptime' },
  '/settings': { title: 'Platform Settings', eyebrow: 'Global configuration' },
};

const AdminLayout = () => {
  const { user, logout } = useAdminAuth();
  const location = useLocation();
  const navigate = useNavigate();

  const [mobileSidebarOpen, setMobileSidebarOpen] = useState(false);
  const [collapsed, setCollapsed] = useState(false);
  const [userMenuOpen, setUserMenuOpen] = useState(false);
  const menuRef = useRef(null);

  const meta = TITLES[location.pathname] || {
    title: 'Platform Console',
    eyebrow: 'Super Admin',
  };

  useEffect(() => {
    setMobileSidebarOpen(false);
    setUserMenuOpen(false);
  }, [location.pathname]);

  useEffect(() => {
    const onClick = (event) => {
      if (menuRef.current && !menuRef.current.contains(event.target)) {
        setUserMenuOpen(false);
      }
    };
    document.addEventListener('mousedown', onClick);
    return () => document.removeEventListener('mousedown', onClick);
  }, []);

  const today = useMemo(
    () =>
      new Date().toLocaleDateString('en-IN', {
        weekday: 'short',
        day: '2-digit',
        month: 'short',
        year: 'numeric',
      }),
    [],
  );

  const handleLogout = async () => {
    await logout();
    navigate('/login', { replace: true });
  };

  return (
    <div className={`sa-shell ${collapsed ? 'is-collapsed' : ''}`}>
      {/* Mobile Backdrop */}
      <div
        className={`sa-sidebar-backdrop ${mobileSidebarOpen ? 'is-open' : ''}`}
        onClick={() => setMobileSidebarOpen(false)}
        aria-hidden="true"
      />

      {/* Main Sidebar */}
      <aside className={`sa-sidebar ${mobileSidebarOpen ? 'is-open' : ''} ${collapsed ? 'is-collapsed' : ''}`}>
        <div className="sa-brand">
          <div className="sa-brand-mark">
            <span>WA</span>
            <i className="sa-brand-bang">!</i>
          </div>
          {!collapsed ? (
            <div className="sa-brand-text">
              <div className="sa-brand-title-row">
                <strong>WA!CRM</strong>
                <span className="sa-brand-badge">Super Admin</span>
              </div>
              <span className="sa-brand-sub">Platform Console</span>
            </div>
          ) : null}
          <button
            type="button"
            className="sa-sidebar-close"
            onClick={() => setMobileSidebarOpen(false)}
            aria-label="Close navigation"
          >
            <X size={18} />
          </button>
        </div>

        <div className="sa-env-pill">
          <span className="sa-env-dot" />
          {!collapsed ? (
            <>
              <span className="sa-env-text">admin.wapluscrm.in</span>
              <span className="sa-env-tag">PLATFORM</span>
            </>
          ) : (
            <span className="sa-env-tag">ADM</span>
          )}
        </div>

        <nav className="sa-nav" aria-label="Platform navigation">
          {NAV_SECTIONS.map((section) => (
            <div key={section.label} className="sa-nav-section">
              {!collapsed ? (
                <p className="sa-nav-label">{section.label}</p>
              ) : (
                <div className="sa-nav-divider" />
              )}
              {section.items.map((item) => {
                const Icon = item.icon;
                return (
                  <NavLink
                    key={item.path}
                    to={item.path}
                    className={({ isActive }) =>
                      `sa-nav-item ${isActive ? 'is-active' : ''}`
                    }
                    title={collapsed ? item.label : undefined}
                  >
                    <span className="sa-nav-icon">
                      <Icon size={18} />
                    </span>
                    {!collapsed ? (
                      <span className="sa-nav-text">{item.label}</span>
                    ) : null}
                  </NavLink>
                );
              })}
            </div>
          ))}
        </nav>

        <div className="sa-sidebar-foot">
          <button
            type="button"
            className="sa-collapse-btn"
            onClick={() => setCollapsed(!collapsed)}
            aria-label={collapsed ? 'Expand sidebar' : 'Collapse sidebar'}
            title={collapsed ? 'Expand sidebar' : 'Collapse sidebar'}
          >
            {collapsed ? <ChevronRight size={16} /> : <ChevronLeft size={16} />}
            {!collapsed ? <span>Collapse Sidebar</span> : null}
          </button>
          {!collapsed ? (
            <div className="sa-sidebar-isolated-note">
              <ShieldCheck size={14} />
              <span>Isolated Super Admin Console</span>
            </div>
          ) : null}
        </div>
      </aside>

      {/* Main Content Area */}
      <div className="sa-main">
        {/* Topbar */}
        <header className="sa-topbar">
          <div className="sa-topbar-left">
            <button
              type="button"
              className="sa-menu-btn"
              onClick={() => setMobileSidebarOpen(true)}
              aria-label="Open navigation"
            >
              <Menu size={20} />
            </button>
            <div className="sa-page-heading">
              <span className="sa-heading-eyebrow">{meta.eyebrow}</span>
              <h1>{meta.title}</h1>
            </div>
          </div>

          <div className="sa-topbar-right">
            <div className="sa-demo-badge">
              <ShieldCheck size={13} />
              <span>Platform API · Authenticated</span>
            </div>

            <span className="sa-date-chip">{today}</span>

            {/* Profile Dropdown */}
            <div className="sa-user-wrap" ref={menuRef}>
              <button
                type="button"
                className="sa-user-btn"
                onClick={() => setUserMenuOpen((open) => !open)}
                aria-haspopup="menu"
                aria-expanded={userMenuOpen}
              >
                <span className="sa-avatar">
                  {initials(user?.full_name || user?.username || 'Super Admin')}
                </span>
                <span className="sa-user-meta">
                  <strong>{user?.full_name || user?.username || 'Super Admin'}</strong>
                  <small>Super Admin</small>
                </span>
              </button>

              {userMenuOpen ? (
                <div className="sa-user-menu" role="menu">
                  <div className="sa-user-menu-head">
                    <span className="sa-avatar sa-avatar-lg">
                      {initials(user?.full_name || user?.username || 'Super Admin')}
                    </span>
                    <div>
                      <strong>{user?.full_name || user?.username || 'Super Admin'}</strong>
                      <span>{user?.email || 'No email configured'}</span>
                      <small className="sa-role-pill">Platform Super Admin</small>
                    </div>
                  </div>
                  <div className="sa-user-menu-divider" />
                  <button
                    type="button"
                    role="menuitem"
                    onClick={() => {
                      setUserMenuOpen(false);
                      navigate('/settings');
                    }}
                  >
                    <Settings size={15} /> Platform Settings
                  </button>
                  <button
                    type="button"
                    role="menuitem"
                    onClick={() => {
                      setUserMenuOpen(false);
                      navigate('/system-health');
                    }}
                  >
                    <HeartPulse size={15} /> System Health
                  </button>
                  <div className="sa-user-menu-divider" />
                  <button
                    type="button"
                    role="menuitem"
                    className="is-danger"
                    onClick={handleLogout}
                  >
                    <LogOut size={15} /> Sign out
                  </button>
                </div>
              ) : null}
            </div>
          </div>
        </header>

        {/* Page Content */}
        <main className="sa-content">
          <Outlet />
        </main>

        {/* Global Footer */}
        <footer className="sa-footer">
          <div className="sa-footer-left">
            <span>WA!CRM Super Admin Console</span>
            <span className="sa-footer-sep">·</span>
            <span>Domain: admin.wapluscrm.in</span>
            <span className="sa-footer-sep">·</span>
            <span className="sa-footer-tag">Super Admin Console</span>
          </div>
          <div className="sa-footer-right">
            <span>Completely isolated from tenant CRM interface</span>
          </div>
        </footer>
      </div>
    </div>
  );
};

export default AdminLayout;
