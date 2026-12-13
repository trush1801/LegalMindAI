// ============================================================
// Normalized Obligations Persistence, Backfill & Paginated Query
// Phase 5 — Issue E
// ============================================================
const crypto = require('crypto');
const mongoose = require('mongoose');
const {
  Document,
  DocumentMetadata,
  AnalysisResult,
  ContractReminder,
  Obligation,
} = require('../models');
const {
  extractContractObligations,
  parseCalendarDate,
  toIsoDate,
  normalizeDisplayTerms,
} = require('../utils/contractObligationsHelper');

const TERMINAL_READABLE_STATUSES = ['completed', 'partially_processed'];
const ACTIVE_PROCESSING_STATUSES = ['pending', 'uploaded', 'queued', 'processing', 'retrying'];
const MAX_PAGE_LIMIT = 100;
const DEFAULT_PAGE_LIMIT = 20;

const AI_TYPE_TO_CATEGORY = {
  payment: 'PAYMENT_DEADLINE',
  penalty: 'PAYMENT_DEADLINE',
  refund: 'PAYMENT_DEADLINE',
  notification: 'NOTICE_PERIOD',
  renewal_notice: 'RENEWAL_DATE',
  termination: 'TERMINATION_DEADLINE',
  commencement: 'START_DATE',
  expiration: 'EXPIRATION_DATE',
  delivery: 'AFFIRMATIVE_OBLIGATION',
  reporting: 'AFFIRMATIVE_OBLIGATION',
  confidentiality: 'AFFIRMATIVE_OBLIGATION',
  indemnification: 'AFFIRMATIVE_OBLIGATION',
  maintenance: 'AFFIRMATIVE_OBLIGATION',
  access: 'AFFIRMATIVE_OBLIGATION',
  services: 'AFFIRMATIVE_OBLIGATION',
  other: 'AFFIRMATIVE_OBLIGATION',
};

function computeDocumentRevision(document, analysis, metadata) {
  return String(
    document?.documentRevision ||
    metadata?.sourceRevision ||
    analysis?.sourceRevision ||
    `v${document?.version || 1}-r0`
  );
}

function stableObligationId(seedParts) {
  const digest = crypto
    .createHash('sha256')
    .update(seedParts.map((v) => String(v ?? '')).join('|'))
    .digest('hex');
  return digest.slice(0, 24);
}

function todayUtcDate() {
  const now = new Date();
  return new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate(), 0, 0, 0, 0));
}

function deriveStatusFromNormalized(dateType, dueDate, rawStatus) {
  if (rawStatus === 'completed' || rawStatus === 'dismissed') return rawStatus;
  if (dateType === 'absolute' && dueDate instanceof Date && !isNaN(dueDate.getTime())) {
    const today = todayUtcDate();
    if (dueDate.getTime() < today.getTime()) return 'overdue';
    const diffDays = Math.round((dueDate.getTime() - today.getTime()) / 86400000);
    if (diffDays <= 14) return 'due_soon';
    return 'upcoming';
  }
  if (dateType === 'conditional') return 'conditional';
  if (dateType === 'recurring') return 'recurring';
  if (dateType === 'relative') return 'active';
  return 'undetermined';
}

function derivePriority(category, dateType, dueDate, mandatory = true, rawPriority = null) {
  if (['critical', 'high', 'medium', 'low'].includes(String(rawPriority || '').toLowerCase())) {
    return String(rawPriority).toLowerCase();
  }
  if (dateType === 'absolute' && dueDate instanceof Date && !isNaN(dueDate.getTime())) {
    const diffDays = Math.round((dueDate.getTime() - todayUtcDate().getTime()) / 86400000);
    if (diffDays < 0) return 'critical';
    if (diffDays <= 14) return 'high';
    if (diffDays <= 60) return 'medium';
    return 'low';
  }
  if (['PAYMENT_DEADLINE', 'TERMINATION_DEADLINE', 'EXPIRATION_DATE', 'RENEWAL_DATE'].includes(category) && mandatory) {
    return 'high';
  }
  if (category === 'NOTICE_PERIOD') return 'medium';
  return 'low';
}

