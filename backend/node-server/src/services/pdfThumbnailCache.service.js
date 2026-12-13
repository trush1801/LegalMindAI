// ============================================================
// Revision-Aware PDF Page Thumbnail Cache Service (Phase 5 — Issue J)
// Avoids streaming entire PDFs over internal HTTP on repeated page views.
// ============================================================
const fs = require('fs');
const path = require('path');
const crypto = require('crypto');
const FormData = require('form-data');
const config = require('../config/env');
const { aiServiceClient } = require('./aiService');

const inFlightRenders = new Map();
const CACHE_METRICS = {
  hits: 0,
  misses: 0,
  coalescedWaiters: 0,
  renders: 0,
};

function sanitizeSegment(value, fallback = 'default') {
  const cleaned = String(value || '').replace(/[^a-zA-Z0-9._-]/g, '');
  if (!cleaned || cleaned === '.' || cleaned === '..' || cleaned.includes('..')) {
    return fallback;
  }
  return cleaned;
}

function isStrictSafeId(value) {
  return typeof value === 'string' && /^[a-zA-Z0-9_-]{1,80}$/.test(value);
}

function resolveRealStorageRoot() {
  fs.mkdirSync(config.STORAGE_DIR, { recursive: true });
  return fs.realpathSync(config.STORAGE_DIR);
}

function assertNoSymlinkChain(rootDir, relativeSegments) {
  let cursor = path.resolve(rootDir);
  for (const seg of relativeSegments) {
    cursor = path.join(cursor, seg);
    if (fs.existsSync(cursor)) {
      const st = fs.lstatSync(cursor);
      if (st.isSymbolicLink()) {
        const err = new Error('Unsafe symbolic link in cache or storage path.');
        err.status = 403;
        throw err;
      }
    }
  }
  return cursor;
}

function resolveSafeSourcePdfPath(document) {
  if (!document || document.fileFormat !== 'pdf' || !document.filePath) {
    const err = new Error('Original PDF unavailable.');
    err.status = 404;
    throw err;
  }
  const storageRoot = resolveRealStorageRoot();
  const candidate = path.isAbsolute(document.filePath)
    ? path.resolve(document.filePath)
    : path.resolve(config.PROJECT_ROOT, document.filePath);

  if (!fs.existsSync(candidate)) {
    const err = new Error('Original PDF unavailable.');
    err.status = 404;
    throw err;
  }

  const stat = fs.lstatSync(candidate);
  if (stat.isSymbolicLink()) {
    const err = new Error('Unsafe source symbolic link.');
    err.status = 403;
    throw err;
  }

  const realCandidate = fs.realpathSync(candidate);
  const rel = path.relative(storageRoot, realCandidate);
  if (!rel || rel.startsWith('..') || path.isAbsolute(rel)) {
    const err = new Error('Source PDF outside storage root.');
    err.status = 403;
    throw err;
  }
  return { storageRoot, realCandidate, relativePath: rel.split(path.sep).join('/') };
}

function getRevisionKey(document) {
  const rev = document?.documentRevision || `v${document?.version || 1}`;
  const updatedTag = document?.updatedAt ? new Date(document.updatedAt).getTime() : '';
  return sanitizeSegment(updatedTag ? `${rev}-${updatedTag}` : rev, 'rev-1');
}

function resolvePageCacheFile(document, page) {
  const pageNum = Number(page);
  if (!Number.isSafeInteger(pageNum) || pageNum < 1 || pageNum > 5000) {
    const err = new Error('Invalid page number.');
    err.status = 400;
    throw err;
  }

  const userIdStr = String(document?.userId || '');
  const docIdStr = String(document?._id || '');
  if (!isStrictSafeId(userIdStr) || !isStrictSafeId(docIdStr)) {
    const err = new Error('Invalid document cache ownership identifier.');
    err.status = 400;
    throw err;
  }

  const storageRoot = resolveRealStorageRoot();
  const revKey = getRevisionKey(document);
  const targetPath = assertNoSymlinkChain(storageRoot, [
    userIdStr,
    '.cache',
    docIdStr,
    revKey,
    `page_${pageNum}.png`,
  ]);

  const rel = path.relative(storageRoot, targetPath);
  if (!rel || rel.startsWith('..') || path.isAbsolute(rel)) {
    const err = new Error('Cache path escaped storage root.');
    err.status = 403;
    throw err;
  }

  return {
    storageRoot,
    userId: userIdStr,
    documentId: docIdStr,
    revision: revKey,
    page: pageNum,
    cacheDir: path.dirname(targetPath),
    cacheFilePath: targetPath,
  };
}

function atomicWriteBuffer(targetPath, dataBuffer) {
  const dir = path.dirname(targetPath);
  fs.mkdirSync(dir, { recursive: true });
  const tmpName = `.tmp.${crypto.randomUUID()}.png`;
  const tmpPath = path.join(dir, tmpName);
  fs.writeFileSync(tmpPath, dataBuffer);
  fs.renameSync(tmpPath, targetPath);
}

/**
 * Resolve cached PNG or trigger single-flight AI render without multipart-uploading full PDF.
 */
