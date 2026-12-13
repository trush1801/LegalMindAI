// ============================================================
// Document Service — Parts 01 to 10
// Business logic for document management & AI pipeline sync
// Communicates with FastAPI AI service for document processing
// ============================================================

const path     = require('path');
const fs       = require('fs');
const mongoose = require('mongoose');
const FormData = require('form-data');

const Document         = require('../models/Document.model');
const DocumentMetadata = require('../models/DocumentMetadata.model');
const AnalysisResult   = require('../models/AnalysisResult.model');
const RiskFinding      = require('../models/RiskFinding.model');
const ChatHistory      = require('../models/ChatHistory.model');
const Report           = require('../models/Report.model');
const ContractReminder = require('../models/ContractReminder.model');
const ProcessingJob    = require('../models/ProcessingJob.model');
const Obligation       = require('../models/Obligation.model');
const Bookmark         = require('../models/Bookmark.model');
const Notification     = require('../models/Notification.model');
const { enqueueProcessingJob, ACTIVE_DOC_STATUSES } = require('./processingJob.service');
const {
  computeDocumentRevision,
  persistNormalizedObligationsForDocument,
  getPersistedDocumentObligations,
  queryPaginatedUpcomingObligations,
} = require('./obligationNormalization.service');
const {
  getOrRenderCachedPageImage,
  deleteDocumentThumbnailCache,
  deleteUserThumbnailCache,
  getRevisionKey,
} = require('./pdfThumbnailCache.service');
const { formatDocumentAnswer } = require('./chatValidation');
const { randomUUID } = require('node:crypto');
const { DEFAULT_CONVERSATION, CONVERSATION_ID, revisionFor, matchesSourceRevision, selectedConversation, buildMemory, buildAnalysis, limitAssistantPayload } = require('./chatContext');
const { aiServiceClient } = require('./aiService');
const { getFormatFromMime } = require('../middleware/upload.middleware');
const { compareClauses, computeWordDiff } = require('../utils/diffHelper');
const { extractContractObligations, generateIcsCalendar } = require('../utils/contractObligationsHelper');
const config = require('../config/env');

const logger = {
  info:  (...a) => console.log('[document.service]', ...a),
  warn:  (...a) => console.warn('[document.service]', ...a),
  error: (...a) => console.error('[document.service]', ...a),
  debug: (...a) => {},
};

/**
 * Path-aware containment check (ERR-SEC-001 / Phase 2 Hardening)
 * Ensures targetPath resolves strictly within baseDir, preventing path traversal
 * and sibling prefix collision (e.g., /storage vs /storage_malicious).
 */
function isPathInsideDirectory(baseDir, targetPath) {
  if (!baseDir || !targetPath) return false;
  const resolvedBase = path.resolve(baseDir);
  const resolvedTarget = path.resolve(targetPath);
  const rel = path.relative(resolvedBase, resolvedTarget);
  return !rel.startsWith('..') && !path.isAbsolute(rel) && rel.length > 0;
}

/**
 * Resolves full document text with robust fallback hierarchy (ERR-DATA-001)
 * Hierarchy:
 *   1. metadata.extractedText (full extracted contract text)
 *   2. Reconstructed text from extracted clauses
 *   3. metadata.plainSummary (plain language summary fallback)
 */
function resolveDocFullText(doc) {
  if (doc?.metadata?.extractedText && typeof doc.metadata.extractedText === 'string' && doc.metadata.extractedText.trim().length > 0) {
    return doc.metadata.extractedText;
  }
  const clauses = doc?.analysis?.clauses || [];
  if (clauses.length > 0) {
    const reconstructed = clauses.map(c => c.text || '').filter(Boolean).join('\n\n');
    if (reconstructed.trim().length > 0) return reconstructed;
  }
  return doc?.metadata?.plainSummary || '';
}

// ── Document Type Configuration ───────────────────────────
const DOCUMENT_TYPES = {
  employment: {
    label:    'Employment',
    subtypes: ['Employment Contract', 'Offer Letter', 'Appointment Letter'],
  },
  property: {
    label:    'Property',
    subtypes: ['Rental Agreement', 'Lease Agreement', 'Sale Agreement'],
  },
  business: {
    label:    'Business',
    subtypes: ['Partnership Agreement', 'Service Agreement', 'Vendor Agreement'],
  },
  confidentiality: {
    label:    'Confidentiality',
    subtypes: ['NDA / Non-Disclosure Agreement'],
  },
  financial: {
    label:    'Financial',
    subtypes: ['Loan Agreement', 'Payment Agreement'],
  },
  legal: {
    label:    'Legal',
    subtypes: ['Power of Attorney', 'Affidavit', 'Legal Notice'],
  },
  digital: {
    label:    'Digital',
    subtypes: ['Privacy Policy', 'Terms & Conditions'],
  },
  corporate: {
    label:    'Corporate',
    subtypes: ['Shareholder Agreement', 'Consultancy Agreement'],
  },
  other: {
    label:    'Other',
    subtypes: [],
  },
};

// ── Validate Document Type & Subtype ──────────────────────
const validateDocumentType = (documentType, documentSubtype) => {
  if (!documentType || documentType === 'auto') return { valid: true, type: 'other', subtype: null };

  if (!DOCUMENT_TYPES[documentType]) {
    return {
      valid:   false,
      message: `Invalid document type: ${documentType}. Valid types: ${Object.keys(DOCUMENT_TYPES).join(', ')}`,
    };
  }

  if (documentSubtype) {
    const validSubtypes = DOCUMENT_TYPES[documentType].subtypes;
    if (validSubtypes.length > 0 && !validSubtypes.includes(documentSubtype)) {
      return {
        valid:   false,
        message: `Invalid subtype "${documentSubtype}" for type "${documentType}". Valid subtypes: ${validSubtypes.join(', ')}`,
      };
    }
  }

  return { valid: true, type: documentType, subtype: documentSubtype || null };
};

// ── Create Base Document Record ───────────────────────────
const createDocumentRecord = async (userId, file, documentType, documentSubtype) => {
  const format = getFormatFromMime(file.mimetype);

  const document = await Document.create({
    userId,
    originalName:       file.originalname,
    storedName:         file.filename,
    filePath:           file.path,
    fileSize:           file.size,
    mimeType:           file.mimetype,
    fileFormat:         format,
    documentType:       documentType || 'other',
    documentSubtype:    documentSubtype || null,
    processingStatus:   'pending',
    processingStage:    'queued',
    processingProgress: 10,
  });

  return document;
};

const processingClaim = {
  processingStatus: 'processing',
  processingStage: 'text_extraction',
  processingProgress: 10,
  processingError: null,
  embeddingStatus: 'pending',
  indexingStatus: 'pending',
  ragAvailable: false,
  expectedChunkCount: 0,
  indexedChunkCount: 0,
};

const requiredAnalysisStages = [
  'text_extraction', 'language_detection', 'text_chunking', 'named_entity_recognition',
  'clause_extraction', 'risk_analysis', 'summary_generation',
];

const toProcessingFields = (result, indexOnly, previousStages, startTime) => {
  const currentStages = result.stage_statuses || {};
  const stageStatuses = indexOnly ? {
    ...previousStages,
    ...Object.fromEntries(Object.entries(currentStages).filter(([, status]) => !['pending', 'not_applicable'].includes(status))),
  } : currentStages;
  const analysisVerified = indexOnly || requiredAnalysisStages.every(stage => ['completed', 'not_applicable'].includes(currentStages[stage]));
  const indexVerified = currentStages.embedding_generation === 'completed' && currentStages.vector_storage === 'completed'
    && result.embedding_status === 'completed' && result.indexing_status === 'completed'
    && result.rag_available === true && /^[a-f0-9]{64}$/.test(result.vector_index_id || '')
    && Number.isInteger(result.expected_chunk_count) && result.expected_chunk_count > 0
    && result.expected_chunk_count === result.indexed_chunk_count;
  const eligibleIndex = indexVerified && currentStages.text_extraction === 'completed' && currentStages.text_chunking === 'completed';
  const resultsVerified = analysisVerified && eligibleIndex && result.success === true && result.processing_status === 'completed';
  const processingStatus = resultsVerified ? 'completed'
    : (indexOnly || ['completed', 'partially_completed'].includes(currentStages.text_extraction) ? 'partially_processed' : 'failed');
  return {
    processingStatus,
    processingStage: resultsVerified ? 'completed' : (
      result.processing_stage && result.processing_stage !== 'completed' ? result.processing_stage : 'failed'
    ),
    processingProgress: resultsVerified ? 100 : 0,
    processingError: resultsVerified ? null : (result.processing_error || 'Required processing stages or vectors could not be verified.'),
    processingDurationMs: Date.now() - startTime,
    processedAt: new Date(),
    stageStatuses,
    embeddingStatus: result.embedding_status || 'pending',
    indexingStatus: result.indexing_status || 'pending',
    ragAvailable: eligibleIndex,
    expectedChunkCount: result.expected_chunk_count || 0,
    indexedChunkCount: result.indexed_chunk_count || 0,
    vectorIndexId: eligibleIndex ? result.vector_index_id : null,
  };
};

