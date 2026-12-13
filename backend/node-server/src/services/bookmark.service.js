// ============================================================
// Server-Side Bookmark Service (Phase 6 — Issue L)
// Ownership-validated CRUD, v1/v2 normalization & idempotent migration
// ============================================================
const mongoose = require('mongoose');
const { Bookmark, Document, DocumentMetadata, RiskFinding, AnalysisResult } = require('../models');

function normalizeBookmarkPayload(raw = {}) {
  const severityRaw = String(raw.severity || raw.riskLevel || 'medium').toLowerCase();
  const severity = ['critical', 'high', 'medium', 'low', 'informational'].includes(severityRaw)
    ? severityRaw
    : 'medium';

  const sourceText = String(
    raw.sourceText ||
    raw.originalWording ||
    raw.original_wording ||
    raw.clauseText ||
    raw.sourceEvidence?.[0]?.source_excerpt ||
    ''
  ).trim();

  const description = String(
    raw.description ||
    raw.identifiedConcern ||
    raw.identified_concern ||
    raw.reason ||
    ''
  ).trim();

  const explanation = String(
    raw.explanation ||
    raw.potentialImpact ||
    raw.potential_impact ||
    raw.commercialImpact ||
    raw.reason ||
    ''
  ).trim();

  const recommendation = String(
    raw.recommendation ||
    raw.suggestedImprovement ||
    raw.suggested_improvement ||
    raw.suggestion ||
    ''
  ).trim();

  const sourcePage = Number.isFinite(Number(raw.sourcePage ?? raw.page ?? raw.sourceEvidence?.[0]?.page_number))
    ? Number(raw.sourcePage ?? raw.page ?? raw.sourceEvidence?.[0]?.page_number)
    : null;

  const sourceSection = raw.sourceSection || raw.section || raw.sourceEvidence?.[0]?.clause_number || raw.sourceEvidence?.[0]?.section_title || null;

  const riskId = raw.riskId ? String(raw.riskId).trim() : null;
  const clauseId = raw.clauseId ? String(raw.clauseId).trim() : null;
  const bookmarkType = raw.bookmarkType === 'clause' || (!riskId && clauseId) ? 'clause' : 'risk_finding';

  const title = String(
    raw.title ||
    raw.riskTitle ||
    (raw.clauseType ? String(raw.clauseType).replace(/_/g, ' ') : '') ||
    'Saved Finding'
  ).trim();

  return {
    documentId: raw.documentId,
    documentRevision: raw.documentRevision ? String(raw.documentRevision).trim() : 'rev-1',
    riskId,
    clauseId,
    bookmarkType,
    title,
    description,
    explanation,
    recommendation,
    severity,
    clauseType: String(raw.clauseType || 'other').trim(),
    documentTitle: String(raw.documentTitle || '').trim(),
    sourceText,
    sourcePage,
    sourceSection: sourceSection ? String(sourceSection).trim() : null,
    sourceReference: raw.sourceReference || (sourcePage || sourceSection ? { page: sourcePage, section: sourceSection } : null),
  };
}

function toBookmarkDTO(doc, docStateMap = new Map()) {
  const b = doc && typeof doc.toObject === 'function' ? doc.toObject() : { ...doc };
  const docInfo = docStateMap.get(String(b.documentId));

  let sourceStatus = 'active';
  if (!docInfo || docInfo.isDeleted) {
    sourceStatus = 'deleted';
  } else if (
    b.documentRevision &&
    docInfo.currentRevision &&
    b.documentRevision !== docInfo.currentRevision
  ) {
    sourceStatus = 'stale_revision';
  }

  return {
    ...b,
    id: String(b._id),
    documentTitle: b.documentTitle || docInfo?.originalName || 'Deleted Document',
    sourceStatus,
    currentDocumentRevision: docInfo?.currentRevision || null,
    // Legacy UI aliases for seamless rendering across v1/v2 findings
    clauseText: b.sourceText,
    reason: b.description || b.explanation,
    suggestion: b.recommendation,
    riskLevel: b.severity,
    page: b.sourcePage,
    section: b.sourceSection,
  };
}

