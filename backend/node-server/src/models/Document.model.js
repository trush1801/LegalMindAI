// ============================================================
// Document Model
// ============================================================
const mongoose = require('mongoose');

const DocumentSchema = new mongoose.Schema(
  {
    userId: {
      type:     mongoose.Schema.Types.ObjectId,
      ref:      'User',
      required: [true, 'Document must belong to a user'],
      // removed index:true — defined below
    },

    originalName: {
      type:     String,
      required: [true, 'Original filename is required'],
      trim:     true,
    },

    storedName: {
      type:     String,
      required: [true, 'Stored filename is required'],
      trim:     true,
    },

    filePath: {
      type:     String,
      required: [true, 'File path is required'],
    },

    fileSize: {
      type:     Number,
      required: [true, 'File size is required'],
    },

    mimeType: {
      type: String,
      enum: [
        'application/pdf',
        'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
        'text/plain',
      ],
      required: [true, 'MIME type is required'],
    },

    fileFormat: {
      type:     String,
      enum:     ['pdf', 'docx', 'txt'],
      required: [true, 'File format is required'],
    },

    documentType: {
      type: String,
      enum: [
        'employment',
        'property',
        'business',
        'confidentiality',
        'financial',
        'legal',
        'digital',
        'corporate',
        'other',
      ],
      default: 'other',
    },

    documentSubtype: {
      type:    String,
      trim:    true,
      default: null,
    },

    classification: {
      family: { type: String, default: null },
      contractAnalysis: { type: Boolean, default: true },
      primaryCategory: { type: String, default: null },
      detectedPrimaryCategory: { type: String, default: null },
      categoryId:      { type: String, default: null },
      detectedCategory:{ type: String, default: null },
      subtype:         { type: String, default: null },
      relatedType:     { type: String, default: null },
      confidence:      { type: Number, default: null },
      method:          { type: String, default: null },
    },

    languageOverride: { type: String, enum: ["en", "hi", "gu", null], default: null },
    extractionWarnings: [String],
    detectedLanguage: {
      type:    String,
      enum:    ['en', 'hi', 'gu', 'unknown'],
      default: 'unknown',
    },

    processingStatus: {
      type: String,
      enum: [
        'pending',
        'uploaded',
        'queued',
        'processing',
        'retrying',
        'completed',
        'partially_processed',
        'failed',
      ],
      default: 'pending',
    },

    processingStage: {
      type: String,
      enum: [
        'queued',
        'extracting',
        'classifying',
        'analyzing',
        'indexing',
        'text_extraction',
        'language_detection',
        'document_classification',
        'inlegalbert_model',
        'inlegalbert_analysis',
        'inlegalbert_ner',
        'inlegalbert_clause_classification',
        'translation',
        'translation_validation',
        'multilingual_ocr',
        'text_normalization',
        'text_chunking',
        'named_entity_recognition',
        'clause_extraction',
        'risk_analysis',
        'summary_generation',
        'evidence_validation',
        'embedding_generation',
        'vector_storage',
        'report_generation',
        'completed',
        'failed',
      ],
      default: 'queued',
    },

    processingProgress: {
      type:    Number,
      min:     0,
      max:     100,
      default: 0,
    },

    processingDurationMs: {
      type:    Number,
      default: null,
    },

    retryCount: {
      type:    Number,
      min:     0,
      default: 0,
    },

    lastRetriedAt: {
      type:    Date,
      default: null,
    },

    processingError: {
      type:    String,
      default: null,
    },

    processingStartedAt: Date,
    activeJobId: { type: String, default: null },
    documentRevision: { type: String, default: null },
    processingAttempt: { type: String, select: false },
    processingSequence: { type: Number, select: false },
    processingTimings: mongoose.Schema.Types.Mixed,
    stageStatuses: { type: Map, of: String, default: undefined },
    embeddingStatus: { type: String, enum: ['pending', 'completed', 'failed'], default: 'pending' },
    indexingStatus: { type: String, enum: ['pending', 'completed', 'failed'], default: 'pending' },
    ragAvailable: { type: Boolean, default: false },
    expectedChunkCount: { type: Number, default: 0 },
    indexedChunkCount: { type: Number, default: 0 },
    vectorIndexId: { type: String, default: null },
    processedAt: { type: Date, default: null },
    deletionPending: { type: Boolean, default: false },

    parentDocumentId: {
      type:    mongoose.Schema.Types.ObjectId,
      ref:     'Document',
      default: null,
    },

    version: {
      type:    Number,
      default: 1,
      min:     1,
    },

    versionComment: {
      type:    String,
      trim:    true,
      default: null,
    },

    isDeleted: {
      type:    Boolean,
      default: false,
    },

    deletedAt: {
      type:    Date,
      default: null,
    },
  },
  {
    timestamps: true,
    toJSON:     { virtuals: true },
    toObject:   { virtuals: true },
  }
);

// ── Indexes ───────────────────────────────────────────────
DocumentSchema.index({ userId: 1, createdAt: -1 });
DocumentSchema.index({ userId: 1, processingStatus: 1 });
DocumentSchema.index({ userId: 1, isDeleted: 1 });
DocumentSchema.index({ documentType: 1 });
DocumentSchema.index({ processingStatus: 1, processingStage: 1 });
DocumentSchema.index({ parentDocumentId: 1, version: 1 });

// ── Virtuals ─────────────────────────────────────────────
DocumentSchema.virtual('metadata', {
  ref:        'DocumentMetadata',
  localField:   '_id',
  foreignField: 'documentId',
  justOne:      true,
});

DocumentSchema.virtual('analysis', {
  ref:          'AnalysisResult',
  localField:   '_id',
  foreignField: 'documentId',
  justOne:      true,
});

DocumentSchema.virtual('riskFindings', {
  ref:          'RiskFinding',
  localField:   '_id',
  foreignField: 'documentId',
});

DocumentSchema.virtual('chatHistory', {
  ref:          'ChatHistory',
  localField:   '_id',
  foreignField: 'documentId',
});

DocumentSchema.virtual('reports', {
  ref:          'Report',
  localField:   '_id',
  foreignField: 'documentId',
});

DocumentSchema.virtual('versions', {
  ref:          'Document',
  localField:   '_id',
  foreignField: 'parentDocumentId',
});

// ── Query helper: exclude deleted ────────────────────────
DocumentSchema.pre(/^find/, function (next) {
  if (this._conditions && this._conditions.isDeleted === undefined) {
    this.where({ isDeleted: { $ne: true } });
  }
  next();
});

module.exports = mongoose.model('Document', DocumentSchema);