// Fit optional evidence alongside the original under the MongoDB document size limit.
const boundedMetadata = (items, limit) => {
  const retained = [];
  for (const item of Array.isArray(items) ? items : []) {
    limit -= Buffer.byteLength(JSON.stringify(item)) + 64;
    if (limit < 0) break;
    retained.push(item);
  }
  return retained;
};

/** Send the original file to FastAPI and persist independently successful stages. */
const sendToAIService = async (documentId, userId, filePath, documentInfo, options = {}) => {
  const startTime = Date.now();
  const { claimed = false, indexOnly = false, previousStages = {} } = options;
  if (!claimed) {
    const claim = await Document.findOneAndUpdate(
      { _id: documentId, userId, processingStatus: 'pending', isDeleted: { $ne: true }, deletionPending: { $ne: true } },
      { $set: processingClaim }
    );
    if (!claim) return;
  }

  let outcome;
  try {
    const attempt = options.processingAttempt || randomUUID();
    await Document.updateOne({ _id: documentId, userId, processingStatus: { $in: ACTIVE_DOC_STATUSES } }, {
      $set: { processingAttempt: attempt, processingSequence: 0, processingStartedAt: new Date(startTime),
        ...(!indexOnly && { processingTimings: {} }), stageStatuses: indexOnly ? previousStages : {} },
    });
    const form = new FormData();
    form.append('file',          fs.createReadStream(filePath));
    form.append('document_id',   documentId);
    form.append('user_id',       userId);
    form.append('document_type', documentInfo.documentType);
    form.append('original_name', documentInfo.originalName);
    form.append('file_format',   documentInfo.fileFormat);
    form.append('processing_attempt', attempt);
    form.append('progress_port', String(config.PORT));
    if (documentInfo.languageOverride) form.append('language_override', documentInfo.languageOverride);

    const endpoint = indexOnly ? '/documents/reindex' : '/documents/process';
    const response = await aiServiceClient.post(endpoint, form, {
      headers: form.getHeaders(),
      timeout: config.AI_PROCESS_TIMEOUT_MS,
    });
    const result = response.data;
    const stages = result.stage_statuses || {};
    outcome = toProcessingFields(result, indexOnly, previousStages, startTime);
    outcome.transientVectorFailure = Boolean(
      !outcome.ragAvailable
      && (stages.embedding_generation === 'failed' || stages.vector_storage === 'failed')
      && ['completed', 'partially_completed'].includes(stages.text_extraction)
    );

    if (options.jobId) {
      const currentOwnerDoc = await Document.findById(documentId)
        .select('activeJobId documentRevision isDeleted deletionPending')
        .lean();
      if (!currentOwnerDoc || currentOwnerDoc.isDeleted || currentOwnerDoc.deletionPending || currentOwnerDoc.activeJobId !== options.jobId) {
        logger.warn(`Discarding stale job result for document ${documentId} (job=${options.jobId})`);
        return { stale: true, processingStatus: currentOwnerDoc?.processingStatus || 'failed' };
      }
    }

    if (indexOnly) {
      await Document.findByIdAndUpdate(documentId, outcome);
      return outcome;
    }

    const sourceRevision = String(Date.now());

    // ── 1. Save DocumentMetadata (Part 06) ─────────────────────────
    if (['completed', 'partially_completed'].includes(stages.text_extraction)) {
      await DocumentMetadata.findOneAndUpdate(
        { documentId },
        {
          documentId,
          userId,
          pageCount:            result.total_pages      || 1,
          estimatedPageCount:   result.estimated_page_count || result.total_pages || 1,
          pageCountIsEstimated: Boolean(result.page_count_is_estimated),
          wordCount:            result.total_words       || 0,
          extractedWordCount: result.extracted_word_count ?? null,
          translatedWordCount: result.translated_word_count ?? null,
          rawWordCount:     result.raw_word_count    || result.total_words || 0,
          characterCount:   result.total_chars       || 0,
          detectedLanguage: result.detected_language || 'en',
          extractionMethod: result.extraction_method || 'unknown',
          languageDetails: result.language_details || {},
          legalNlp: result.legal_nlp || null,
          ocrUsed: /(?:easyocr|tesseract)/.test(result.extraction_method || ''),
          wasTranslated: (result.translation_segments || []).some((segment) => segment.translation_status === 'validated'),
          pageLanguages: result.page_languages || [],
          languageConfidence: result.language_confidence ?? null,
          extractionWarnings: result.extraction_warnings || [],
          translationSegments: boundedMetadata(result.translation_segments, 1_000_000),
          ocrEvidence: boundedMetadata(result.ocr_evidence, 2_000_000),
          extractedAt:      new Date(),
          sourceRevision,
          originalExtraction: Boolean(result.full_text || result.extracted_text),
          extractionComplete: (result.extraction_coverage?.complete ?? result.overall_risk?.extraction_coverage?.complete) === true
            && Buffer.byteLength(result.full_text || result.extracted_text || '') <= 11_000_000,
          extractedText:    (() => {
            const full = result.full_text || result.extracted_text || '';
            // Safe guard against MongoDB 16MB BSON document size limit (truncate at 12MB if necessary)
            if (Buffer.byteLength(full) > 11_000_000) {
              return Buffer.from(full).subarray(0, 11_000_000).toString('utf8').replace(/\uFFFD$/, '');
            }
            return full;
          })(),
          plainSummary:     result.plain_summary || '',
        },
        { upsert: true, new: true }
      );

      logger.info(`DocumentMetadata saved for ${documentId}`);
    }

    // ── 2. Save AnalysisResult & Summary (Parts 08 & 10) ────────────
    let partyObjects = [];
    if (result.structured_parties && result.structured_parties.length > 0) {
      partyObjects = result.structured_parties.map(p => ({
        name:           p.name || '',
        role:           p.role || null,
        page:           p.page || null,
        address:        p.address || null,
        email:          p.email || null,
        signatoryName:  p.signatory_name || null,
        signatoryTitle: p.signatory_title || null,
      }));
    } else {
      partyObjects = (result.parties || []).map(p => ({
        name: typeof p === 'string' ? p : p.name || '',
        role: typeof p === 'object' ? p.role : null,
        page: typeof p === 'object' ? p.page : null,
      }));
    }

    const clausesList = (result.clauses && result.clauses.length > 0)
      ? result.clauses
      : (result.clause_preview || []);

    const clauseObjects = clausesList.map(c => ({
      clauseId:     c.clause_id || c.clauseId || null,
      clauseType:   c.clause_type || c.clauseType || 'other',
      labels:       c.labels || [],
      sourceSpan:   c.source_span || null,
      labelEvidence: c.label_evidence || [],
      inlegalbertCorroboratedLabels: c.inlegalbert_corroborated_labels || [],
      clauseText:   c.text || c.clause_text || c.clauseText || '',
      page:         c.page || c.source_page || null,
      section:      c.section || null,
      originalHeading: c.original_heading || c.section_title || null,
      parentSectionId: c.parent_section_id || null,
      documentFamily:  c.document_family || 'contractual',
      charStart:       Number.isInteger(c.char_start) ? c.char_start : (c.source_span?.char_start ?? null),
      charEnd:         Number.isInteger(c.char_end) ? c.char_end : (c.source_span?.char_end ?? null),
      confidence:      c.confidence ?? null,
      detectionMethod: c.detection_method || null,
      evidenceStatus:  c.evidence_status || 'VERIFIED_EXACT',
      matchedKeywords: c.matched_keywords || [],
      entitiesInClause: c.entities_in_clause || c.related_entities || [],
      relatedDates:    c.related_dates || [],
      relatedAmounts:  c.related_amounts || [],
      relatedObligations: c.related_obligations || [],
      relatedRiskIds:  c.related_risk_ids || [],
      status:       c.classification_status || c.status || null,
      clauseName:   c.clause_name || c.clauseName || null,
      significance: c.legal_significance || c.significance || null,
      sectionType:  c.section_type || c.sectionType || 'SUBSTANTIVE',
      segmentType:  c.segment_type || c.segmentType || 'OPERATIVE_CLAUSE',
    }));

    const obligationTexts = (result.obligations || [])
      .map(o => (typeof o === 'string' ? o : o.text || o.citation || ''))
      .filter(Boolean);

    const dateTexts = (result.important_dates || [])
      .map(d => (typeof d === 'string' ? d : d.date_text || d.citation || ''))
      .filter(Boolean);

    const analysisUpdate = {
      documentId,
      userId,
      classification: result.classification || {},
      category: result.category || {},
      warnings: result.warnings || [],
      analyzedAt: new Date(),
      sourceRevision,
    };
    if (stages.named_entity_recognition === 'completed') {
      const VALID_ENTITY_LABELS = new Set([
        'PARTY', 'DATE', 'AMOUNT', 'OBLIGATION', 'LOCATION', 'DURATION', 'PERCENTAGE', 'OTHER',
      ]);
      const entityObjects = (result.entities || []).slice(0, 150).map(e => ({
        text: String(e.text || '').trim().slice(0, 300),
        label: VALID_ENTITY_LABELS.has(e.label) ? e.label : 'OTHER',
        confidence: typeof e.confidence === 'number' ? e.confidence : null,
        page: Number.isFinite(e.page) ? e.page : null,
        section: e.section ? String(e.section).slice(0, 120) : null,
      })).filter(e => e.text);
      Object.assign(analysisUpdate, {
        entities: entityObjects,
        parties: partyObjects,
        structuredFinances: result.structured_finances || [],
        structuredDates: result.structured_dates || [],
      });
    }
    if (stages.clause_extraction === 'completed') {
      analysisUpdate.clauses = clauseObjects;
      analysisUpdate.missingProvisions = result.missing_provisions || [];
    }
    if (['completed', 'partially_completed'].includes(stages.summary_generation)) {
      analysisUpdate.structuredObligations = result.structured_obligations || [];
      analysisUpdate.summary = {
        fullSummary: result.plain_summary || '',
        keyPoints: result.key_points || [],
        obligations: obligationTexts,
        importantDates: dateTexts,
      };
    }
    if (['completed', 'partially_completed'].includes(stages.risk_analysis)) {
      analysisUpdate.overallRisk = result.overall_risk || {};
      analysisUpdate.overallRiskScore = result.overall_risk_score ?? null;
      analysisUpdate.missingProvisions = result.missing_provisions || [];
    }
    if (['named_entity_recognition', 'clause_extraction', 'summary_generation', 'risk_analysis']
      .some(stage => ['completed', 'partially_completed'].includes(stages[stage]))) {
      await AnalysisResult.findOneAndUpdate(
        { documentId }, { $set: analysisUpdate }, { upsert: true }
      );
    }

    // ── 3. Save Risk Findings (Part 09) ────────────────────────────
    if (stages.risk_analysis === 'completed') {
      const flaggedClauses = (result.risk_findings || []).map(f => ({
        clauseType:         f.clause_type,
        clauseText:         f.clause_text,
        riskLevel:          f.risk_level,
        riskScore:          f.risk_score,
        scoreContribution:  f.score_contribution !== undefined ? f.score_contribution : 0,
        riskTitle:          f.risk_title || null,
        reason:             f.explanation || f.reason || '',
        contractualConcern: f.contractual_concern || null,
        commercialImpact:   f.commercial_impact || null,
        severityRationale:  f.severity_rationale || null,
        suggestion:         f.recommendation || f.suggestion || null,
        originalWording:    f.original_wording || f.clause_text || null,
        identifiedConcern:  f.identified_concern || f.contractual_concern || f.explanation || null,
        potentialImpact:    f.potential_impact || f.commercial_impact || null,
        suggestedImprovement: f.suggested_improvement || f.suggested_revision || f.recommendation || null,
        evidence:           f.evidence || null,
        riskId:             f.risk_id,
        riskType:           f.risk_type,
        riskCategory:       f.risk_category,
        category:           f.category,
        clauseLabels:       f.clause_labels || [],
        sourceEvidence:     f.source_evidence || [],
        affectedParty:      f.affected_party,
        affectedPartyRole:  f.affected_party_role,
        evidenceValidation: f.evidence_validation,
        contradictionStatus: f.contradiction_status,
        scoreReason: f.score_reason,
        confidenceLevel:    f.confidence_level,
        validationStatus:   f.validation_status,
        ruleIds:            f.rule_ids || [],
        ruleVersions:       f.rule_versions,
        conditions:         f.conditions || [],
        exceptions:         f.exceptions || [],
        assumptions:        f.assumptions || [],
        detectionMethods:   f.detection_methods || [],
        severityFactors:    f.severity_factors,
        absenceAssessment:  f.absence_assessment,
        suggestedRevision:  f.suggested_revision,
        clarificationQuestions: f.clarification_questions || [],
        requiresLegalReview: f.requires_legal_review,
        analysisVersion:    f.analysis_version,
        createdAt:          f.created_at,
        statutoryBasis:     f.legal_note || f.statutory_basis || null,
        ruleId:             f.rule_id || null,
        confidence:         f.confidence ?? null,
        partyPerspective:   f.party_perspective || null,
        legalNote:          f.legal_note || f.statutory_basis || null,
        page:               f.page_number || null,
        section:            f.section     || null,
      }));

      const breakdown = result.overall_risk?.severity_counts || result.risk_breakdown || {};

      await RiskFinding.findOneAndUpdate(
        { documentId, userId },
        {
          documentId,
          userId,
          overallRiskScore: result.overall_risk_score ?? null,
          sourceRevision,
          analysisStatus: result.overall_risk?.analysis_status,
          analysisVersion: result.overall_risk?.analysis_version,
          analysisStages: result.overall_risk?.stages || {},
          limitations: result.overall_risk?.limitations || [],
          extractionCoverage: result.overall_risk?.extraction_coverage || {},
          categoryCounts: result.overall_risk?.category_counts || {},
          providerCalls: result.overall_risk?.provider_calls || 0,
          overallRiskLevel: result.overall_risk_level || 'low',
          overallSubScores: result.overall_risk?.sub_scores || {},
          overallPerspective: result.overall_risk?.perspective || null,
          flaggedClauses,
          riskSummary:   result.overall_risk?.summary || null,
          totalFlagged:  flaggedClauses.length,
          criticalCount: breakdown.critical || 0,
          highCount:     breakdown.high     || 0,
          mediumCount:   breakdown.medium   || 0,
          lowCount:      breakdown.low      || 0,
        },
        { upsert: true, new: true }
      );

      logger.info(
        `RiskFindings persisted for ${documentId}: ` +
        `${flaggedClauses.length} clauses | score=${result.overall_risk_score}`
      );
    }

    const updateDocPayload = {
      ...outcome,
      extractionWarnings: result.extraction_warnings || [],
      detectedLanguage: ['en', 'hi', 'gu'].includes(result.detected_language) ? result.detected_language : 'unknown',
    };

    if (result.classification && result.classification.primary_category) {
      updateDocPayload.classification = {
        primaryCategory: result.classification.primary_category,
        detectedPrimaryCategory: result.classification.detected_primary_category || null,
        family: result.classification.document_family || result.classification.profile_analysis?.family,
        contractAnalysis: result.classification.profile_analysis?.contract_analysis,
        categoryId:      result.classification.category_id || result.category?.selected?.category_id || null,
        detectedCategory: result.classification.detected_category || result.category?.detected?.display_name || null,
        subtype:         result.classification.subtype,
        relatedType:     result.classification.related_type,
        confidence:      result.classification.classification_confidence ?? result.classification.confidence,
        method:          result.classification.classification_method || null,
      };
      if (result.classification.subtype) {
        updateDocPayload.documentSubtype = result.classification.subtype;
      }
      const primLower = (result.classification.primary_category || '').toLowerCase();
      if (primLower.includes('business') || primLower.includes('intellectual property')) updateDocPayload.documentType = 'business';
      else if (primLower.includes('employment')) updateDocPayload.documentType = 'employment';
      else if (primLower.includes('property')) updateDocPayload.documentType = 'property';
      else if (primLower.includes('confidentiality') || primLower.includes('non-disclosure') || primLower.includes('nda')) updateDocPayload.documentType = 'confidentiality';
      else if (primLower.includes('financial') || primLower.includes('insurance')) updateDocPayload.documentType = 'financial';
      else if (primLower.includes('legal') || primLower.includes('court') || primLower.includes('legislation') || primLower.includes('litigation')) updateDocPayload.documentType = 'legal';
      else if (primLower.includes('digital')) updateDocPayload.documentType = 'digital';
      else if (primLower.includes('corporate')) updateDocPayload.documentType = 'corporate';
    }

    const updatedDoc = await Document.findByIdAndUpdate(documentId, updateDocPayload, { new: true });

    try {
      const targetDoc = updatedDoc || {
        _id: documentId,
        userId,
        originalName: documentInfo.originalName,
        filePath,
        fileFormat: documentInfo.fileFormat,
        documentType: updateDocPayload.documentType || documentInfo.documentType,
        detectedLanguage: updateDocPayload.detectedLanguage || 'en',
        processingStatus: updateDocPayload.processingStatus,
        documentRevision: computeDocumentRevision({ documentRevision: documentInfo.documentRevision }, { sourceRevision }, { sourceRevision }),
      };
      const [persistedMeta, persistedAnalysis] = await Promise.all([
        DocumentMetadata.findOne({ documentId }).lean(),
        AnalysisResult.findOne({ documentId }).lean(),
      ]);
      if (['completed', 'partially_processed'].includes(updateDocPayload.processingStatus) || (result.structured_obligations && result.structured_obligations.length > 0)) {
        await persistNormalizedObligationsForDocument({
          document: targetDoc,
          analysis: persistedAnalysis || analysisUpdate,
          metadata: persistedMeta,
          structuredObligations: result.structured_obligations || [],
        });
      }
      deleteDocumentThumbnailCache(userId, documentId, { keepRevision: getRevisionKey(targetDoc) });
    } catch (normErr) {
      logger.warn(`Obligation normalization warning for ${documentId}:`, normErr.message);
    }

    logger.info(`Document ${documentId} processing ended with status ${outcome.processingStatus}`);
    return outcome;
  } catch (error) {
    logger.error(`Document processing failed for ${documentId} (${error.code || error.name})`);
    const failed = {
      ...outcome,
      processingStatus: indexOnly || ['completed', 'partially_completed'].includes(outcome?.stageStatuses?.text_extraction) ? 'partially_processed' : 'failed',
      processingStage: 'failed',
      processingProgress: 0,
      processingDurationMs: Date.now() - startTime,
      processingError: outcome
        ? 'Document results could not be saved.'
        : 'The AI service did not finish processing. Check service readiness and retry.',
      ragAvailable: false,
      vectorIndexId: null,
      processedAt: new Date(),
      errorStatus: error?.response?.status || null,
      errorCode: error?.code || error?.name || null,
      rawErrorMessage: error?.message || '',
    };
    if (options.jobId) {
      const currentOwnerDoc = await Document.findById(documentId)
        .select('activeJobId isDeleted deletionPending')
        .lean();
      if (!currentOwnerDoc || currentOwnerDoc.isDeleted || currentOwnerDoc.deletionPending || currentOwnerDoc.activeJobId !== options.jobId) {
        return { stale: true, processingStatus: currentOwnerDoc?.processingStatus || 'failed' };
      }
    }
    await Document.findByIdAndUpdate(documentId, failed);
    return failed;
  }
};

