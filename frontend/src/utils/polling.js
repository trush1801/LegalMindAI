/**
 * Shared polling & date helpers for DocumentsPage and ObligationsPage.
 * Prevents overlapping polls, infinite polling on terminal states, and TZ date shifts.
 */

export const ACTIVE_PROCESSING_STATUSES = new Set([
  'pending',
  'uploaded',
  'queued',
  'processing',
  'retrying',
]);

export function hasActiveDocumentProcessing(documents) {
  return Array.isArray(documents) && documents.some((doc) =>
    ACTIVE_PROCESSING_STATUSES.has(doc?.processingStatus || doc?.status)
  );
}

export function createSerializedPoller({ intervalMs, isEnabled, task, onStop }) {
  let cancelled = false;
  let timer = null;
  let controller = null;
  let inFlight = false;

  const scheduleNext = () => {
    if (cancelled || !isEnabled()) {
      if (onStop) onStop();
      return;
    }
    timer = setTimeout(async () => {
      if (cancelled || !isEnabled() || inFlight) return;
      inFlight = true;
      controller = new AbortController();
      try {
        await task(controller.signal);
      } catch (err) {
        if (err?.name !== 'CanceledError' && err?.code !== 'ERR_CANCELED') {
          // Swallow transient poll failures safely; page handles explicit error banners
        }
      } finally {
        inFlight = false;
        controller = null;
      }
      scheduleNext();
    }, intervalMs);
  };

  scheduleNext();

  return () => {
    cancelled = true;
    if (timer) clearTimeout(timer);
    if (controller) controller.abort();
  };
}

export function subtractUtcDaysIso(dateStr, days) {
  if (!dateStr) return '';
  const dateOnly = String(dateStr).split('T')[0];
  const parsed = new Date(`${dateOnly}T00:00:00Z`);
  if (Number.isNaN(parsed.getTime())) return '';
  parsed.setUTCDate(parsed.getUTCDate() - (Number.isFinite(days) ? days : 0));
  return parsed.toISOString().split('T')[0];
}