function normalizeDateType(rawDateType, parsedDueDate, certainty, recurrence, deadlineText) {
  const lower = String(rawDateType || '').toLowerCase();
  if (['absolute', 'relative', 'conditional', 'recurring', 'undetermined'].includes(lower)) {
    if (lower === 'absolute' && !parsedDueDate) return 'undetermined';
    return lower;
  }
  if (lower === 'explicit_calendar' || (parsedDueDate instanceof Date && !isNaN(parsedDueDate.getTime()))) {
    return parsedDueDate ? 'absolute' : 'undetermined';
  }
  if (recurrence || /every\s+month|each(?:\s+calendar)?\s+month|monthly|annually|weekly|recurring/i.test(String(deadlineText || ''))) {
    return 'recurring';
  }
  if (lower === 'conditional_trigger' || certainty === 'CONDITIONAL' || certainty === 'UNCERTAIN') {
    return 'conditional';
  }
  if (lower === 'relative_duration' || certainty === 'INFERRED') {
    return 'relative';
  }
  return 'undetermined';
}

function sanitizeParty(rawParty) {
  const trimmed = String(rawParty || '').trim();
  if (!trimmed || /^specified in agreement$|^not specified$|^all parties$|^obligated party$|^none$/i.test(trimmed)) {
    return 'unknown';
  }
  return trimmed;
}

function buildNormalizedFromAIItem(so, idx, ctx) {
  if (!so || typeof so !== 'object') return null;
  const { documentId, ownerId, documentRevision, documentName, documentStatus, detectedLanguage } = ctx;

  const sourceText = String(so.supporting_evidence || so.supportingEvidence || so.source_text || so.action || '').trim();
  const action = String(so.action || so.obligation || so.title || '').trim();
  if (!action && !sourceText) return null;

  const rawType = String(so.obligation_type || so.obligationType || 'other').toLowerCase();
  const category = so.category || AI_TYPE_TO_CATEGORY[rawType] || 'AFFIRMATIVE_OBLIGATION';

  const originalDateText = String(
    so.original_date_text || so.originalDateText || so.deadline || so.due_date || 'Not Specified'
  ).trim();

  // Only treat an explicit calendar date as dueDate; NEVER fabricate dates from relative/conditional strings
  const candidateDateInput = so.due_date || so.dueDate || (/^(absolute|explicit)/i.test(String(so.date_type || '')) ? originalDateText : originalDateText);
  const parsedExplicit = parseCalendarDate(String(candidateDateInput || ''));
  const recurrence = so.frequency || so.recurrence || null;
  const certaintyRaw = String(so.certainty || '').toUpperCase();
  const dateType = normalizeDateType(so.date_type || so.dateType, parsedExplicit, certaintyRaw, recurrence, `${originalDateText} ${action}`);
  const dueDate = dateType === 'absolute' ? parsedExplicit : null;

  const certainty = ['EXPLICIT', 'INFERRED', 'CONDITIONAL', 'UNCERTAIN'].includes(certaintyRaw)
    ? certaintyRaw
    : dateType === 'absolute'
      ? 'EXPLICIT'
      : dateType === 'conditional'
        ? 'CONDITIONAL'
        : dateType === 'relative' || dateType === 'recurring'
          ? 'INFERRED'
          : 'UNCERTAIN';

  const condition = Array.isArray(so.conditions) && so.conditions.length > 0
    ? so.conditions.join('; ')
    : (so.condition || so.triggering_event || null);

  const section = String(so.source_clause || so.section || so.clause_number || 'General Terms').trim();
  const sourcePage = Number.isFinite(Number(so.source_page || so.page)) ? Math.max(1, Number(so.source_page || so.page)) : 1;
  const sourcePassageId = so.source_passage_id || so.source_chunk_id || null;
  const sourceCharStart = Number.isFinite(Number(so.char_start)) ? Number(so.char_start) : null;
  const sourceCharEnd = Number.isFinite(Number(so.char_end)) ? Number(so.char_end) : null;

  const responsibleParty = sanitizeParty(so.responsible_party || so.bound_party || so.responsible_role);
  const beneficiaryParty = so.beneficiary ? sanitizeParty(so.beneficiary) : null;
  const mandatory = so.mandatory !== false;

  const title = normalizeDisplayTerms(String(so.title || so.object || action).slice(0, 120));
  const obligationId = String(
    so.obligation_id || so.id || stableObligationId([documentId, documentRevision, 'ai', sourcePassageId || section, title.toLowerCase(), idx])
  );

  return {
    obligationId,
    documentId,
    documentRevision,
    ownerId,
    obligationType: rawType || category,
    category,
    title: title || 'Contractual Obligation',
    description: action || sourceText.slice(0, 260),
    responsibleParty,
    beneficiaryParty: beneficiaryParty === 'unknown' ? null : beneficiaryParty,
    dueDate,
    originalDateText: originalDateText || 'Not Specified',
    dateType,
    certainty,
    condition: condition ? String(condition) : null,
    recurrence: recurrence ? String(recurrence) : null,
    status: deriveStatusFromNormalized(dateType, dueDate, so.status),
    priority: derivePriority(category, dateType, dueDate, mandatory, so.priority),
    sourceText: sourceText || action,
    sourcePage,
    sourceSection: section,
    sourcePassageId,
    sourceCharStart,
    sourceCharEnd,
    extractionConfidence: Number.isFinite(Number(so.extraction_confidence)) ? Number(so.extraction_confidence) : (dueDate ? 0.85 : 0.72),
    validationStatus: String(so.validation_status || 'SUPPORTED'),
    detectedLanguage: String(so.detected_language || detectedLanguage || 'en'),
    documentName,
    documentStatus,
    reminderApplicable: Boolean(dueDate || category === 'PAYMENT_DEADLINE' || category === 'NOTICE_PERIOD' || category === 'RENEWAL_DATE'),
    extractedAt: new Date(),
  };
}

