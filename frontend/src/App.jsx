import { lazy, Suspense } from 'react';
import { BrowserRouter, Route, Routes } from 'react-router-dom';
import { AuthProvider } from './context/AuthContext';
import { ThemeProvider } from './context/ThemeContext';
import ProtectedRoute from './components/ProtectedRoute';
import AppLayout from './components/AppLayout';
import ErrorBoundary from './components/ErrorBoundary';
import Spinner from './components/Spinner';

import HomePage from './pages/HomePage';
import LoginPage from './pages/LoginPage';
import RegisterPage from './pages/RegisterPage';
import NotFoundPage from './pages/NotFoundPage';

import './styles/design-system.css';
import './styles/dashboard.css';
import './styles/chat-admin.css';
import './styles/landing.css';

// eslint-disable-next-line react-refresh/only-export-components
export function lazyWithRetry(importer) {
  return lazy(() =>
    importer().catch(async () => {
      // Single retry for transient network chunk fetch errors before delegating to ErrorBoundary
      await new Promise((resolve) => setTimeout(resolve, 250));
      return importer();
    })
  );
}

const DashboardPage = lazyWithRetry(() => import('./pages/DashboardPage'));
const DocumentsPage = lazyWithRetry(() => import('./pages/DocumentsPage'));
const DocumentDetailPage = lazyWithRetry(() => import('./pages/DocumentDetailPage'));
const ReportsPage = lazyWithRetry(() => import('./pages/ReportsPage'));
const ChatPage = lazyWithRetry(() => import('./pages/ChatPage'));
const ObligationsPage = lazyWithRetry(() => import('./pages/ObligationsPage'));
const SavedFindingsPage = lazyWithRetry(() => import('./pages/SavedFindingsPage'));
const SettingsPage = lazyWithRetry(() => import('./pages/SettingsPage'));
const AdminPage = lazyWithRetry(() => import('./pages/AdminPage'));

function RouteLoadingFallback() {
  return (
    <div style={{ display: 'flex', justifyContent: 'center', alignItems: 'center', minHeight: '45vh' }}>
      <Spinner label="Loading module…" />
    </div>
  );
}

export default function App() {
  return (
    <ErrorBoundary>
      <ThemeProvider>
        <AuthProvider>
          <BrowserRouter>
            <Suspense fallback={<RouteLoadingFallback />}>
              <Routes>
                {/* Public Landing Page */}
                <Route path="/" element={<HomePage />} />

                {/* Public Auth Pages */}
                <Route path="/login" element={<LoginPage />} />
                <Route path="/register" element={<RegisterPage />} />

                {/* Protected app shell (Requires Login) */}
                <Route
                  element={
                    <ProtectedRoute>
                      <AppLayout />
                    </ProtectedRoute>
                  }
                >
                  <Route path="/dashboard" element={<DashboardPage />} />
                  <Route path="/documents" element={<DocumentsPage />} />
                  <Route path="/documents/:id" element={<DocumentDetailPage />} />
                  <Route path="/obligations" element={<ObligationsPage />} />
                  <Route path="/saved-findings" element={<SavedFindingsPage />} />
                  <Route path="/reports" element={<ReportsPage />} />
                  <Route path="/chat" element={<ChatPage />} />
                  <Route path="/settings" element={<SettingsPage />} />
                </Route>

                {/* Dedicated Admin Panel Workspace (Left Sidebar + Minimal Header) */}
                <Route
                  path="/admin"
                  element={
                    <ProtectedRoute adminOnly>
                      <AdminPage />
                    </ProtectedRoute>
                  }
                />

                {/* 404 Fallback */}
                <Route path="*" element={<NotFoundPage />} />
              </Routes>
            </Suspense>
          </BrowserRouter>
        </AuthProvider>
      </ThemeProvider>
    </ErrorBoundary>
  );
}
