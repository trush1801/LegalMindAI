// Shared Frontend Validation, Storage, Language & Download Constants (Phase 6 — Issue N)

export const MIN_PASSWORD_LENGTH = 8;
export const DEFAULT_MAX_UPLOAD_MB = 25;

export const STORAGE_KEYS = {
  TOKEN: 'lm_token',
  USER: 'lm_user',
  SPLIT_MODE: 'legalmind_split_mode',
  DEFAULT_SPLIT_RATIO: 'legalmind_default_split_ratio',
  LEGACY_BOOKMARKS: 'legalmind_saved_findings',
};

export const SUPPORTED_LANGUAGES = [
  { value: 'auto', label: 'Auto-detect' },
  { value: 'en', label: 'English (Default)' },
  { value: 'hi', label: 'Hindi (हिंदी)' },
  { value: 'gu', label: 'Gujarati (ગુજરાતી)' },
];

export function normalizePreferredLanguage(value) {
  const map = {
    auto: 'auto',
    en: 'en',
    english: 'en',
    hi: 'hi',
    hindi: 'hi',
    gu: 'gu',
    gujarati: 'gu',
  };
  return map[String(value || 'auto').toLowerCase()] || 'auto';
}

export const DOCUMENT_TYPES = [
  { value: 'auto', label: 'Detect automatically' },
  { value: 'business', label: 'Business Agreement (MSA, SOW, Vendor)' },
  { value: 'employment', label: 'Employment Contract & Covenants' },
  { value: 'confidentiality', label: 'Non-Disclosure Agreement (NDA)' },
  { value: 'property', label: 'Property & Commercial Lease' },
  { value: 'corporate', label: 'Corporate & Shareholder Agreement' },
  { value: 'financial', label: 'Financial & Loan Agreement' },
  { value: 'digital', label: 'Digital, Privacy & Terms of Service' },
  { value: 'legal', label: 'Legal & Power of Attorney' },
  { value: 'other', label: 'Other legal document' },
];

export function downloadBlobFile(blob, filename) {
  const url = window.URL.createObjectURL(blob);
  const link = window.document.createElement('a');
  link.href = url;
  link.setAttribute('download', filename || 'download');
  window.document.body.appendChild(link);
  link.click();
  link.remove();
  // Defer revocation slightly so the browser download pipeline reads the Blob URL safely
  setTimeout(() => {
    window.URL.revokeObjectURL(url);
  }, 1000);
}