function buildNormalizedFromHelperItem(item, idx, ctx) {
  if (!item || typeof item !== 'object') return null;
  const { documentId, ownerId, documentRevision, documentName, documentStatus, detectedLanguage } = ctx;

  // Skip synthetic empty placeholders so genuinely empty docs don't fabricate fake obligations
  if (item.id === 'ob-start-date-missing' || item.id === 'ob-expiration-date-indefinite') {
    return null;
  }

  const parsedExplicit = parseCalendarDate(item.parsedDate || item.parsedDueDate || null);
  const originalDateText = String(item.rawDateText || item.date || item.formattedDueDate || 'Not Specified').trim();
  const recurrence = /every\s+month|each(?:\s+calendar)?\s+month|monthly|annually|weekly/i.test(originalDateText)
    ? originalDateText
    : null;
  const dateType = normalizeDateType(item.dateType, parsedExplicit, item.certainty, recurrence, `${originalDateText} ${item.title || ''}`);
  const dueDate = dateType === 'absolute' ? parsedExplicit : null;
  const certainty = ['EXPLICIT', 'INFERRED', 'CONDITIONAL', 'UNCERTAIN'].includes(String(item.certainty || '').toUpperCase())
    ? String(item.certainty).toUpperCase()
    : (dueDate ? 'EXPLICIT' : 'UNCERTAIN');

  const category = item.category || 'AFFIRMATIVE_OBLIGATION';
  const title = normalizeDisplayTerms(String(item.title || item.actionRequired || 'Contractual Obligation').slice(0, 140));
  const section = String(item.section || 'General Terms').trim();
  const sourceText = String(item.sourcePassage || item.supportingEvidence || item.actionRequired || '').trim();
  const obligationId = String(
    item.id || stableObligationId([documentId, documentRevision, 'helper', section, title.toLowerCase(), idx])
  );

  return {
    obligationId,
    documentId,
    documentRevision,
    ownerId,
    obligationType: String(category).toLowerCase(),
    category,
    title: title || 'Contractual Obligation',
    description: String(item.actionRequired || item.action || title),
    responsibleParty: sanitizeParty(item.party || item.boundParty),
    beneficiaryParty: null,
    dueDate,
    originalDateText,
    dateType,
    certainty,
    condition: item.uncertaintyReason ? String(item.uncertaintyReason) : null,
    recurrence,
    status: deriveStatusFromNormalized(dateType, dueDate, null),
    priority: derivePriority(category, dateType, dueDate, true, null),
    sourceText: sourceText || String(item.actionRequired || title),
    sourcePage: Number.isFinite(Number(item.page)) ? Math.max(1, Number(item.page)) : 1,
    sourceSection: section,
    sourcePassageId: item.sourcePassageId || null,
    sourceCharStart: Number.isFinite(Number(item.charStart)) ? Number(item.charStart) : null,
    sourceCharEnd: Number.isFinite(Number(item.charEnd)) ? Number(item.charEnd) : null,
    extractionConfidence: dueDate ? 0.85 : 0.72,
    validationStatus: 'SUPPORTED',
    detectedLanguage: String(detectedLanguage || 'en'),
    documentName,
    documentStatus,
    reminderApplicable: Boolean(item.reminderApplicable || dueDate),
    extractedAt: new Date(),
  };
}

