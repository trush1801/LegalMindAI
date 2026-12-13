/**
 * Canonical Admin Dashboard & Health contracts matching Express/Mongoose models.
 */

export const VALID_ADMIN_TABS = new Set([
  'overview',
  'analytics',
  'users',
  'audit-logs',
  'documents',
  'pipeline',
  'reports',
  'diagnostics',
  'settings',
]);

export function resolveAdminTab(rawTab) {
  const normalized = String(rawTab || 'overview').trim().toLowerCase();
  const mapped =
    normalized === 'analysis'
      ? 'analytics'
      : normalized === 'analysis-pipeline'
      ? 'pipeline'
      : normalized;
  return VALID_ADMIN_TABS.has(mapped) ? mapped : 'overview';
}

export const DOCUMENT_TYPE_OPTIONS = [
  { value: 'employment', label: 'Employment' },
  { value: 'confidentiality', label: 'Confidentiality (NDA)' },
  { value: 'business', label: 'Business' },
  { value: 'property', label: 'Property & Lease' },
  { value: 'financial', label: 'Financial' },
  { value: 'corporate', label: 'Corporate' },
  { value: 'digital', label: 'Digital & Privacy' },
  { value: 'legal', label: 'Legal' },
  { value: 'other', label: 'Other' },
];

export const USER_ROLE_OPTIONS = [
  { value: 'normal_user', label: 'Normal Users' },
  { value: 'admin', label: 'Admins' },
];

export function formatSubsystemStatus(status) {
  switch (status) {
    case 'healthy':
      return { label: 'HEALTHY', badgeClass: 'badge-success', dotClass: 'online' };
    case 'degraded':
      return { label: 'DEGRADED', badgeClass: 'badge-warning', dotClass: 'online' };
    case 'configured':
      return { label: 'CONFIGURED', badgeClass: 'badge-info', dotClass: 'online' };
    case 'not_configured':
      return { label: 'NOT CONFIGURED', badgeClass: 'badge-neutral', dotClass: 'offline' };
    case 'not_applicable':
      return { label: 'NOT APPLICABLE', badgeClass: 'badge-neutral', dotClass: 'offline' };
    case 'not_initialized':
      return { label: 'NOT INITIALIZED', badgeClass: 'badge-neutral', dotClass: 'online' };
    case 'unavailable':
    default:
      return { label: 'UNAVAILABLE', badgeClass: 'badge-danger', dotClass: 'offline' };
  }
}

export function formatAdminApiError(err, fallback = 'Administrative request failed.') {
  const status = err?.status || err?.response?.status;
  if (status === 401) {
    return { status: 401, code: 'UNAUTHORIZED', message: 'Authentication required. Please log in again.' };
  }
  if (status === 403) {
    return { status: 403, code: 'FORBIDDEN', message: 'Administrator permissions are required for this action.' };
  }
  const msg =
    err?.response?.data?.error?.message ||
    err?.response?.data?.message ||
    err?.message ||
    fallback;
  return { status: status || 500, code: 'API_ERROR', message: msg };
}
