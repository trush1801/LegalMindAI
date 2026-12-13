import axios from 'axios';
import { parseSSEStream } from '../utils/sseParser';

const API_BASE_URL = import.meta.env.VITE_API_BASE_URL || '/api';

const api = axios.create({
  baseURL: API_BASE_URL,
  headers: {
    'Content-Type': 'application/json',
  },
});

// Attach JWT on every request
api.interceptors.request.use(
  (config) => {
    const token = localStorage.getItem('lm_token');
    if (token) {
      config.headers.Authorization = `Bearer ${token}`;
    }
    return config;
  },
  (error) => Promise.reject(error)
);

// Normalize errors + handle 401
api.interceptors.response.use(
  (response) => response,
  (error) => {
    const status = error.response?.status;
    let message = 'Request failed';

    if (!error.response) {
      message = 'Unable to connect to the server. Please try again.';
    } else if (typeof error.response.data?.message === 'string') {
      message = error.response.data.message;
    } else if (typeof error.response.data?.error === 'string') {
      message = error.response.data.error;
    } else if (typeof error.response.data?.error?.message === 'string') {
      message = error.response.data.error.message;
    } else if (error.message) {
      message = error.message;
    }

    if (status === 401) {
      const reqUrl = error.config?.url || '';
      const isAuthEndpoint = reqUrl.includes('/auth/login') || reqUrl.includes('/auth/register');

      if (!isAuthEndpoint) {
        localStorage.removeItem('lm_token');
        localStorage.removeItem('lm_user');
        if (!window.location.pathname.startsWith('/login') &&
            !window.location.pathname.startsWith('/register')) {
          window.location.href = '/login';
        }
      }
    }

    return Promise.reject({
      status,
      message,
      data: error.response?.data,
      raw: error,
    });
  }
);

/* ——— Auth ——— */
export const authAPI = {
  register: (payload) => api.post('/auth/register', payload),
  login: (payload) => api.post('/auth/login', payload),
  me: () => api.get('/auth/me'),
  updateProfile: (payload) => api.put('/auth/update-profile', payload),
  changePassword: (payload) => api.put('/auth/change-password', payload),
  logout: () => api.post('/auth/logout'),
  deleteAccount: (payload) => api.delete('/auth/delete-account', { data: payload }),
};

/* ——— Documents ——— */
export const documentAPI = {
  list: (params, config = {}) => api.get('/documents', { params, ...config }),
  getById: (id, config = {}) => api.get(`/documents/${id}`, config),
  getStatus: (id, config = {}) => api.get(`/documents/${id}/status`, config),
  getTypes: (config = {}) => api.get('/documents/types', config),
  upload: (formData) =>
    api.post('/documents/upload', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
    }),
  remove: (id) => api.delete(`/documents/${id}`),
  getFile: (id) => api.get(`/documents/${id}/file`, { responseType: 'blob' }),
  getChatHistory: (id, conversationId, config = {}) =>
    api.get(`/documents/${id}/chat`, { params: { conversationId }, ...config }),
  createConversation: (id, title) => api.post(`/documents/${id}/chat/conversations`, { title }),
  chat: (id, question, config = {}) =>
    api.post(`/documents/${id}/chat`, { query: question, question }, config),
  getVersions: (id) => api.get(`/documents/${id}/versions`),
  uploadVersion: (id, formData) =>
    api.post(`/documents/${id}/versions`, formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
    }),
  compare: (baseId, targetId) => api.get(`/documents/${baseId}/compare/${targetId}`),
  getObligations: (id, config = {}) => api.get(`/documents/${id}/obligations`, config),
  getReminders: (id, config = {}) => api.get(`/documents/${id}/reminders`, config),
  createReminder: (id, payload) => api.post(`/documents/${id}/reminders`, payload),
  updateReminder: (id, reminderId, payload) => api.patch(`/documents/${id}/reminders/${reminderId}`, payload),
  deleteReminder: (id, reminderId) => api.delete(`/documents/${id}/reminders/${reminderId}`),
  downloadReminderIcs: (id, reminderId) => api.get(`/documents/${id}/reminders/${reminderId}/ics`, { responseType: 'blob' }),
  getAllReminders: (config = {}) => api.get('/documents/reminders/all', config),
  getActivityFeed: (config = {}) => api.get('/documents/activity/feed', config),
  getUpcomingObligations: (paramsOrConfig = {}, config = {}) => {
    if (
      paramsOrConfig &&
      typeof paramsOrConfig === 'object' &&
      ('signal' in paramsOrConfig || 'params' in paramsOrConfig || 'headers' in paramsOrConfig)
    ) {
      return api.get('/documents/obligations/upcoming', paramsOrConfig);
    }
    return api.get('/documents/obligations/upcoming', { params: paramsOrConfig, ...config });
  },
  retry: (id, options) => api.post(`/documents/${id}/retry`, options),
  getPageImage: (id, page, revision = null, config = {}) =>
    api.get(`/documents/${id}/pages/${page}/image`, {
      responseType: 'blob',
      params: revision ? { rev: revision } : undefined,
      ...config,
    }),
};