function deduplicateNormalizedObligations(records) {
  const seenIds = new Set();
  const seenSemantic = new Set();
  const output = [];

  for (const rec of records) {
    if (!rec) continue;
    if (seenIds.has(rec.obligationId)) continue;

    const dateSig = rec.dueDate ? toIsoDate(rec.dueDate) : String(rec.originalDateText || '').toLowerCase().replace(/\W+/g, ' ').trim();
    const actionSig = String(rec.description || rec.title || '').toLowerCase().replace(/\W+/g, ' ').trim().slice(0, 80);
    const semanticKey = `${rec.category}|${dateSig}|${rec.sourceSection}|${actionSig.slice(0, 48)}`;
    const evidenceOverlapKey = rec.sourcePassageId
      ? `${rec.sourcePassageId}|${actionSig.slice(0, 64)}|${dateSig}`
      : `${rec.category}|${dateSig}|${rec.responsibleParty}|${actionSig}`;

    if (seenSemantic.has(semanticKey) || seenSemantic.has(evidenceOverlapKey)) {
      continue;
    }

    seenIds.add(rec.obligationId);
    seenSemantic.add(semanticKey);
    seenSemantic.add(evidenceOverlapKey);
    output.push(rec);
  }
  return output;
}

/**
 * Normalize & persist all obligations for a single document revision idempotently.
 */
async function persistNormalizedObligationsForDocument({ document, analysis, metadata, structuredObligations = null }) {
  if (!document || !document._id || !document.userId) return [];

  const documentId = document._id;
  const ownerId = document.userId;
  const documentRevision = computeDocumentRevision(document, analysis, metadata);
  const ctx = {
    documentId,
    ownerId,
    documentRevision,
    documentName: document.originalName || 'Contract',
    documentStatus: document.processingStatus || 'completed',
    detectedLanguage: metadata?.detectedLanguage || document.detectedLanguage || 'en',
  };

  const aiItems = Array.isArray(structuredObligations)
    ? structuredObligations
    : (Array.isArray(analysis?.structuredObligations) ? analysis.structuredObligations : []);

  const candidates = [];

  // 1. Prefer high-provenance AI structured obligations first
  for (let i = 0; i < aiItems.length; i += 1) {
    const norm = buildNormalizedFromAIItem(aiItems[i], i, ctx);
    if (norm) candidates.push(norm);
  }

  // 2. Also incorporate date milestones / clause patterns extracted once at ingestion time
  //    (avoids losing explicit Commencement/Expiration dates or legacy clauses while never overwriting sourceText)
  if (document && (analysis || metadata)) {
    const helperRes = extractContractObligations(document, analysis || { structuredObligations: aiItems }, metadata);
    const helperItems = Array.isArray(helperRes?.timeline) ? helperRes.timeline : [];
    for (let i = 0; i < helperItems.length; i += 1) {
      // Skip items synthesized from aiItems again (prefix ob-ai-)
      if (String(helperItems[i]?.id || '').startsWith('ob-ai-')) continue;
      const norm = buildNormalizedFromHelperItem(helperItems[i], i, ctx);
      if (norm) candidates.push(norm);
    }
  }

  const deduped = deduplicateNormalizedObligations(candidates);

  if (deduped.length > 0) {
    const ops = deduped.map((rec) => ({
      updateOne: {
        filter: { documentId, documentRevision, obligationId: rec.obligationId },
        update: { $set: rec },
        upsert: true,
      },
    }));
    await Obligation.bulkWrite(ops, { ordered: false });
    const currentIds = deduped.map((r) => r.obligationId);
    await Obligation.deleteMany({
      documentId,
      $or: [
        { documentRevision: { $ne: documentRevision } },
        { obligationId: { $nin: currentIds } },
      ],
    });
  } else {
    await Obligation.deleteMany({ documentId });
  }

  return deduped;
}