// ── Get User Documents (Paginated) ────────────────────────
const getUserDocuments = async (userId, query = {}) => {
  const {
    page          = 1,
    limit         = 50,
    documentType,
    processingStatus,
    search,
    sortBy        = 'createdAt',
    sortOrder     = 'desc',
  } = query;

  const filter = { userId, isDeleted: { $ne: true } };

  if (documentType)     filter.documentType     = documentType;
  if (processingStatus) filter.processingStatus = processingStatus;
  if (search) {
    filter.$or = [
      { originalName:    { $regex: search, $options: 'i' } },
      { documentSubtype: { $regex: search, $options: 'i' } },
    ];
  }

  const sort  = { [sortBy]: sortOrder === 'asc' ? 1 : -1 };
  const skip  = (parseInt(page) - 1) * parseInt(limit);
  const total = await Document.countDocuments(filter);

  const documents = await Document.find(filter)
    .sort(sort)
    .skip(skip)
    .limit(parseInt(limit))
    .populate('riskFindings')
    .populate('analysis')
    .select('-filePath -storedName');

  return {
    documents,
    pagination: {
      total,
      page:       parseInt(page),
      limit:      parseInt(limit),
      totalPages: Math.ceil(total / parseInt(limit)),
    },
  };
};

// ── Get Single Document (with Ownership Check & Virtuals) ─
const getDocumentById = async (documentId, userId, role) => {
  if (!documentId || !mongoose.Types.ObjectId.isValid(documentId)) {
    return { found: false, error: 'Invalid document ID format.' };
  }

  const document = await Document.findById(documentId)
    .populate('metadata')
    .populate('analysis')
    .populate('riskFindings')
    .select('-filePath -storedName');

  if (!document || document.isDeleted || document.deletionPending) return { found: false };

  if (role !== 'admin' && document.userId.toString() !== userId.toString()) {
    return { found: true, authorized: false };
  }

  const snapshot = document.toJSON();
  if (!matchesSourceRevision(snapshot.metadata, snapshot.analysis)) snapshot.analysis = null;
  snapshot.riskFindings = (snapshot.riskFindings || []).filter((risk) => matchesSourceRevision(snapshot.metadata, risk));
  return { found: true, authorized: true, document: snapshot };
};

