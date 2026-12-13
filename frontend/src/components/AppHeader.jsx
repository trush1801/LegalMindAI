import { useCallback, useEffect, useRef, useState } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { Bell, CheckCheck, Menu, PanelLeftClose, PanelLeftOpen } from 'lucide-react';
import { notificationAPI } from '../services/api';
import ThemeToggle from './ThemeToggle';

function initials(name = '') {
  return (
    (name || '')
      .split(' ')
      .filter(Boolean)
      .slice(0, 2)
      .map((p) => p[0]?.toUpperCase())
      .join('') || 'U'
  );
}

function getWorkspaceTitle(pathname) {
  if (pathname === '/dashboard') return 'Dashboard';
  if (pathname === '/documents') return 'Documents Repository';
  if (pathname.startsWith('/documents/')) return 'Document Analysis';
  if (pathname === '/obligations') return 'Obligations & Deadlines';
  if (pathname === '/saved-findings') return 'Saved Findings';
  if (pathname === '/reports') return 'Executive Reports';
  if (pathname === '/chat') return 'AI Research Chat';
  if (pathname === '/settings') return 'Settings';
  return 'Workspace';
}

export default function AppHeader({
  collapsed,
  onToggleCollapse,
  onOpenMobile,
  user,
}) {
  const location = useLocation();
  const navigate = useNavigate();
  const currentTitle = getWorkspaceTitle(location.pathname);

  const [unreadCount, setUnreadCount] = useState(0);
  const [notifications, setNotifications] = useState([]);
  const [emailStatus, setEmailStatus] = useState(null);
  const [notifOpen, setNotifOpen] = useState(false);
  const [notifLoading, setNotifLoading] = useState(false);
  const [notifError, setNotifError] = useState(null);
  const dropdownRef = useRef(null);

  const fetchUnread = useCallback(async () => {
    try {
      const res = await notificationAPI.unreadCount();
      const count = res?.data?.data?.unreadCount ?? 0;
      setUnreadCount(count);
      if (res?.data?.data?.emailProviderStatus) {
        setEmailStatus(res.data.data.emailProviderStatus);
      }
    } catch {
      // Ignore transient poll errors on header badge
    }
  }, []);

  const loadNotificationsList = useCallback(async () => {
    try {
      setNotifLoading(true);
      setNotifError(null);
      const res = await notificationAPI.list({ limit: 15 });
      const data = res?.data?.data || {};
      setNotifications(Array.isArray(data.notifications) ? data.notifications : []);
      setUnreadCount(data.unreadCount ?? 0);
      if (data.emailProviderStatus) setEmailStatus(data.emailProviderStatus);
    } catch (err) {
      setNotifError(err?.message || 'Unable to load notifications.');
    } finally {
      setNotifLoading(false);
    }
  }, []);

  useEffect(() => {
    fetchUnread();
    const timer = setInterval(fetchUnread, 60000);
    return () => clearInterval(timer);
  }, [fetchUnread]);

  useEffect(() => {
    if (!notifOpen) return undefined;
    const handleOutside = (e) => {
      if (dropdownRef.current && !dropdownRef.current.contains(e.target)) {
        setNotifOpen(false);
      }
    };
    window.document.addEventListener('mousedown', handleOutside);
    return () => window.document.removeEventListener('mousedown', handleOutside);
  }, [notifOpen]);

  const handleToggleBell = () => {
    const next = !notifOpen;
    setNotifOpen(next);
    if (next) loadNotificationsList();
  };

  const handleMarkRead = async (item) => {
    try {
      if (!item.readAt) {
        await notificationAPI.markRead(item._id);
        setNotifications((prev) =>
          prev.map((n) => (n._id === item._id ? { ...n, readAt: new Date().toISOString(), status: 'read' } : n))
        );
        setUnreadCount((c) => Math.max(0, c - 1));
      }
      if (item.documentId) {
        setNotifOpen(false);
        navigate(`/documents/${item.documentId}`);
      }
    } catch {
      setNotifError('Unable to mark notification as read.');
    }
  };

  const handleMarkAllRead = async () => {
    try {
      await notificationAPI.markAllRead();
      setNotifications((prev) => prev.map((n) => ({ ...n, readAt: new Date().toISOString(), status: 'read' })));
      setUnreadCount(0);
    } catch {
      setNotifError('Unable to mark all notifications as read.');
    }
  };

  return (
    <header className="app-top-header" role="banner">
      <div className="app-top-header-left">
        <button
          type="button"
          className="app-header-icon-btn mobile-only"
          onClick={onOpenMobile}
          aria-label="Open navigation menu"
          title="Open menu"
        >
          <Menu size={18} />
        </button>

        <button
          type="button"
          className="app-header-icon-btn desktop-only"
          onClick={onToggleCollapse}
          aria-label={collapsed ? 'Expand sidebar (Ctrl+B)' : 'Collapse sidebar (Ctrl+B)'}
          title={collapsed ? 'Expand sidebar (Ctrl+B)' : 'Collapse sidebar (Ctrl+B)'}
        >
          {collapsed ? <PanelLeftOpen size={16} /> : <PanelLeftClose size={16} />}
        </button>

        <nav className="app-header-breadcrumbs" aria-label="Breadcrumb">
          <span className="breadcrumb-root">LegalMindAI</span>
          <span className="breadcrumb-sep">/</span>
          <span className="breadcrumb-section">Workspace</span>
          <span className="breadcrumb-sep">/</span>
          <span className="breadcrumb-current">{currentTitle}</span>
        </nav>
      </div>

      <div className="app-top-header-right">
        <div className="app-header-status-pill" title="Workspace active and connected">
          <span className="status-dot online" />
          <span>WORKSPACE ACTIVE</span>
        </div>

        {/* In-App Notifications Bell */}
        <div ref={dropdownRef} style={{ position: 'relative' }}>
          <button
            type="button"
            className="app-header-icon-btn"
            aria-label={`Notifications (${unreadCount} unread)`}
            title="Contract reminder notifications"
            onClick={handleToggleBell}
            style={{ position: 'relative' }}
          >
            <Bell size={16} />
            {unreadCount > 0 && (
              <span
                style={{
                  position: 'absolute',
                  top: '2px',
                  right: '2px',
                  minWidth: '14px',
                  height: '14px',
                  borderRadius: '999px',
                  background: 'var(--color-danger, #dc2626)',
                  color: '#fff',
                  fontSize: '9px',
                  fontWeight: 700,
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'center',
                  padding: '0 3px',
                }}
              >
                {unreadCount > 99 ? '99+' : unreadCount}
              </span>
            )}
          </button>

          {notifOpen && (
            <div
              className="card"
              role="region"
              aria-label="Notifications list"
              style={{
                position: 'absolute',
                right: 0,
                top: 'calc(100% + 8px)',
                width: '340px',
                maxHeight: '420px',
                overflowY: 'auto',
                zIndex: 60,
                padding: 'var(--space-3)',
                boxShadow: 'var(--shadow-lg)',
              }}
            >
              <div className="flex items-center justify-between pb-2 mb-2 border-b border-subtle">
                <strong className="text-xs text-mono">REMINDER NOTIFICATIONS</strong>
                {unreadCount > 0 && (
                  <button
                    type="button"
                    className="btn btn-ghost btn-xs text-xs flex items-center gap-1"
                    onClick={handleMarkAllRead}
                  >
                    <CheckCheck size={12} />
                    <span>Mark all read</span>
                  </button>
                )}
              </div>

              {emailStatus && !emailStatus.emailAvailable && (
                <div className="text-xs muted mb-2" style={{ padding: '0.35rem 0.5rem', background: 'var(--color-surface-2)', borderRadius: 'var(--radius-sm)' }}>
                  Email delivery unavailable (SMTP unconfigured). In-app &amp; .ics exports active.
                </div>
              )}

              {notifError && <p className="text-xs text-danger">{notifError}</p>}
              {notifLoading ? (
                <p className="text-xs muted">Loading notifications…</p>
              ) : notifications.length === 0 ? (
                <p className="text-xs muted">No reminder notifications delivered yet.</p>
              ) : (
                <div className="flex flex-col gap-2">
                  {notifications.map((n) => (
                    <button
                      type="button"
                      key={n._id}
                      onClick={() => handleMarkRead(n)}
                      style={{
                        textAlign: 'left',
                        padding: '0.5rem',
                        borderRadius: 'var(--radius-sm)',
                        border: '1px solid var(--color-border)',
                        background: n.readAt ? 'var(--color-surface)' : 'var(--color-surface-2)',
                        cursor: 'pointer',
                      }}
                    >
                      <div className="flex items-center justify-between gap-2">
                        <strong className="text-xs">{n.title}</strong>
                        {!n.readAt && <span className="badge badge-danger" style={{ fontSize: '9px' }}>NEW</span>}
                      </div>
                      <p className="text-xs muted" style={{ margin: '0.25rem 0 0' }}>{n.message}</p>
                    </button>
                  ))}
                </div>
              )}
            </div>
          )}
        </div>

        <ThemeToggle />

        <div className="user-chip">
          <span className="user-avatar">{initials(user?.name)}</span>
          <span className="desktop-only">
            {user?.name || 'User'}
            <span className="muted text-xs"> · {user?.role || 'analyst'}</span>
          </span>
        </div>
      </div>
    </header>
  );
}