/**
 * Ensure a legacy document completed before Phase 5 is backfilled once into Obligation.
 */
async function ensureDocumentObligationsPersisted(document, analysis = null, metadata = null) {
  if (!document || !document._id) return [];
  const rev = computeDocumentRevision(document, analysis, metadata);
  const existing = await Obligation.find({
    documentId: document._id,
    documentRevision: rev,
  }).lean();
  if (existing.length > 0) return existing;

  const docAnalysis = analysis || await AnalysisResult.findOne({ documentId: document._id }).lean();
  const docMeta = metadata || await DocumentMetadata.findOne({ documentId: document._id }).lean();

  // Avoid repeatedly backfilling docs that genuinely have no extracted text, clauses, summary, or structured obligations
  const hasAnySignal = Boolean(
    (docAnalysis?.structuredObligations && docAnalysis.structuredObligations.length > 0) ||
    (docAnalysis?.clauses && docAnalysis.clauses.length > 0) ||
    (docMeta?.extractedText && docMeta.extractedText.trim())
  );
  if (!hasAnySignal) return [];

  await persistNormalizedObligationsForDocument({
    document,
    analysis: docAnalysis,
    metadata: docMeta,
  });

  return Obligation.find({ documentId: document._id, documentRevision: rev }).lean();
}

/**
 * Controlled idempotent backfill for legacy user documents lacking normalized Obligation records.
 */
async function backfillUserLegacyObligations(userId, docList = null) {
  const docs = docList || await Document.find({
    userId,
    isDeleted: { $ne: true },
    processingStatus: { $in: TERMINAL_READABLE_STATUSES },
  }).select('_id userId originalName filePath fileFormat documentType detectedLanguage processingStatus documentRevision version').lean();

  if (docs.length === 0) return 0;

  const docIdsWithObs = new Set(
    (await Obligation.distinct('documentId', { ownerId: userId })).map((id) => String(id))
  );

  // Also ensure active revision matches; only inspect docs absent from Obligation collection
  const missingDocs = docs.filter((d) => !docIdsWithObs.has(String(d._id)));
  if (missingDocs.length === 0) return 0;

  let persistedCount = 0;
  for (const doc of missingDocs) {
    try {
      const [analysis, metadata] = await Promise.all([
        AnalysisResult.findOne({ documentId: doc._id }).lean(),
        DocumentMetadata.findOne({ documentId: doc._id }).lean(),
      ]);
      const rows = await persistNormalizedObligationsForDocument({ document: doc, analysis, metadata });
      persistedCount += rows.length;
    } catch {
      // Skip failing individual legacy doc safely without breaking caller
    }
  }
  return persistedCount;
}

