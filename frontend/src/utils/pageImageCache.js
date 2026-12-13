// Bounded client-side revision-aware Blob cache for rendered document page thumbnails.

export function createPageImageCache(maxEntries = 24) {
  const store = new Map();

  function makeKey(documentId, revision, page) {
    return `${String(documentId || '')}:${String(revision || 'rev-1')}:${Number(page)}`;
  }

  return {
    get(documentId, revision, page) {
      const key = makeKey(documentId, revision, page);
      if (!store.has(key)) return null;
      const val = store.get(key);
      store.delete(key);
      store.set(key, val);
      return val;
    },
    set(documentId, revision, page, blob) {
      if (!blob) return;
      const key = makeKey(documentId, revision, page);
      if (store.has(key)) store.delete(key);
      store.set(key, blob);
      while (store.size > maxEntries) {
        const oldestKey = store.keys().next().value;
        store.delete(oldestKey);
      }
    },
    invalidateDocument(documentId) {
      const prefix = `${String(documentId || '')}:`;
      for (const k of store.keys()) {
        if (k.startsWith(prefix)) store.delete(k);
      }
    },
    clear() {
      store.clear();
    },
    size() {
      return store.size;
    },
  };
}

export const sharedPageImageCache = createPageImageCache(24);