// ── Delete Document with Cascading File & Vector Purge ──────
const deleteDocument = async (documentId, userId, role) => {
  if (!documentId || !mongoose.Types.ObjectId.isValid(documentId)) {
    return { found: false, error: 'Invalid document ID format.' };
  }

  const document = await Document.findById(documentId);

  if (!document) return { found: false };

  if (role !== 'admin' && document.userId.toString() !== userId.toString()) {
    return { found: true, authorized: false };
  }

  const deletion = await Document.findOneAndUpdate({
    _id: documentId,
    isDeleted: { $ne: true },
    deletionPending: { $ne: true },
    processingStatus: { $nin: ACTIVE_DOC_STATUSES },
  }, { $set: { deletionPending: true, ragAvailable: false } });
  if (!deletion) {
    return { found: true, authorized: true, error: 'Wait for document processing or deletion to finish.' };
  }

  try {
    await deleteStoredVectors(document);
  } catch (error) {
    await Document.findByIdAndUpdate(documentId, { deletionPending: false });
    throw error;
  }

  // 1. Remove physical document file if present
  if (document.filePath && fs.existsSync(document.filePath)) {
    try {
      const resolvedDocPath = path.resolve(document.filePath);
      if (isPathInsideDirectory(config.STORAGE_DIR, resolvedDocPath)) {
        fs.unlinkSync(resolvedDocPath);
        logger.info(`Unlinked source file: ${resolvedDocPath}`);
      } else {
        logger.warn(`Source file ${resolvedDocPath} outside STORAGE_DIR, skipping unlink.`);
      }
    } catch (e) {
      logger.warn(`Could not unlink source file ${document.filePath}:`, e.message);
    }
  }

  // 3. Clean up associated PDF reports in reports/
  if (fs.existsSync(config.REPORTS_DIR)) {
    try {
      const files = fs.readdirSync(config.REPORTS_DIR);
      files.forEach((file) => {
        if (file.includes(String(documentId))) {
          try {
            fs.unlinkSync(path.join(config.REPORTS_DIR, file));
            logger.info(`Unlinked report artifact: ${file}`);
          } catch {}
        }
      });
    } catch (e) {
      logger.warn(`Could not sweep reports directory:`, e.message);
    }
  }

  // 4. Promote surviving child version if deleting a root document, then soft-delete
  let promotedRootId = null;
  if (!document.parentDocumentId) {
    const survivingChildren = await Document.find({
      parentDocumentId: documentId,
      _id: { $ne: documentId },
      isDeleted: { $ne: true },
    })
      .sort({ version: 1, createdAt: 1 })
      .select('_id version')
      .lean();

    if (Array.isArray(survivingChildren) && survivingChildren.length > 0) {
      const newRoot = survivingChildren[0];
      promotedRootId = String(newRoot._id);
      const remainingChildIds = survivingChildren.slice(1).map((c) => c._id);

      const applyPromotionAndSoftDelete = async (session = null) => {
        const opts = session ? { session } : {};
        await Document.findByIdAndUpdate(
          newRoot._id,
          { $set: { parentDocumentId: null } },
          opts
        );
        if (remainingChildIds.length > 0) {
          await Document.updateMany(
            { _id: { $in: remainingChildIds } },
            { $set: { parentDocumentId: newRoot._id } },
            opts
          );
        }
        await Document.findByIdAndUpdate(
          documentId,
          { isDeleted: true, deletionPending: false, deletedAt: new Date() },
          opts
        );
      };

      let usedTxn = false;
      if (typeof mongoose.startSession === 'function' && mongoose.connection?.readyState === 1) {
        let session = null;
        try {
          session = await mongoose.startSession();
          await session.withTransaction(async () => {
            await applyPromotionAndSoftDelete(session);
          });
          usedTxn = true;
        } catch (txnErr) {
          logger.warn('Version promotion transaction fallback:', txnErr.message);
        } finally {
          if (session) await session.endSession().catch(() => {});
        }
      }
      if (!usedTxn) {
        await applyPromotionAndSoftDelete(null);
      }
    }
  }

  // 5. Cascade delete associated MongoDB records & cached PDF thumbnails
  await Promise.allSettled([
    AnalysisResult.deleteMany({ documentId }),
    RiskFinding.deleteMany({ documentId }),
    ChatHistory.deleteMany({ documentId }),
    ContractReminder.deleteMany({ documentId }),
    Obligation.deleteMany({ documentId }),
    Notification.deleteMany({ documentId }),
    Report.deleteMany({ documentId }),
    DocumentMetadata.deleteMany({ documentId }),
    ProcessingJob.deleteMany({ documentId }),
  ]);
  try {
    deleteDocumentThumbnailCache(document.userId, documentId);
  } catch (cacheErr) {
    logger.warn(`Could not clear PDF thumbnail cache for ${documentId}:`, cacheErr.message);
  }

  // 6. Ensure target Document record is marked soft-deleted if not already updated in promotion branch
  if (!promotedRootId) {
    await Document.findByIdAndUpdate(documentId, {
      isDeleted: true,
      deletionPending: false,
      deletedAt: new Date(),
    });
  }

  // 7. Record audit event
  try {
    const { logAuditEvent } = require('./audit.service');
    await logAuditEvent({
      action: 'DOCUMENT_DELETED',
      actor: { _id: userId, role },
      targetType: 'document',
      targetId: documentId,
      details: {
        documentName: document.originalName,
        fileFormat: document.fileFormat,
        cleanedArtifacts: true,
        promotedRootId,
      },
    });
  } catch {}

  return { found: true, authorized: true, deleted: true, promotedRootId };
};