async function buildDocumentStateMap(documentIds) {
  const uniqueIds = [...new Set((documentIds || []).filter((id) => mongoose.Types.ObjectId.isValid(String(id))).map(String))];
  const map = new Map();
  if (uniqueIds.length === 0) return map;

  const [docs, metas] = await Promise.all([
    Document.find({ _id: { $in: uniqueIds }, isDeleted: { $in: [false, true, null] } })
      .select('_id originalName isDeleted documentRevision version')
      .lean(),
    DocumentMetadata.find({ documentId: { $in: uniqueIds } })
      .select('documentId sourceRevision')
      .lean(),
  ]);

  const metaRevMap = new Map(metas.map((m) => [String(m.documentId), m.sourceRevision]));
  for (const d of docs) {
    const rev = d.documentRevision || metaRevMap.get(String(d._id)) || `v${d.version || 1}`;
    map.set(String(d._id), {
      originalName: d.originalName,
      isDeleted: Boolean(d.isDeleted),
      currentRevision: rev ? String(rev) : null,
    });
  }
  return map;
}

async function listUserBookmarks(userId, query = {}) {
  const filter = { userId };
  if (query.documentId && mongoose.Types.ObjectId.isValid(String(query.documentId))) {
    filter.documentId = query.documentId;
  }
  if (query.severity && query.severity !== 'ALL') {
    filter.severity = String(query.severity).toLowerCase();
  }
  if (query.clauseType && query.clauseType !== 'ALL') {
    filter.clauseType = String(query.clauseType);
  }

  const rows = await Bookmark.find(filter).sort({ createdAt: -1 }).lean();
  const docStateMap = await buildDocumentStateMap(rows.map((r) => r.documentId));
  let items = rows.map((r) => toBookmarkDTO(r, docStateMap));

  if (query.search && String(query.search).trim()) {
    const q = String(query.search).trim().toLowerCase();
    items = items.filter((b) =>
      (b.title || '').toLowerCase().includes(q) ||
      (b.description || '').toLowerCase().includes(q) ||
      (b.sourceText || '').toLowerCase().includes(q) ||
      (b.documentTitle || '').toLowerCase().includes(q) ||
      (b.clauseType || '').toLowerCase().includes(q)
    );
  }

  return items;
}

async function createUserBookmark(userId, rawPayload) {
  const normalized = normalizeBookmarkPayload(rawPayload);

  if (!normalized.documentId || !mongoose.Types.ObjectId.isValid(String(normalized.documentId))) {
    return { error: { status: 400, code: 'INVALID_DOCUMENT_ID', message: 'Valid documentId is required.' } };
  }

  if (!normalized.riskId && !normalized.clauseId) {
    return { error: { status: 400, code: 'SOURCE_IDENTITY_REQUIRED', message: 'Immutable riskId or clauseId is required for bookmark identity.' } };
  }

  // Ownership check on non-deleted document
  const doc = await Document.findOne({ _id: normalized.documentId, userId, isDeleted: { $ne: true } })
    .select('_id userId originalName documentRevision version')
    .lean();
  if (!doc) {
    const existsOther = await Document.findById(normalized.documentId).select('_id').lean();
    if (existsOther) {
      return { error: { status: 403, code: 'FORBIDDEN', message: 'You do not have permission to bookmark this document.' } };
    }
    return { error: { status: 404, code: 'DOCUMENT_NOT_FOUND', message: 'Source document not found or deleted.' } };
  }

  // Validate source reference exists inside RiskFinding or AnalysisResult when available
  if (normalized.riskId) {
    const rf = await RiskFinding.findOne({ documentId: doc._id, userId }).select('flaggedClauses sourceRevision').lean();
    if (rf && Array.isArray(rf.flaggedClauses) && rf.flaggedClauses.length > 0) {
      const matchedFinding = rf.flaggedClauses.find(
        (fc) => String(fc.riskId || '') === normalized.riskId || String(fc._id || '') === normalized.riskId
      );
      if (!matchedFinding && !rawPayload._skipStrictSourceCheck) {
        // Check AnalysisResult clauses too in case riskId was clause-derived
        const ar = await AnalysisResult.findOne({ documentId: doc._id }).select('clauses').lean();
        const inClauses = Array.isArray(ar?.clauses) && ar.clauses.some((c) => String(c.clauseId || '') === normalized.riskId);
        if (!inClauses) {
          return { error: { status: 404, code: 'SOURCE_NOT_FOUND', message: 'Referenced risk finding was not found in this document.' } };
        }
      }
      if (!rawPayload.documentRevision && rf.sourceRevision) {
        normalized.documentRevision = String(rf.sourceRevision);
      }
    }
  }

  if (!rawPayload.documentRevision && doc.documentRevision) {
    normalized.documentRevision = String(doc.documentRevision);
  }
  normalized.documentTitle = normalized.documentTitle || doc.originalName;

  // Duplicate check keyed by immutable (userId, documentId, riskId | clauseId)
  const dupQuery = normalized.riskId
    ? { userId, documentId: doc._id, riskId: normalized.riskId }
    : { userId, documentId: doc._id, clauseId: normalized.clauseId };

  const existing = await Bookmark.findOne(dupQuery).lean();
  if (existing) {
    return {
      duplicate: true,
      bookmark: toBookmarkDTO(existing, new Map([[String(doc._id), { originalName: doc.originalName, isDeleted: false, currentRevision: normalized.documentRevision }]])),
    };
  }

  const created = await Bookmark.create({
    userId,
    ...normalized,
  });

  return {
    created: true,
    bookmark: toBookmarkDTO(created, new Map([[String(doc._id), { originalName: doc.originalName, isDeleted: false, currentRevision: normalized.documentRevision }]])),
  };
}