/* ——— Analysis / AI (via Express → FastAPI) ——— */
export const analysisAPI = {
  query: (id, question, options = {}, requestConfig = {}) =>
    api.post(`/documents/${id}/chat`, { query: question, ...options }, requestConfig),
};

/* ——— Reports ——— */
export const reportAPI = {
  list: () => api.get('/reports'),
  generate: (documentId, language) => api.post(`/reports/generate/${documentId}`, { language }),
  download: (reportId) =>
    api.get(`/reports/${reportId}/download`, { responseType: 'blob' }),
  remove: (reportId) => api.delete(`/reports/${reportId}`),
};

/* ——— Bookmarks (Server-Side) ——— */
export const bookmarkAPI = {
  list: (params = {}, config = {}) => api.get('/bookmarks', { params, ...config }),
  byDocument: (documentId, config = {}) => api.get(`/bookmarks/document/${documentId}`, config),
  getById: (id, config = {}) => api.get(`/bookmarks/${id}`, config),
  create: (payload, config = {}) => api.post('/bookmarks', payload, config),
  remove: (id, config = {}) => api.delete(`/bookmarks/${id}`, config),
  migrateLegacy: (items, config = {}) => api.post('/bookmarks/migrate', { items }, config),
};

/* ——— Notifications (In-App & Reminder Delivery Status) ——— */
export const notificationAPI = {
  list: (params = {}, config = {}) => api.get('/notifications', { params, ...config }),
  unreadCount: (config = {}) => api.get('/notifications/unread-count', config),
  markRead: (id, config = {}) => api.patch(`/notifications/${id}/read`, {}, config),
  markAllRead: (config = {}) => api.patch('/notifications/read-all', {}, config),
};

/* ——— Admin ——— */
export const adminAPI = {
  getUsers: (params) => api.get('/admin/users', { params }),
  getUserById: (id) => api.get(`/admin/users/${id}`),
  updateUserStatus: (id, isActive) => api.put(`/admin/users/${id}/status`, { isActive }),
  updateUserRole: (id, role) => api.put(`/admin/users/${id}/role`, { role }),
  deleteUser: (id) => api.delete(`/admin/users/${id}`),
  restoreUser: (id) => api.put(`/admin/users/${id}/restore`),
  getDocuments: (params) => api.get('/admin/documents', { params }),
  getStats: () => api.get('/admin/stats'),
  getAnalytics: (params) => api.get('/admin/analytics', { params }),
  getAuditLogs: (params) => api.get('/admin/audit-logs', { params }),
  getSettings: () => api.get('/admin/settings'),
  updateSettings: (data) => api.put('/admin/settings', data),
  getPipelineTelemetry: () => api.get('/admin/pipeline'),
  retryPipeline: (id) => api.post(`/admin/documents/${id}/retry`),
};

/* ——— Health ——— */
export const healthAPI = {
  check: () => api.get('/health'),
  aiService: () => api.get('/health/ai-service'),
  chainTest: () => api.get('/health/chain-test'),
  getDiagnostics: () => api.get('/health/diagnostics'),
};

export default api;

export async function streamProcessingStatus(id, signal, onStatus) {
  const response = await fetch(`${API_BASE_URL}/documents/${id}/processing-events`, {
    signal,
    headers: { Authorization: `Bearer ${localStorage.getItem('lm_token') || ''}` },
  });
  if (!response.ok || !response.body || !response.headers.get('content-type')?.includes('text/event-stream')) {
    throw new Error('Processing event stream unavailable');
  }
  await parseSSEStream(response, {
    signal,
    onEvent: ({ data }) => {
      if (!data) return;
      try {
        onStatus(JSON.parse(data));
      } catch {
        // Ignore malformed SSE JSON payload cleanly without breaking stream
      }
    },
  });
}