const deleteStoredVectors = async (document) => {
  try {
    await aiServiceClient.post('/vector/delete', {
      document_id: String(document._id), user_id: String(document.userId),
    });
  } catch (error) {
    logger.error(`Vector deletion failed for document ${document._id} (${error.code || error.name})`);
    throw { status: 503, message: 'Document vectors could not be deleted. Try again when the AI service is ready.' };
  }
};

// ── Complete Cascading User Data Purge ─────────────────────
const purgeUserAllData = async (userId, actorInfo = null) => {
  logger.info(`Beginning cascading data purge for user: ${userId}`);

  // 1. Locate all documents belonging to this user
  const userDocs = await Document.find({ userId });
  const docIds = userDocs.map((d) => d._id);
  let unlinkedFilesCount = 0;
  if (userDocs.some(doc => ACTIVE_DOC_STATUSES.includes(doc.processingStatus) || doc.deletionPending)) {
    throw { status: 409, message: 'Wait for document processing or deletion to finish.' };
  }
  for (const doc of userDocs) {
    await deleteStoredVectors(doc);
  }
  // 2. Unlink individual source files, vector indexes, and reports
  for (const doc of userDocs) {
    if (doc.filePath && fs.existsSync(doc.filePath)) {
      try {
        const resolvedDocPath = path.resolve(doc.filePath);
        if (isPathInsideDirectory(config.STORAGE_DIR, resolvedDocPath)) {
          fs.unlinkSync(resolvedDocPath);
          unlinkedFilesCount++;
        }
      } catch {}
    }

    if (fs.existsSync(config.REPORTS_DIR)) {
      try {
        const files = fs.readdirSync(config.REPORTS_DIR);
        files.forEach((file) => {
          if (file.includes(String(doc._id))) {
            try {
              const reportPath = path.join(config.REPORTS_DIR, file);
              if (isPathInsideDirectory(config.REPORTS_DIR, reportPath)) {
                fs.unlinkSync(reportPath);
                unlinkedFilesCount++;
              }
            } catch {}
          }
        });
      } catch {}
    }


  }

  // 3. Remove user storage directory if present (Phase 1C / NEW-002)
  const safeUserId = String(userId).replace(/[^a-zA-Z0-9_-]/g, '');
  const userStorageDir = path.join(config.STORAGE_DIR, safeUserId);
  if (isPathInsideDirectory(config.STORAGE_DIR, userStorageDir) && fs.existsSync(userStorageDir)) {
    try {
      fs.rmSync(userStorageDir, { recursive: true, force: true });
      logger.info(`Removed user storage directory: ${userStorageDir}`);
    } catch (e) {
      logger.warn(`Could not remove user storage directory: ${e.message}`);
    }
  }

  try {
    deleteUserThumbnailCache(userId);
  } catch {}

  // 4. Cascade delete all child MongoDB collections
  const [
    docsDeleted,
    analysisDeleted,
    risksDeleted,
    chatsDeleted,
    remindersDeleted,
    reportsDeleted,
  ] = await Promise.all([
    Document.deleteMany({ userId }),
    AnalysisResult.deleteMany({ documentId: { $in: docIds } }),
    RiskFinding.deleteMany({ documentId: { $in: docIds } }),
    ChatHistory.deleteMany({ userId }),
    ContractReminder.deleteMany({ userId }),
    Notification.deleteMany({ userId }),
    Bookmark.deleteMany({ userId }),
    Obligation.deleteMany({ ownerId: userId }),
    Report.deleteMany({ userId }),
    DocumentMetadata.deleteMany({ documentId: { $in: docIds } }),
    ProcessingJob.deleteMany({ ownerId: userId }),
  ]);

  // 5. Invalidate tokens and mark user account deleted
  const User = require('../models/User.model');
  const updatedUser = await User.findByIdAndUpdate(
    userId,
    {
      $inc: { tokenVersion: 1 },
      isDeleted: true,
      isActive: false,
      deletedAt: new Date(),
    },
    { new: true }
  );

  // 6. Record security audit log
  try {
    const { logAuditEvent } = require('./audit.service');
    await logAuditEvent({
      action: 'USER_ACCOUNT_DELETED',
      actor: actorInfo || { _id: userId, role: 'normal_user' },
      targetType: 'user',
      targetId: userId,
      details: {
        documentsPurged: userDocs.length,
        filesUnlinked: unlinkedFilesCount,
        recordsDeleted: {
          documents: docsDeleted.deletedCount,
          analyses: analysisDeleted.deletedCount,
          risks: risksDeleted.deletedCount,
          chats: chatsDeleted.deletedCount,
          reminders: remindersDeleted.deletedCount,
          reports: reportsDeleted.deletedCount,
        },
      },
    });
  } catch (e) {
    logger.warn('Audit log write error:', e.message);
  }

  return {
    success: true,
    user: typeof updatedUser?.toPublicJSON === 'function' ? updatedUser.toPublicJSON() : (updatedUser || null),
    purged: {
      documents: userDocs.length,
      filesUnlinked: unlinkedFilesCount,
      databaseRecords: (docsDeleted.deletedCount || 0) + (analysisDeleted.deletedCount || 0) + (risksDeleted.deletedCount || 0),
    },
  };
};

// ── Get Supported Document Types ──────────────────────────
const getDocumentTypes = () => {
  return Object.entries(DOCUMENT_TYPES).map(([key, value]) => ({
    type:     key,
    label:    value.label,
    subtypes: value.subtypes,
  }));
};

// ── Admin: Get All Documents ──────────────────────────────
const getAllDocuments = async (query = {}) => {
  const {
    page             = 1,
    limit            = 20,
    documentType,
    processingStatus,
    userId,
    search,
  } = query;

  const filter = {};
  if (documentType)     filter.documentType     = documentType;
  if (processingStatus) filter.processingStatus = processingStatus;
  if (userId)           filter.userId           = userId;
  if (search) {
    filter.$or = [
      { originalName:    { $regex: search, $options: 'i' } },
      { documentSubtype: { $regex: search, $options: 'i' } },
    ];
  }

  const skip  = (parseInt(page) - 1) * parseInt(limit);
  const total = await Document.countDocuments(filter);

  const documents = await Document.find(filter)
    .populate('userId', 'name email')
    .sort({ createdAt: -1 })
    .skip(skip)
    .limit(parseInt(limit))
    .select('-filePath -storedName');

  return {
    documents,
    pagination: {
      total,
      page:       parseInt(page),
      limit:      parseInt(limit),
      totalPages: Math.ceil(total / parseInt(limit)),
    },
  };
};

/**
 * Handles Q&A chat with a document via Part 12 Agentic RAG Pipeline
 */