async function getBookmarkById(bookmarkId, userId) {
  if (!bookmarkId || !mongoose.Types.ObjectId.isValid(String(bookmarkId))) {
    return { error: { status: 400, code: 'INVALID_ID', message: 'Invalid bookmark ID.' } };
  }
  const bookmark = await Bookmark.findOne({ _id: bookmarkId, userId }).lean();
  if (!bookmark) {
    return { found: false };
  }
  const docStateMap = await buildDocumentStateMap([bookmark.documentId]);
  return { found: true, bookmark: toBookmarkDTO(bookmark, docStateMap) };
}

async function deleteBookmarkById(bookmarkId, userId) {
  if (!bookmarkId || !mongoose.Types.ObjectId.isValid(String(bookmarkId))) {
    return { error: { status: 400, code: 'INVALID_ID', message: 'Invalid bookmark ID.' } };
  }
  const deleted = await Bookmark.findOneAndDelete({ _id: bookmarkId, userId }).lean();
  if (!deleted) {
    return { found: false };
  }
  return { found: true, deletedId: String(deleted._id) };
}

async function listDocumentBookmarks(documentId, userId) {
  if (!documentId || !mongoose.Types.ObjectId.isValid(String(documentId))) {
    return { error: { status: 400, code: 'INVALID_ID', message: 'Invalid document ID.' } };
  }
  const doc = await Document.findOne({ _id: documentId, userId, isDeleted: { $ne: true } }).select('_id').lean();
  if (!doc) {
    return { found: false };
  }
  const items = await listUserBookmarks(userId, { documentId });
  return { found: true, bookmarks: items };
}

async function migrateLegacyBookmarks(userId, legacyItems = []) {
  if (!Array.isArray(legacyItems)) {
    return { migrated: [], skippedDuplicates: 0, unmigrated: [] };
  }

  const migrated = [];
  let skippedDuplicates = 0;
  const unmigrated = [];

  for (const item of legacyItems) {
    if (!item || typeof item !== 'object' || !item.documentId || !mongoose.Types.ObjectId.isValid(String(item.documentId))) {
      unmigrated.push(item);
      continue;
    }

    const doc = await Document.findOne({ _id: item.documentId, userId, isDeleted: { $ne: true } })
      .select('_id originalName documentRevision version')
      .lean();
    if (!doc) {
      unmigrated.push(item);
      continue;
    }

    // Attempt to match real immutable riskId in RiskFinding before falling back to deterministic legacy hash
    let resolvedRiskId = item.riskId ? String(item.riskId) : null;
    if (!resolvedRiskId) {
      const rf = await RiskFinding.findOne({ documentId: doc._id, userId }).select('flaggedClauses').lean();
      const matched = (rf?.flaggedClauses || []).find(
        (fc) =>
          (item.clauseText && fc.clauseText === item.clauseText) ||
          (item.clauseType && fc.clauseType === item.clauseType && Number(fc.page || 1) === Number(item.page || 1))
      );
      if (matched) {
        resolvedRiskId = String(matched.riskId || matched._id || `legacy:${doc._id}:${matched.clauseType}:${matched.page || 1}`);
      } else {
        unmigrated.push(item);
        continue;
      }
    }

    const res = await createUserBookmark(userId, {
      ...item,
      documentId: doc._id,
      documentRevision: item.documentRevision || doc.documentRevision || `v${doc.version || 1}`,
      documentTitle: item.documentTitle || doc.originalName,
      riskId: resolvedRiskId,
      _skipStrictSourceCheck: true,
    });

    if (res.error) {
      unmigrated.push(item);
    } else if (res.duplicate) {
      skippedDuplicates += 1;
    } else if (res.bookmark) {
      migrated.push(res.bookmark);
    }
  }

  return { migrated, skippedDuplicates, unmigrated };
}

module.exports = {
  normalizeBookmarkPayload,
  listUserBookmarks,
  createUserBookmark,
  getBookmarkById,
  deleteBookmarkById,
  listDocumentBookmarks,
  migrateLegacyBookmarks,
};
