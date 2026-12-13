// ============================================================
// ProcessingJob Model
// Durable MongoDB-backed job ledger with leases, heartbeats,
// retries, idempotency keys, and startup crash recovery.
// ============================================================
const mongoose = require('mongoose');

const ProcessingJobSchema = new mongoose.Schema(
  {
    jobId: {
      type: String,
      required: true,
      unique: true,
    },

    documentId: {
      type: mongoose.Schema.Types.ObjectId,
      ref: 'Document',
      required: true,
      index: true,
    },

    ownerId: {
      type: mongoose.Schema.Types.ObjectId,
      ref: 'User',
      required: true,
      index: true,
    },

    documentRevision: {
      type: String,
      required: true,
    },

    jobType: {
      type: String,
      enum: ['process', 'reindex'],
      default: 'process',
    },

    status: {
      type: String,
      enum: ['queued', 'processing', 'retrying', 'completed', 'partially_processed', 'failed'],
      default: 'queued',
      index: true,
    },

    currentStage: {
      type: String,
      default: 'queued',
    },

    attemptCount: {
      type: Number,
      default: 0,
      min: 0,
    },

    maxAttempts: {
      type: Number,
      default: 3,
      min: 1,
    },

    processingAttempt: {
      type: String,
      default: null,
    },

    workerId: {
      type: String,
      default: null,
    },

    leaseExpiresAt: {
      type: Date,
      default: null,
      index: true,
    },

    lastHeartbeatAt: {
      type: Date,
      default: null,
    },

    nextRunAt: {
      type: Date,
      default: Date.now,
      index: true,
    },

    startedAt: {
      type: Date,
      default: null,
    },

    completedAt: {
      type: Date,
      default: null,
    },

    errorCode: {
      type: String,
      default: null,
    },

    errorMessage: {
      type: String,
      default: null,
    },

    retryable: {
      type: Boolean,
      default: true,
    },

    options: {
      type: mongoose.Schema.Types.Mixed,
      default: {},
    },
  },
  {
    timestamps: true,
  }
);

// Atomic worker polling index
ProcessingJobSchema.index({ status: 1, nextRunAt: 1, leaseExpiresAt: 1 });
ProcessingJobSchema.index({ documentId: 1, createdAt: -1 });
// Enforce at most one active job per document across concurrent workers/requests
ProcessingJobSchema.index(
  { documentId: 1 },
  {
    unique: true,
    partialFilterExpression: { status: { $in: ['queued', 'processing', 'retrying'] } },
    name: 'unique_active_job_per_document',
  }
);

module.exports = mongoose.model('ProcessingJob', ProcessingJobSchema);