const askDocumentQuestion = async (documentId, userId, query, role, options = {}) => {
  const conversationId = options.conversationId ?? DEFAULT_CONVERSATION;
  if (typeof conversationId !== 'string' || !CONVERSATION_ID.test(conversationId)) {
    throw { status: 400, code: 'INVALID_CONVERSATION', message: 'Invalid conversation.' };
  }
  const document = await Document.findById(documentId);
  if (!document) {
    throw { status: 404, code: 'NOT_FOUND', message: 'Document not found.' };
  }

  if (document.isDeleted || document.deletionPending
    || (role !== 'admin' && String(document.userId) !== String(userId))) {
    throw { status: 403, code: 'FORBIDDEN', message: 'You do not own this document.' };
  }
  if (!['completed', 'partially_processed'].includes(document.processingStatus)) {
    throw { status: 409, code: 'DOCUMENT_NOT_READY', message: 'Document processing must finish before analysis can be used in chat.' };
  }
  const mongoScope = { documentId, userId: document.userId };
  const [metadata, analysis, risks, chat] = await Promise.all([
    DocumentMetadata.findOne(mongoScope).select('extractedText plainSummary originalExtraction extractionComplete sourceRevision extractedAt detectedLanguage').lean(),
    AnalysisResult.findOne(mongoScope).select('summary clauses parties structuredDates structuredFinances structuredObligations missingProvisions sourceRevision').lean(),
    RiskFinding.findOne(mongoScope).select('flaggedClauses analysisStatus analysisVersion sourceRevision extractionCoverage').lean(),
    ChatHistory.findOne({ documentId, userId }).lean(),
  ]);
  if (!selectedConversation(chat, conversationId)) {
    throw { status: 404, code: 'CONVERSATION_NOT_FOUND', message: 'Conversation not found.' };
  }
  const scope = {
    documentId: String(document._id), ownerId: String(document.userId), actorId: String(userId),
    revision: revisionFor(document, metadata),
  };
  const indexId = document.ragAvailable && document.expectedChunkCount > 0 ? document.vectorIndexId : null;
  const snapshot = buildAnalysis(document, metadata, analysis, risks, scope);
  const language = ['en', 'hi', 'gu'].includes(options.language) ? options.language : null;
  const party = typeof options.party === 'string' ? options.party.trim().slice(0, 100) : '';
  let aiResponse;
  try {
    aiResponse = await aiServiceClient.post('/query/ask', limitAssistantPayload({
      request_id: randomUUID(),
      document_id: scope.documentId,
      user_id: scope.ownerId,
      actor_id: scope.actorId,
      authorized_document_ids: [scope.documentId],
      document_revision: scope.revision,
      index_id: indexId,
      expected_chunk_count: indexId ? document.expectedChunkCount : 0,
      query,
      conversation: buildMemory(chat, scope, conversationId),
      analysis: snapshot,
      preferred_language: language,
      saved_response_language: ({ english: 'en', hindi: 'hi', gujarati: 'gu' })[options.savedLanguage] || null,
      document_language: metadata?.detectedLanguage || null,
      selected_party_role: party,
    }), { timeout: 115000 });
  } catch {
    throw { status: 503, code: 'AI_UNAVAILABLE', message: 'Document analysis is temporarily unavailable.' };
  }

  const current = await Document.findById(documentId).select('userId version vectorIndexId processingStatus isDeleted deletionPending').lean();
  const latestMetadata = await DocumentMetadata.findOne(mongoScope).select('sourceRevision extractedAt').lean();
  if (!current || current.isDeleted || current.deletionPending || String(current.userId) !== scope.ownerId
    || current.processingStatus !== document.processingStatus || revisionFor(current, latestMetadata) !== scope.revision) {
    throw { status: 409, code: 'DOCUMENT_CHANGED', message: 'The document changed while this question was being checked. Ask again on the current revision.' };
  }
  const ragData = aiResponse.data?.data || {};
  const validatedAnswer = formatDocumentAnswer(ragData, scope.documentId);
  const allowedAgents = ['rag_agent', 'risk_agent', 'summary_agent', 'clause_agent'];
  const agentsUsed = (Array.isArray(ragData.agents_used) ? ragData.agents_used : []).filter((agent) => allowedAgents.includes(agent));
  const limitations = (Array.isArray(ragData.limitations) ? ragData.limitations : [])
    .filter((item) => typeof item === 'string' && item.length <= 300).slice(0, 8);
  const executionStatus = ['completed', 'partial', 'clarification_required', 'unsupported', 'unavailable', 'insufficient_evidence', 'unable_to_verify', 'provider_unavailable']
    .includes(ragData.execution_status) ? ragData.execution_status : 'unavailable';
  const messageScope = { conversationId, documentRevision: scope.revision };
  const append = {
    $push: { messages: { $each: [
      { ...messageScope, role: 'user', content: query, timestamp: new Date() },
      { ...messageScope, role: 'assistant', ...validatedAnswer, queryType: ragData.intent,
        routedPath: ragData.route_taken, agentsUsed, limitations, executionStatus,
        evidenceFound: ragData.evidence_sufficient, timestamp: new Date() },
    ] } },
    $inc: { totalMessages: 2 },
    $set: { lastActivityAt: new Date() },
  };
  try {
    await ChatHistory.updateOne({ documentId, userId }, append, { upsert: conversationId === DEFAULT_CONVERSATION });
  } catch (error) {
    if (error.code !== 11000) throw error;
    await ChatHistory.updateOne({ documentId, userId }, append);
  }

  const validation = ragData.validation || {};
  const count = (value) => Number.isSafeInteger(value) && value >= 0 ? value : 0;
  const responseData = {
    query,
    conversationId,
    agentsUsed,
    dataSources: (Array.isArray(ragData.data_sources) ? ragData.data_sources : [])
      .filter((source) => ['qdrant','stored_risk_analysis','stored_clause_analysis','stored_document_analysis','original_document_evidence'].includes(source)),
    limitations,
    executionStatus,
    regenerationAttempts: count(ragData.regeneration_count),
    targetedRetrievalAttempts: count(ragData.targeted_retrieval_attempts),
    responseLanguage: validatedAnswer.responseLanguage || null,
    queryLanguage: ragData.query_language || null,
    documentLanguage: metadata?.detectedLanguage || null,
    languageValidationStatus: ragData.language_validation_status || null,
    queryType: ragData.intent,
    routedPath: ragData.route_taken,
    answer: validatedAnswer.content,
    evidenceFound: ragData.evidence_sufficient,
    citations: validatedAnswer.citations,
    answerItems: validatedAnswer.answerItems,
    validationStatus: validatedAnswer.validationStatus,
    validation: {
      validation_passed: validatedAnswer.citationValidated,
      validation_status: validatedAnswer.validationStatus,
      total_claims: count(validation.total_claims),
      supported_claims: count(validation.supported_claims),
      contradicted_claims: count(validation.contradicted_claims),
      unsupported_claims: count(validation.unsupported_claims),
      citation_coverage: Number.isFinite(validation.citation_coverage)
        && validation.citation_coverage >= 0 && validation.citation_coverage <= 1
        ? validation.citation_coverage : 0,
    },
    partialNotice: validatedAnswer.partialNotice,
    unresolvedClaimCount: validatedAnswer.unresolvedClaimCount,
    disclaimer: validatedAnswer.disclaimer,
    blockedByGate: validatedAnswer.isSafeResponse,
    grounded: validatedAnswer.citationValidated,
  };

  return {
    found: true,
    authorized: true,
    ready: true,
    result: responseData,
    ...responseData,
  };
};

/**
 * Creates a revision document linked to parentDocumentId
 * Preserves the original file and creates a new immutable document version
 */
const createDocumentVersionRecord = async (parentDocumentId, userId, file, versionComment, documentSubtype) => {
  const parentDoc = await Document.findById(parentDocumentId);
  if (!parentDoc) {
    throw { status: 404, code: 'NOT_FOUND', message: 'Target document not found.' };
  }

  // Determine root document ID in version family
  const rootId = parentDoc.parentDocumentId || parentDoc._id;

  // Find latest version in this family
  const familyDocs = await Document.find({
    $or: [{ _id: rootId }, { parentDocumentId: rootId }],
  }).sort({ version: -1 });

  const latestVersion = familyDocs.length > 0 && familyDocs[0].version ? familyDocs[0].version : 1;
  const nextVersion = latestVersion + 1;
  const format = getFormatFromMime(file.mimetype);

  const newVersionDoc = await Document.create({
    userId,
    parentDocumentId: rootId,
    version: nextVersion,
    versionComment: versionComment && versionComment.trim() ? versionComment.trim() : `Revision ${nextVersion}`,
    originalName: file.originalname,
    storedName: file.filename,
    filePath: file.path,
    fileSize: file.size,
    mimeType: file.mimetype,
    fileFormat: format,
    documentType: parentDoc.documentType,
    documentSubtype:    documentSubtype || parentDoc.documentSubtype,
    processingStatus:   'pending',
    processingStage:    'queued',
    processingProgress: 10,
  });

  return { newVersionDoc, rootDoc: parentDoc };
};

/**
 * Retrieves all versions for a document family
 */
const getDocumentVersions = async (documentId, userId, role) => {
  if (!documentId || !mongoose.Types.ObjectId.isValid(documentId)) {
    return { found: false, error: 'Invalid document ID format.' };
  }
  const targetDoc = await Document.findById(documentId);
  if (!targetDoc) {
    return { found: false };
  }

  if (role !== 'admin' && targetDoc.userId.toString() !== userId.toString()) {
    return { found: true, authorized: false };
  }

  const rootId = targetDoc.parentDocumentId || targetDoc._id;

  const versionDocs = await Document.find({
    $or: [{ _id: rootId }, { parentDocumentId: rootId }],
  })
    .populate('metadata')
    .populate('analysis')
    .populate('riskFindings')
    .sort({ version: 1, createdAt: 1 })
    .select('-filePath -storedName');

  const versions = versionDocs.map((doc) => {
    const riskRecord = Array.isArray(doc.riskFindings) ? doc.riskFindings[0] : doc.riskFindings;
    return {
      _id: doc._id,
      id: doc._id,
      version: doc.version || 1,
      versionComment: doc.versionComment || (doc.version === 1 ? 'Initial Upload' : `Revision ${doc.version}`),
      originalName: doc.originalName,
      fileSize: doc.fileSize,
      fileFormat: doc.fileFormat,
      documentType: doc.documentType,
      documentSubtype: doc.documentSubtype,
      processingStatus: doc.processingStatus,
      createdAt: doc.createdAt,
      isCurrent: doc._id.toString() === documentId.toString(),
      isRoot: !doc.parentDocumentId,
      metadata: {
        pageCount: doc.metadata?.pageCount || 1,
        wordCount: doc.metadata?.wordCount || 0,
        detectedLanguage: doc.metadata?.detectedLanguage || doc.detectedLanguage || 'en',
      },
      analysisSummary: {
        clausesCount: doc.analysis?.clauses?.length || 0,
        partiesCount: doc.analysis?.parties?.length || 0,
        overallRiskScore: riskRecord?.overallRiskScore ?? 0,
        overallRiskLevel: riskRecord?.overallRiskLevel || 'low',
        flaggedCount: riskRecord?.flaggedClauses?.length || 0,
      },
    };
  });

  return {
    found: true,
    authorized: true,
    rootDocumentId: rootId,
    currentDocumentId: documentId,
    versions,
  };
};