async function getOrRenderCachedPageImage(document, page, options = {}) {
  const { metricsOut = null } = options;
  const cacheInfo = resolvePageCacheFile(document, page);

  // 1. Check disk cache first (zero FastAPI calls & zero PDF reads on cache hit)
  if (fs.existsSync(cacheInfo.cacheFilePath)) {
    const st = fs.lstatSync(cacheInfo.cacheFilePath);
    if (!st.isSymbolicLink() && st.isFile() && st.size > 0) {
      CACHE_METRICS.hits += 1;
      const buf = fs.readFileSync(cacheInfo.cacheFilePath);
      if (metricsOut) {
        metricsOut.cacheHit = true;
        metricsOut.revision = cacheInfo.revision;
      }
      return buf;
    }
  }

  const flightKey = `${cacheInfo.userId}:${cacheInfo.documentId}:${cacheInfo.revision}:${cacheInfo.page}`;
  if (inFlightRenders.has(flightKey)) {
    CACHE_METRICS.coalescedWaiters += 1;
    const sharedBuf = await inFlightRenders.get(flightKey);
    if (metricsOut) {
      metricsOut.cacheHit = true;
      metricsOut.coalesced = true;
      metricsOut.revision = cacheInfo.revision;
    }
    return sharedBuf;
  }

  CACHE_METRICS.misses += 1;
  const renderPromise = (async () => {
    // Double-check cache right inside single-flight window
    if (fs.existsSync(cacheInfo.cacheFilePath)) {
      const st = fs.lstatSync(cacheInfo.cacheFilePath);
      if (!st.isSymbolicLink() && st.isFile() && st.size > 0) {
        return fs.readFileSync(cacheInfo.cacheFilePath);
      }
    }

    const sourceInfo = resolveSafeSourcePdfPath(document);
    CACHE_METRICS.renders += 1;

    let imageBuffer = null;
    try {
      // Primary path-confined JSON render: FastAPI opens local STORAGE_DIR file directly & writes atomic PNG cache
      const response = await aiServiceClient.post(
        '/documents/render-page-cached',
        {
          user_id: cacheInfo.userId,
          document_id: cacheInfo.documentId,
          relative_path: sourceInfo.relativePath,
          revision: cacheInfo.revision,
          page: cacheInfo.page,
        },
        { responseType: 'arraybuffer', timeout: 60000 }
      );
      imageBuffer = Buffer.from(response.data);
    } catch (err) {
      const status = err.response?.status;
      if (status && status !== 404 && status !== 501 && status !== 405) {
        throw err;
      }
      // Fallback ONLY when path-confined endpoint is unavailable (e.g. non-shared worker)
      const form = new FormData();
      form.append('file', fs.createReadStream(sourceInfo.realCandidate), {
        filename: 'source.pdf',
        contentType: 'application/pdf',
      });
      form.append('page', String(cacheInfo.page));
      const response = await aiServiceClient.post('/documents/page-image', form, {
        headers: form.getHeaders(),
        responseType: 'arraybuffer',
        timeout: 60000,
      });
      imageBuffer = Buffer.from(response.data);
    }

    if (!imageBuffer || imageBuffer.length === 0) {
      const emptyErr = new Error('Rendered thumbnail image is empty.');
      emptyErr.status = 502;
      throw emptyErr;
    }

    // Ensure local cache copy exists atomically
    if (!fs.existsSync(cacheInfo.cacheFilePath)) {
      atomicWriteBuffer(cacheInfo.cacheFilePath, imageBuffer);
    }

    return imageBuffer;
  })();

  inFlightRenders.set(flightKey, renderPromise);
  try {
    const resultBuf = await renderPromise;
    if (metricsOut) {
      metricsOut.cacheHit = false;
      metricsOut.revision = cacheInfo.revision;
    }
    return resultBuf;
  } finally {
    inFlightRenders.delete(flightKey);
  }
}

function deleteDocumentThumbnailCache(userId, documentId, options = {}) {
  const { keepRevision = null } = options;
  const userIdStr = String(userId || '');
  const docIdStr = String(documentId || '');
  if (!isStrictSafeId(userIdStr) || !isStrictSafeId(docIdStr)) return false;

  const storageRoot = resolveRealStorageRoot();
  const docCacheDir = path.join(storageRoot, userIdStr, '.cache', docIdStr);
  const rel = path.relative(storageRoot, docCacheDir);
  if (!rel || rel.startsWith('..') || path.isAbsolute(rel)) return false;
  if (!fs.existsSync(docCacheDir)) return false;

  const stat = fs.lstatSync(docCacheDir);
  if (stat.isSymbolicLink()) return false;

  if (keepRevision) {
    const safeKeep = sanitizeSegment(keepRevision, '');
    for (const entry of fs.readdirSync(docCacheDir)) {
      if (entry === safeKeep) continue;
      const entryPath = path.join(docCacheDir, entry);
      if (!fs.lstatSync(entryPath).isSymbolicLink()) {
        fs.rmSync(entryPath, { recursive: true, force: true });
      }
    }
    return true;
  }

  fs.rmSync(docCacheDir, { recursive: true, force: true });
  return true;
}

function deleteUserThumbnailCache(userId) {
  const userIdStr = String(userId || '');
  if (!isStrictSafeId(userIdStr)) return false;
  const storageRoot = resolveRealStorageRoot();
  const userCacheDir = path.join(storageRoot, userIdStr, '.cache');
  const rel = path.relative(storageRoot, userCacheDir);
  if (!rel || rel.startsWith('..') || path.isAbsolute(rel)) return false;
  if (!fs.existsSync(userCacheDir)) return false;
  if (fs.lstatSync(userCacheDir).isSymbolicLink()) return false;
  fs.rmSync(userCacheDir, { recursive: true, force: true });
  return true;
}

function getCacheMetricsSnapshot() {
  return { ...CACHE_METRICS };
}

module.exports = {
  getOrRenderCachedPageImage,
  deleteDocumentThumbnailCache,
  deleteUserThumbnailCache,
  resolvePageCacheFile,
  resolveSafeSourcePdfPath,
  getRevisionKey,
  getCacheMetricsSnapshot,
};
