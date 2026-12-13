// ============================================================
// Normalized Obligation Model (Phase 5 — Issue E)
// Persisted once per document revision for indexed querying & pagination
// ============================================================
const mongoose = require('mongoose');

const ObligationSchema = new mongoose.Schema(
  {
    obligationId: {
      type:     String,
      required: true,
      trim:     true,
    },

    documentId: {
      type:     mongoose.Schema.Types.ObjectId,
      ref:      'Document',
      required: true,
    },

    documentRevision: {
      type:     String,
      required: true,
      default:  'rev-1',
    },

    ownerId: {
      type:     mongoose.Schema.Types.ObjectId,
      ref:      'User',
      required: true,
    },

    obligationType: {
      type:    String,
      default: 'AFFIRMATIVE_OBLIGATION',
    },

    category: {
      type:    String,
      default: 'AFFIRMATIVE_OBLIGATION',
    },

    title: {
      type:     String,
      required: true,
      trim:     true,
    },

    description: {
      type:    String,
      default: '',
    },

    responsibleParty: {
      type:    String,
      default: 'unknown',
    },

    beneficiaryParty: {
      type:    String,
      default: null,
    },

    dueDate: {
      type:    Date,
      default: null,
    },

    originalDateText: {
      type:    String,
      default: 'Not Specified',
    },

    dateType: {
      type:    String,
      enum:    ['absolute', 'relative', 'conditional', 'recurring', 'undetermined'],
      default: 'undetermined',
    },

    certainty: {
      type:    String,
      enum:    ['EXPLICIT', 'INFERRED', 'CONDITIONAL', 'UNCERTAIN'],
      default: 'UNCERTAIN',
    },

    condition: {
      type:    String,
      default: null,
    },

    recurrence: {
      type:    String,
      default: null,
    },

    status: {
      type:    String,
      enum:    ['active', 'upcoming', 'due_soon', 'overdue', 'conditional', 'recurring', 'undetermined', 'completed', 'dismissed'],
      default: 'active',
    },

    priority: {
      type:    String,
      enum:    ['critical', 'high', 'medium', 'low'],
      default: 'medium',
    },

    sourceText: {
      type:    String,
      default: '',
    },

    sourcePage: {
      type:    Number,
      default: 1,
    },

    sourceSection: {
      type:    String,
      default: 'General Terms',
    },

    sourcePassageId: {
      type:    String,
      default: null,
    },

    sourceCharStart: {
      type:    Number,
      default: null,
    },

    sourceCharEnd: {
      type:    Number,
      default: null,
    },

    extractionConfidence: {
      type:    Number,
      default: 0.75,
    },

    validationStatus: {
      type:    String,
      default: 'SUPPORTED',
    },

    detectedLanguage: {
      type:    String,
      default: 'en',
    },

    documentName: {
      type:    String,
      default: '',
    },

    documentStatus: {
      type:    String,
      default: 'completed',
    },

    reminderApplicable: {
      type:    Boolean,
      default: false,
    },

    extractedAt: {
      type:    Date,
      default: Date.now,
    },
  },
  {
    timestamps: true,
  }
);

ObligationSchema.index({ ownerId: 1, dueDate: 1 });
ObligationSchema.index({ ownerId: 1, status: 1, dueDate: 1 });
ObligationSchema.index({ ownerId: 1, category: 1, dueDate: 1 });
ObligationSchema.index({ ownerId: 1, priority: 1, dueDate: 1 });
ObligationSchema.index({ ownerId: 1, documentId: 1, documentRevision: 1 });
ObligationSchema.index({ documentId: 1, documentRevision: 1, obligationId: 1 }, { unique: true });

module.exports = mongoose.model('Obligation', ObligationSchema);