/**
 * Authentic comparison of two document versions or documents
 */
const compareDocuments = async (baseId, targetId, userId, role) => {
  if (!baseId || !targetId || !mongoose.Types.ObjectId.isValid(baseId) || !mongoose.Types.ObjectId.isValid(targetId)) {
    return { found: false, error: 'Invalid document ID format.' };
  }
  const [docA, docB] = await Promise.all([
    Document.findById(baseId).populate('metadata').populate('analysis').populate('riskFindings'),
    Document.findById(targetId).populate('metadata').populate('analysis').populate('riskFindings'),
  ]);

  if (!docA || !docB) {
    return { found: false, missingId: !docA ? baseId : targetId };
  }

  // Tenant isolation & access control check
  const isAuthorizedA = role === 'admin' || docA.userId.toString() === userId.toString();
  const isAuthorizedB = role === 'admin' || docB.userId.toString() === userId.toString();

  if (!isAuthorizedA || !isAuthorizedB) {
    return { found: true, authorized: false };
  }

  const clausesA = docA.analysis?.clauses || [];
  const clausesB = docB.analysis?.clauses || [];

  const riskRecordA = Array.isArray(docA.riskFindings) ? docA.riskFindings[0] : docA.riskFindings;
  const riskRecordB = Array.isArray(docB.riskFindings) ? docB.riskFindings[0] : docB.riskFindings;

  const flaggedClausesA = riskRecordA?.flaggedClauses || [];
  const flaggedClausesB = riskRecordB?.flaggedClauses || [];

  // Clause-by-clause comparison with authentic risk analysis correlation
  const clauseComparisons = compareClauses(clausesA, clausesB, flaggedClausesA, flaggedClausesB);

  // Full-text difference (ERR-DATA-001: with fallback resolution)
  const textA = resolveDocFullText(docA);
  const textB = resolveDocFullText(docB);
  const textDiff = computeWordDiff(textA, textB);

  // Aggregated change metrics
  const modifiedCount = clauseComparisons.filter(c => c.status === 'modified').length;
  const addedCount = clauseComparisons.filter(c => c.status === 'added').length;
  const removedCount = clauseComparisons.filter(c => c.status === 'removed').length;
  const unchangedCount = clauseComparisons.filter(c => c.status === 'unchanged').length;

  const scoreA = riskRecordA?.overallRiskScore ?? 0;
  const scoreB = riskRecordB?.overallRiskScore ?? 0;
  const riskScoreDelta = scoreB - scoreA;

  // Filter significant changes (strictly supported by risk model or affirmative clause alterations)
  const significantChanges = clauseComparisons
    .filter(c => c.hasRiskDelta || (c.status !== 'unchanged' && c.significanceExplanation))
    .map(c => ({
      clauseType: c.clauseType,
      status: c.status,
      explanation: c.significanceExplanation,
      hasRiskDelta: c.hasRiskDelta,
      baseRisk: c.baseRisk,
      targetRisk: c.targetRisk,
    }));

  return {
    found: true,
    authorized: true,
    baseDocument: {
      _id: docA._id,
      version: docA.version || 1,
      versionComment: docA.versionComment,
      originalName: docA.originalName,
      createdAt: docA.createdAt,
      overallRiskScore: scoreA,
      overallRiskLevel: riskRecordA?.overallRiskLevel || 'low',
      clausesCount: clausesA.length,
      wordCount: docA.metadata?.wordCount || 0,
    },
    targetDocument: {
      _id: docB._id,
      version: docB.version || 1,
      versionComment: docB.versionComment,
      originalName: docB.originalName,
      createdAt: docB.createdAt,
      overallRiskScore: scoreB,
      overallRiskLevel: riskRecordB?.overallRiskLevel || 'low',
      clausesCount: clausesB.length,
      wordCount: docB.metadata?.wordCount || 0,
    },
    metrics: {
      modifiedClauses: modifiedCount,
      addedClauses: addedCount,
      removedClauses: removedCount,
      unchangedClauses: unchangedCount,
      totalBaseClauses: clausesA.length,
      totalTargetClauses: clausesB.length,
      addedWords: textDiff.addedCount,
      removedWords: textDiff.removedCount,
      riskScoreDelta,
      riskTrajectory: riskScoreDelta < 0 ? 'improved' : riskScoreDelta > 0 ? 'worsened' : 'neutral',
    },
    significantChanges,
    clauseComparisons,
    fullTextDiff: textDiff,
  };
};

// ── Extract Contract Obligations & Timeline (Step 12 / Phase 5 Persisted) ─────
const getDocumentObligations = async (documentId, userId, role) => {
  const document = await Document.findById(documentId);
  if (!document) return { found: false };

  if (role !== 'admin' && document.userId.toString() !== userId.toString()) {
    return { found: true, authorized: false };
  }

  const analysis = await AnalysisResult.findOne({ documentId });
  const metadata = await DocumentMetadata.findOne({ documentId });
  const persisted = await getPersistedDocumentObligations(document, analysis, metadata);

  return {
    found: true,
    authorized: true,
    data: {
      documentId: document._id,
      documentName: document.originalName,
      summary: persisted.summary,
      timeline: persisted.timeline,
      obligations: persisted.obligations,
      reminders: persisted.reminders,
    },
  };
};

// ── Reminders CRUD ──────────────────────────────────────────
const getDocumentReminders = async (documentId, userId, role) => {
  const document = await Document.findById(documentId);
  if (!document) return { found: false };

  if (role !== 'admin' && document.userId.toString() !== userId.toString()) {
    return { found: true, authorized: false };
  }

  const reminders = await ContractReminder.find({ documentId }).sort({ reminderDate: 1 });
  return { found: true, authorized: true, reminders };
};

const createDocumentReminder = async (documentId, userId, tenantId, data) => {
  const document = await Document.findById(documentId);
  if (!document) return { found: false };

  if (!data.obligationId || !data.title || !data.reminderDate) {
    return { found: true, authorized: true, error: 'obligationId, title, and reminderDate are required.' };
  }

  const reminderDateObj = new Date(data.reminderDate);
  if (isNaN(reminderDateObj.getTime())) {
    return { found: true, authorized: true, error: 'Invalid reminderDate provided.' };
  }

  const dueDateObj = data.dueDate ? new Date(data.dueDate) : null;

  const reminder = await ContractReminder.create({
    documentId,
    userId,
    tenantId: tenantId || document.tenantId || null,
    obligationId: data.obligationId,
    title: data.title.trim(),
    category: data.category || 'OTHER',
    dueDate: dueDateObj && !isNaN(dueDateObj.getTime()) ? dueDateObj : null,
    reminderDate: reminderDateObj,
    offsetDays: data.offsetDays !== undefined ? Number(data.offsetDays) : 0,
    notificationChannel: data.notificationChannel || 'in_app',
    status: 'scheduled',
    notes: data.notes ? data.notes.trim() : '',
    timezone: data.timezone || 'UTC',
  });

  return { found: true, authorized: true, reminder };
};

const updateDocumentReminder = async (documentId, reminderId, userId, role, updates) => {
  const reminder = await ContractReminder.findOne({ _id: reminderId, documentId });
  if (!reminder) return { found: false };

  if (role !== 'admin' && reminder.userId.toString() !== userId.toString()) {
    return { found: true, authorized: false };
  }

  const allowedFields = ['status', 'notes', 'reminderDate', 'dueDate', 'notificationChannel', 'offsetDays'];
  for (const field of allowedFields) {
    if (updates[field] !== undefined) {
      if ((field === 'reminderDate' || field === 'dueDate') && updates[field]) {
        reminder[field] = new Date(updates[field]);
      } else {
        reminder[field] = updates[field];
      }
    }
  }

  await reminder.save();
  return { found: true, authorized: true, reminder };
};

const deleteDocumentReminder = async (documentId, reminderId, userId, role) => {
  const reminder = await ContractReminder.findOne({ _id: reminderId, documentId });
  if (!reminder) return { found: false };

  if (role !== 'admin' && reminder.userId.toString() !== userId.toString()) {
    return { found: true, authorized: false };
  }

  await ContractReminder.findByIdAndDelete(reminderId);
  return { found: true, authorized: true, deleted: true };
};