function toLegacyCompatibleObligationDTO(rec, reminderMap = {}) {
  const idStr = String(rec.obligationId || rec._id);
  const reminder = reminderMap[idStr] || null;
  const dueIso = rec.dueDate ? toIsoDate(rec.dueDate) : null;
  const cleanDateDisplay = rec.dateType === 'absolute' && dueIso
    ? dueIso
    : normalizeDisplayTerms(rec.originalDateText || 'Not Specified');

  const compatDateType = rec.dateType === 'absolute'
    ? 'explicit_calendar'
    : (rec.dateType === 'relative' || rec.dateType === 'recurring')
      ? 'relative_duration'
      : 'conditional_trigger';

  return {
    // Phase 5 canonical normalized contract fields
    obligationId: idStr,
    documentId: rec.documentId,
    documentRevision: rec.documentRevision,
    ownerId: rec.ownerId,
    obligationType: rec.obligationType,
    category: rec.category,
    title: rec.title,
    description: rec.description || rec.title,
    responsibleParty: rec.responsibleParty || 'unknown',
    beneficiaryParty: rec.beneficiaryParty || null,
    dueDate: dueIso,
    originalDateText: rec.originalDateText || cleanDateDisplay,
    dateType: rec.dateType || 'undetermined',
    legacyDateType: compatDateType,
    condition: rec.condition || null,
    recurrence: rec.recurrence || null,
    status: rec.status || 'active',
    priority: rec.priority || 'medium',
    sourceText: rec.sourceText || '',
    sourcePage: rec.sourcePage || 1,
    sourceSection: rec.sourceSection || 'General Terms',
    sourcePassageId: rec.sourcePassageId || null,
    sourceCharStart: rec.sourceCharStart ?? null,
    sourceCharEnd: rec.sourceCharEnd ?? null,
    extractionConfidence: rec.extractionConfidence ?? 0.75,
    validationStatus: rec.validationStatus || 'SUPPORTED',
    detectedLanguage: rec.detectedLanguage || 'en',

    // UI & legacy ContractReminder / ObligationsPage compatibility fields
    id: idStr,
    documentTitle: rec.documentName || 'Contract',
    documentName: rec.documentName || 'Contract',
    documentStatus: rec.documentStatus || 'completed',
    date: cleanDateDisplay,
    rawDateText: rec.originalDateText || cleanDateDisplay,
    formattedDueDate: cleanDateDisplay,
    parsedDate: dueIso,
    parsedDueDate: dueIso,
    certainty: rec.certainty || (dueIso ? 'EXPLICIT' : 'UNCERTAIN'),
    uncertaintyReason: rec.condition || null,
    party: rec.responsibleParty || 'unknown',
    boundParty: rec.responsibleParty || 'unknown',
    action: rec.description || rec.title,
    actionRequired: rec.description || rec.title,
    sourcePassage: rec.sourceText || '',
    supportingEvidence: rec.sourceText || '',
    page: rec.sourcePage || 1,
    section: rec.sourceSection || 'General Terms',
    reminderApplicable: Boolean(rec.reminderApplicable || dueIso),
    hasActiveReminder: Boolean(reminder && (reminder.status === 'scheduled' || reminder.status === 'active')),
    activeReminder: reminder ? {
      id: reminder._id,
      reminderDate: reminder.reminderDate,
      dueDate: reminder.dueDate,
      notificationChannel: reminder.notificationChannel,
    } : null,
    reminder,
  };
}

function summarizeRecords(records, activeRemindersCount = 0) {
  let explicitDates = 0;
  let relativeDurations = 0;
  let conditionalTriggers = 0;
  let recurringObligations = 0;
  let undeterminedDates = 0;
  let overdueCount = 0;

  for (const r of records) {
    if (r.dateType === 'absolute') explicitDates += 1;
    else if (r.dateType === 'relative') relativeDurations += 1;
    else if (r.dateType === 'conditional') conditionalTriggers += 1;
    else if (r.dateType === 'recurring') recurringObligations += 1;
    else undeterminedDates += 1;

    if (r.status === 'overdue') overdueCount += 1;
  }

  return {
    total: records.length,
    explicitDates,
    relativeDurations,
    conditionalTriggers,
    recurringObligations,
    undeterminedDates,
    inferredOrConditional: relativeDurations + conditionalTriggers + recurringObligations + undeterminedDates,
    overdueCount,
    activeRemindersCount,
  };
}

/**
 * Retrieve persisted obligations for a single document (no repeat full regex extraction on every GET).
 */
async function getPersistedDocumentObligations(document, analysis, metadata) {
  const rows = await ensureDocumentObligationsPersisted(document, analysis, metadata);
  const reminders = await ContractReminder.find({ documentId: document._id }).sort({ reminderDate: 1 }).lean();
  const reminderMap = {};
  for (const r of reminders) {
    reminderMap[r.obligationId] = r;
  }

  const normalized = rows.map((r) => toLegacyCompatibleObligationDTO({
    ...r,
    documentName: r.documentName || document.originalName,
    documentStatus: r.documentStatus || document.processingStatus,
  }, reminderMap));

  const activeRemindersCount = reminders.filter((r) => r.status === 'scheduled' || r.status === 'active').length;
  return {
    summary: summarizeRecords(rows, activeRemindersCount),
    timeline: normalized,
    obligations: normalized,
    reminders,
  };
}

