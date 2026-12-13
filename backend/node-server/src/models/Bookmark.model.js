// ============================================================
// Server-Side Bookmark Model (Phase 6 — Issue L)
// Persists pinned risk findings & clauses per user across devices
// ============================================================
const mongoose = require('mongoose');

const BookmarkSchema = new mongoose.Schema(
  {
    userId: {
      type:     mongoose.Schema.Types.ObjectId,
      ref:      'User',
      required: [true, 'Bookmark must belong to a user'],
    },

    documentId: {
      type:     mongoose.Schema.Types.ObjectId,
      ref:      'Document',
      required: [true, 'Bookmark must reference a document'],
    },

    documentRevision: {
      type:    String,
      default: 'rev-1',
      trim:    true,
    },

    riskId: {
      type:    String,
      default: null,
      trim:    true,
    },

    clauseId: {
      type:    String,
      default: null,
      trim:    true,
    },

    bookmarkType: {
      type:    String,
      enum:    ['risk_finding', 'clause'],
      default: 'risk_finding',
    },

    title: {
      type:     String,
      required: [true, 'Bookmark title is required'],
      trim:     true,
    },

    description: {
      type:    String,
      default: '',
    },

    explanation: {
      type:    String,
      default: '',
    },

    recommendation: {
      type:    String,
      default: '',
    },

    severity: {
      type:    String,
      enum:    ['critical', 'high', 'medium', 'low', 'informational', 'unknown'],
      default: 'medium',
    },

    clauseType: {
      type:    String,
      default: 'other',
      trim:    true,
    },

    documentTitle: {
      type:    String,
      default: '',
      trim:    true,
    },

    sourceText: {
      type:    String,
      default: '',
    },

    sourcePage: {
      type:    Number,
      default: null,
    },

    sourceSection: {
      type:    String,
      default: null,
      trim:    true,
    },

    sourceReference: {
      type:    mongoose.Schema.Types.Mixed,
      default: null,
    },
  },
  {
    timestamps: true,
  }
);

BookmarkSchema.index({ userId: 1, createdAt: -1 });
BookmarkSchema.index({ userId: 1, documentId: 1 });
BookmarkSchema.index(
  { userId: 1, documentId: 1, riskId: 1 },
  { unique: true, partialFilterExpression: { riskId: { $type: 'string' } } }
);
BookmarkSchema.index(
  { userId: 1, documentId: 1, clauseId: 1 },
  { unique: true, partialFilterExpression: { clauseId: { $type: 'string' } } }
);

module.exports = mongoose.model('Bookmark', BookmarkSchema);