const getReminderCalendarIcs = async (documentId, reminderId, userId, role) => {
  const document = await Document.findById(documentId);
  if (!document) return { found: false };

  if (role !== 'admin' && document.userId.toString() !== userId.toString()) {
    return { found: true, authorized: false };
  }

  const reminder = await ContractReminder.findOne({ _id: reminderId, documentId });
  if (!reminder) return { found: false };

  const ics = generateIcsCalendar(reminder, document);
  return { found: true, authorized: true, ics, filename: `${document.originalName}-reminder.ics` };
};

// ── All User Reminders (Across Documents) ───────────────────
const getAllUserReminders = async (userId) => {
  return ContractReminder.find({ userId, isDeleted: { $ne: true } })
    .sort({ dueDate: 1, reminderDate: 1 })
    .populate('documentId', 'title originalName documentType fileFormat processingStatus');
};

// ── User Activity Feed (Real chronological workspace events) ───
const getUserActivityFeed = async (userId) => {
  const [recentUploads, recentCompleted, recentReminders, recentReports] = await Promise.all([
    Document.find({ userId }).sort({ createdAt: -1 }).limit(8).select('title originalName documentType createdAt'),
    Document.find({ userId, processingStatus: 'completed' }).sort({ updatedAt: -1 }).limit(8).select('title originalName documentType updatedAt'),
    ContractReminder.find({ userId, isDeleted: { $ne: true } }).sort({ createdAt: -1 }).limit(8).populate('documentId', 'title originalName'),
    Report.find({ userId }).sort({ createdAt: -1 }).limit(8).populate('documentId', 'title originalName'),
  ]);

  const events = [];

  for (const doc of recentUploads) {
    events.push({
      id: `upload_${doc._id}`,
      type: 'document_uploaded',
      title: 'Contract Uploaded',
      description: doc.originalName || doc.title,
      timestamp: doc.createdAt,
      documentId: doc._id,
      category: doc.documentType || 'general',
      icon: 'file_up',
    });
  }

  for (const doc of recentCompleted) {
    events.push({
      id: `analysis_${doc._id}`,
      type: 'analysis_completed',
      title: 'Analysis Completed',
      description: `Intelligence extraction & risk scoring finished for ${doc.originalName || doc.title}`,
      timestamp: doc.updatedAt,
      documentId: doc._id,
      category: doc.documentType || 'general',
      icon: 'file_check',
    });
  }

  for (const r of recentReminders) {
    events.push({
      id: `reminder_${r._id}`,
      type: 'reminder_scheduled',
      title: `Reminder Scheduled: ${r.title}`,
      description: `Alert set for ${new Date(r.reminderDate).toLocaleDateString()} (${r.offsetDays} days prior to deadline)`,
      timestamp: r.createdAt,
      documentId: r.documentId?._id || r.documentId,
      documentTitle: r.documentId?.originalName || 'Contract Document',
      category: r.category || 'obligation',
      icon: 'clock',
    });
  }

  for (const rep of recentReports) {
    events.push({
      id: `report_${rep._id}`,
      type: 'report_generated',
      title: 'Audit Report Generated',
      description: `Formal compliance report ready for ${rep.documentId?.originalName || 'Document'}`,
      timestamp: rep.createdAt,
      documentId: rep.documentId?._id || rep.documentId,
      reportId: rep._id,
      icon: 'scroll',
    });
  }

  // Deduplicate by id and sort descending
  events.sort((a, b) => new Date(b.timestamp) - new Date(a.timestamp));
  return events.slice(0, 15);
};

// ── User Upcoming Obligations Across Contracts (Phase 5 MongoDB Paginated) ──────
const getUpcomingUserObligations = async (userId, query = {}) => {
  return queryPaginatedUpcomingObligations(userId, query);
};

/**
 * retryDocumentProcessing
 * Re-triggers ingestion pipeline for a failed or stuck document.
 * Enforces ownership check or admin role.
 */
const retryDocumentProcessing = async (documentId, userId, userRole = 'user', options = {}) => {
  if (!documentId || !mongoose.Types.ObjectId.isValid(documentId)) {
    return { found: false, authorized: false, error: 'Invalid document ID format.' };
  }
  const document = await Document.findOne({
    _id: documentId,
    isDeleted: { $ne: true },
  });

  if (!document) {
    return { found: false, authorized: false, error: 'Document not found.' };
  }

  // Authorization: must be document owner or admin
  const isOwner = document.userId.toString() === userId.toString();
  const isAdmin = userRole === 'admin';

  if (!isOwner && !isAdmin) {
    return { found: true, authorized: false, error: 'Access denied.' };
  }

  // Verify file exists on local storage
  const originalPath = document.filePath && path.resolve(config.PROJECT_ROOT, document.filePath);
  if (!originalPath || !isPathInsideDirectory(config.STORAGE_DIR, originalPath) || !fs.existsSync(originalPath)) {
    return {
      found: true,
      authorized: true,
      error: 'Underlying document file not found on disk. Cannot retry pipeline.',
    };
  }

  const previousStages = document.stageStatuses instanceof Map
    ? Object.fromEntries(document.stageStatuses)
    : (document.stageStatuses && typeof document.stageStatuses === 'object' ? { ...document.stageStatuses } : {});
  const recordedAnalysis = requiredAnalysisStages.every(stage => previousStages[stage] === 'completed');
  const hasNerStage = document.stageStatuses instanceof Map
    ? document.stageStatuses.has('named_entity_recognition')
    : Object.prototype.hasOwnProperty.call(previousStages, 'named_entity_recognition');
  const legacy = !hasNerStage
    && ['completed', 'partially_processed'].includes(document.processingStatus);
  const languageOverride = options.languageOverride === undefined ? document.languageOverride : options.languageOverride;
  const tryIndexOnly = options.languageOverride === undefined && (options.indexOnly === true || legacy
    || (recordedAnalysis && document.processingStatus === 'partially_processed'
      && ['embedding_generation', 'vector_storage'].includes(document.processingStage)));
  let indexOnly = false;
  if (tryIndexOnly) {
    const [analysis, metadata] = await Promise.all([
      AnalysisResult.findOne({ documentId, userId: document.userId }).select('summary.fullSummary overallRisk').lean(),
      DocumentMetadata.exists({ documentId, userId: document.userId, extractedText: { $type: 'string', $ne: '' } }),
    ]);
    indexOnly = Boolean(metadata && analysis?.summary?.fullSummary?.trim() && analysis?.overallRisk?.level
      && (recordedAnalysis || legacy));
    if (indexOnly && legacy) {
      for (const stage of requiredAnalysisStages) previousStages[stage] = 'completed';
    }
    if (!indexOnly && options.indexOnly) {
      return { found: true, authorized: true, error: 'Required existing analysis is incomplete. Run full processing first.' };
    }
  }
  const updatedDoc = await Document.findOneAndUpdate(
    {
      _id: documentId,
      isDeleted: { $ne: true },
      deletionPending: { $ne: true },
      processingStatus: { $nin: ACTIVE_DOC_STATUSES },
    },
    { $set: { ...processingClaim, processingStatus: 'pending', processingStage: 'queued', languageOverride, lastRetriedAt: new Date() }, $inc: { retryCount: 1 } },
    { new: true }
  );

  if (!updatedDoc) {
    return {
      found: true,
      authorized: true,
      error: 'Document pipeline is currently active and processing. Cannot retry concurrently.',
    };
  }

  if (options.wait) {
    const outcome = await sendToAIService(
      String(updatedDoc._id), String(updatedDoc.userId), originalPath,
      { documentType: updatedDoc.documentType, originalName: updatedDoc.originalName, fileFormat: updatedDoc.fileFormat, languageOverride },
      { claimed: true, indexOnly, previousStages }
    );
    return { found: true, authorized: true, document: outcome, error: outcome.processingError };
  }

  const { job } = await enqueueProcessingJob(updatedDoc, { indexOnly, previousStages, languageOverride });

  return {
    found: true,
    authorized: true,
    document: updatedDoc,
    jobId: job.jobId,
  };
};

const renderDocumentPage = async (document, page) => {
  return getOrRenderCachedPageImage(document, page);
};

module.exports = {
  renderDocumentPage,
  DOCUMENT_TYPES,
  validateDocumentType,
  createDocumentRecord,
  sendToAIService,
  toProcessingFields,
  retryDocumentProcessing,
  getUserDocuments,
  getDocumentById,
  deleteDocument,
  getDocumentTypes,
  getAllDocuments,
  askDocumentQuestion,
  createDocumentVersionRecord,
  getDocumentVersions,
  compareDocuments,
  getDocumentObligations,
  getDocumentReminders,
  createDocumentReminder,
  updateDocumentReminder,
  deleteDocumentReminder,
  getReminderCalendarIcs,
  getAllUserReminders,
  getUserActivityFeed,
  getUpcomingUserObligations,
  purgeUserAllData,
  isPathInsideDirectory,
  resolveDocFullText,
};