function escapeRegex(value) {
  return String(value || '').replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

/**
 * MongoDB-backed filtering, summary calculation, and pagination across all user documents.
 */
async function queryPaginatedUpcomingObligations(userId, query = {}) {
  const ownerObjectId = mongoose.Types.ObjectId.isValid(String(userId))
    ? new mongoose.Types.ObjectId(String(userId))
    : userId;

  const page = Math.max(1, parseInt(query.page, 10) || 1);
  const limitRaw = parseInt(query.limit, 10) || DEFAULT_PAGE_LIMIT;
  const limit = Math.min(MAX_PAGE_LIMIT, Math.max(1, limitRaw));
  const skip = (page - 1) * limit;

  // Fetch lightweight ID headers ONLY (never metadata.extractedText or giant blobs)
  const [readableDocs, processingCount] = await Promise.all([
    Document.find({
      userId: ownerObjectId,
      isDeleted: { $ne: true },
      processingStatus: { $in: TERMINAL_READABLE_STATUSES },
    }).select('_id originalName processingStatus documentRevision version').lean(),
    Document.countDocuments({
      userId: ownerObjectId,
      isDeleted: { $ne: true },
      processingStatus: { $in: ACTIVE_PROCESSING_STATUSES },
    }),
  ]);

  if (readableDocs.length > 0 && query.skipBackfill !== true) {
    await backfillUserLegacyObligations(ownerObjectId, readableDocs);
  }

  const activeDocIds = readableDocs.map((d) => d._id);
  const emptySummary = summarizeRecords([], 0);
  if (activeDocIds.length === 0) {
    return {
      obligations: [],
      timeline: [],
      reminders: [],
      summary: emptySummary,
      processingCount,
      pagination: { page, limit, total: 0, totalPages: 1, hasNextPage: false, hasPrevPage: false },
    };
  }

  const match = {
    ownerId: ownerObjectId,
    documentId: { $in: activeDocIds },
  };

  if (query.documentId && mongoose.Types.ObjectId.isValid(String(query.documentId))) {
    const requestedDocId = new mongoose.Types.ObjectId(String(query.documentId));
    const owned = activeDocIds.some((id) => String(id) === String(requestedDocId));
    if (!owned) {
      return {
        obligations: [],
        timeline: [],
        reminders: [],
        summary: emptySummary,
        processingCount,
        pagination: { page, limit, total: 0, totalPages: 1, hasNextPage: false, hasPrevPage: false },
      };
    }
    match.documentId = requestedDocId;
  }

  if (query.category && query.category !== 'ALL') {
    match.category = String(query.category);
  }

  if (query.priority && query.priority !== 'ALL') {
    match.priority = String(query.priority).toLowerCase();
  }

  if (query.status && query.status !== 'ALL') {
    const st = String(query.status).toLowerCase();
    if (st === 'active') {
      match.status = { $in: ['active', 'upcoming', 'due_soon', 'conditional', 'recurring', 'undetermined'] };
    } else {
      match.status = st;
    }
  }

  if (query.certainty && query.certainty !== 'ALL') {
    const cert = String(query.certainty).toUpperCase();
    if (cert === 'EXPLICIT') {
      match.dateType = 'absolute';
    } else if (cert === 'INFERRED' || cert === 'RELATIVE') {
      match.dateType = { $in: ['relative', 'recurring'] };
    } else if (cert === 'UNCERTAIN' || cert === 'CONDITIONAL') {
      match.dateType = { $in: ['conditional', 'undetermined'] };
    }
  }

  const dateFilter = {};
  if (query.dateFrom) {
    const df = parseCalendarDate(String(query.dateFrom));
    if (df) dateFilter.$gte = df;
  }
  if (query.dateTo) {
    const dt = parseCalendarDate(String(query.dateTo));
    if (dt) dateFilter.$lte = new Date(dt.getTime() + 86399999);
  }
  if (Object.keys(dateFilter).length > 0) {
    match.dueDate = dateFilter;
  }

  if (query.search && String(query.search).trim()) {
    const safeRegex = new RegExp(escapeRegex(String(query.search).trim()), 'i');
    match.$or = [
      { title: safeRegex },
      { description: safeRegex },
      { documentName: safeRegex },
      { sourceText: safeRegex },
      { originalDateText: safeRegex },
      { responsibleParty: safeRegex },
      { sourceSection: safeRegex },
    ];
  }

  const [facetResult] = await Obligation.aggregate([
    { $match: match },
    {
      $facet: {
        summaryRows: [
          {
            $group: {
              _id: null,
              total: { $sum: 1 },
              explicitDates: { $sum: { $cond: [{ $eq: ['$dateType', 'absolute'] }, 1, 0] } },
              relativeDurations: { $sum: { $cond: [{ $eq: ['$dateType', 'relative'] }, 1, 0] } },
              conditionalTriggers: { $sum: { $cond: [{ $eq: ['$dateType', 'conditional'] }, 1, 0] } },
              recurringObligations: { $sum: { $cond: [{ $eq: ['$dateType', 'recurring'] }, 1, 0] } },
              undeterminedDates: { $sum: { $cond: [{ $eq: ['$dateType', 'undetermined'] }, 1, 0] } },
              overdueCount: { $sum: { $cond: [{ $eq: ['$status', 'overdue'] }, 1, 0] } },
            },
          },
        ],
        items: [
          {
            $addFields: {
              hasDueDate: { $cond: [{ $ifNull: ['$dueDate', false] }, 0, 1] },
            },
          },
          { $sort: { hasDueDate: 1, dueDate: 1, priority: 1, createdAt: 1, _id: 1 } },
          { $skip: skip },
          { $limit: limit },
        ],
      },
    },
  ]);

  const rawSummary = (facetResult?.summaryRows && facetResult.summaryRows[0]) || {
    total: 0,
    explicitDates: 0,
    relativeDurations: 0,
    conditionalTriggers: 0,
    recurringObligations: 0,
    undeterminedDates: 0,
    overdueCount: 0,
  };
  const pageItems = facetResult?.items || [];

  const reminderFilter = {
    userId: ownerObjectId,
    documentId: match.documentId || { $in: activeDocIds },
  };
  const userReminders = await ContractReminder.find(reminderFilter).sort({ reminderDate: 1 }).lean();
  const reminderMap = {};
  for (const r of userReminders) {
    reminderMap[`${r.documentId}:${r.obligationId}`] = r;
  }

  const activeRemindersCount = userReminders.filter((r) => r.status === 'scheduled' || r.status === 'active').length;

  const docNameMap = new Map(readableDocs.map((d) => [String(d._id), d]));
  const obligations = pageItems.map((rec) => {
    const docMeta = docNameMap.get(String(rec.documentId));
    const rem = reminderMap[`${rec.documentId}:${rec.obligationId}`] || null;
    const dto = toLegacyCompatibleObligationDTO({
      ...rec,
      documentName: rec.documentName || docMeta?.originalName || 'Contract',
      documentStatus: rec.documentStatus || docMeta?.processingStatus || 'completed',
    }, { [String(rec.obligationId)]: rem });
    return dto;
  });

  const total = rawSummary.total || 0;
  const totalPages = Math.max(1, Math.ceil(total / limit));

  return {
    obligations,
    timeline: obligations,
    reminders: userReminders,
    processingCount,
    summary: {
      total,
      explicitDates: rawSummary.explicitDates || 0,
      relativeDurations: rawSummary.relativeDurations || 0,
      conditionalTriggers: rawSummary.conditionalTriggers || 0,
      recurringObligations: rawSummary.recurringObligations || 0,
      undeterminedDates: rawSummary.undeterminedDates || 0,
      inferredOrConditional:
        (rawSummary.relativeDurations || 0) +
        (rawSummary.conditionalTriggers || 0) +
        (rawSummary.recurringObligations || 0) +
        (rawSummary.undeterminedDates || 0),
      overdueCount: rawSummary.overdueCount || 0,
      activeRemindersCount,
    },
    pagination: {
      page,
      limit,
      total,
      totalPages,
      hasNextPage: page < totalPages,
      hasPrevPage: page > 1,
    },
  };
}

async function deleteDocumentObligations(documentId) {
  return Obligation.deleteMany({ documentId });
}

async function deleteUserObligations(userId) {
  return Obligation.deleteMany({ ownerId: userId });
}

module.exports = {
  computeDocumentRevision,
  persistNormalizedObligationsForDocument,
  ensureDocumentObligationsPersisted,
  backfillUserLegacyObligations,
  getPersistedDocumentObligations,
  queryPaginatedUpcomingObligations,
  deleteDocumentObligations,
  deleteUserObligations,
  deriveStatusFromNormalized,
  normalizeDateType,
  TERMINAL_READABLE_STATUSES,
  ACTIVE_PROCESSING_STATUSES,
};
