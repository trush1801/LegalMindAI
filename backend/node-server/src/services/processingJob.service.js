// ============================================================
// Processing Job Orchestrator
// Persistent MongoDB job ledger with atomic claiming, leases,
// heartbeats, exponential backoff + jitter retries, idempotency,
// revision locking, and startup crash recovery.
// ============================================================
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { randomUUID } = require('node:crypto');

const Document = require('../models/Document.model');
const ProcessingJob = require('../models/ProcessingJob.model');
const AnalysisResult = require('../models/AnalysisResult.model');
const DocumentMetadata = require('../models/DocumentMetadata.model');
const config = require('../config/env');

const WORKER_ID = `${os.hostname()}:${process.pid}:${randomUUID().slice(0, 8)}`;
const DEFAULT_MAX_ATTEMPTS = Number(process.env.JOB_MAX_ATTEMPTS) || 3;
const DEFAULT_LEASE_MS = Number(process.env.JOB_LEASE_MS) || 120_000;
const DEFAULT_HEARTBEAT_INTERVAL_MS = Number(process.env.JOB_HEARTBEAT_MS) || 25_000;
const DEFAULT_HEARTBEAT_STALE_MS = Number(process.env.JOB_HEARTBEAT_STALE_MS) || 90_000;
const DEFAULT_RETRY_BASE_MS = Number(process.env.JOB_RETRY_BASE_MS) || 3_000;
const DEFAULT_RETRY_MAX_MS = Number(process.env.JOB_RETRY_MAX_MS) || 60_000;
const DEFAULT_CONCURRENCY = Math.max(1, Number(process.env.JOB_WORKER_CONCURRENCY) || 2);
const DEFAULT_POLL_INTERVAL_MS = Number(process.env.JOB_POLL_INTERVAL_MS) || 2_500;

const ACTIVE_DOC_STATUSES = ['pending', 'uploaded', 'queued', 'processing', 'retrying'];
const ACTIVE_JOB_STATUSES = ['queued', 'processing', 'retrying'];
const RETRYABLE_HTTP_CODES = new Set([408, 429, 500, 502, 503, 504]);
const RETRYABLE_NET_CODES = new Set([
  'ECONNREFUSED', 'ECONNRESET', 'ETIMEDOUT', 'EHOSTUNREACH',
  'ENETUNREACH', 'ENOTFOUND', 'EAI_AGAIN', 'EPIPE', 'UND_ERR_CONNECT_TIMEOUT',
]);
const NON_RETRYABLE_HTTP_CODES = new Set([400, 401, 403, 404, 413, 415, 422]);

function isPathInsideStorage(targetPath) {
  if (!targetPath) return false;
  const resolvedBase = path.resolve(config.STORAGE_DIR);
  const resolvedTarget = path.resolve(targetPath);
  const rel = path.relative(resolvedBase, resolvedTarget);
  return !rel.startsWith('..') && !path.isAbsolute(rel) && rel.length > 0;
}

function computeDocumentRevision(document) {
  const version = document?.version || 1;
  const size = document?.fileSize || 0;
  const nameKey = document?.storedName || document?._id || 'unknown';
  const ts = document?.lastRetriedAt ? new Date(document.lastRetriedAt).getTime() : 0;
  return `v${version}:${size}:${String(nameKey)}:${ts}`;
}

function sanitizePublicError(code, fallbackMessage) {
  const safeMessages = {
    TRANSIENT_AI_UNAVAILABLE: 'The AI processing service is temporarily unavailable. Retrying automatically.',
    AI_RATE_LIMITED: 'AI capacity limit reached. Retrying automatically.',
    AI_TIMEOUT: 'Processing timed out during analysis. Retrying automatically.',
    QDRANT_UNAVAILABLE: 'Vector storage is temporarily unavailable.',
    SOURCE_FILE_MISSING: 'Source file is unavailable in storage.',
    UNSUPPORTED_DOCUMENT: 'Unsupported or corrupted document content.',
    EXTRACTION_NO_TEXT: 'No readable text could be extracted from the document.',
    LEASE_EXPIRED: 'Processing worker lease expired before completion.',
    MAX_ATTEMPTS_EXCEEDED: 'Document processing exceeded maximum retry attempts.',
    STALE_REVISION: 'Superseded by a newer document revision or retry job.',
  };
  return safeMessages[code] || fallbackMessage || 'Document processing could not be completed.';
}

function classifyProcessingFailure(outcomeOrError = {}) {
  const httpStatus = outcomeOrError.errorStatus || outcomeOrError.response?.status || null;
  const errCode = String(outcomeOrError.errorCode || outcomeOrError.code || '').toUpperCase();
  const rawMsg = String(outcomeOrError.processingError || outcomeOrError.rawErrorMessage || outcomeOrError.message || '');

  if (httpStatus && NON_RETRYABLE_HTTP_CODES.has(httpStatus)) {
    return {
      code: 'UNSUPPORTED_DOCUMENT',
      message: sanitizePublicError('UNSUPPORTED_DOCUMENT'),
      retryable: false,
    };
  }
  if (/no readable|empty document|unsupported file format|cannot be extracted/i.test(rawMsg)) {
    return {
      code: 'EXTRACTION_NO_TEXT',
      message: sanitizePublicError('EXTRACTION_NO_TEXT'),
      retryable: false,
    };
  }
  if (errCode === 'ENOENT' || /file not found/i.test(rawMsg)) {
    return {
      code: 'SOURCE_FILE_MISSING',
      message: sanitizePublicError('SOURCE_FILE_MISSING'),
      retryable: false,
    };
  }
  if (httpStatus === 429 || /rate limit/i.test(rawMsg)) {
    return {
      code: 'AI_RATE_LIMITED',
      message: sanitizePublicError('AI_RATE_LIMITED'),
      retryable: true,
    };
  }
  if (errCode === 'ECONNABORTED' || errCode === 'ETIMEDOUT' || /timeout|timed out/i.test(rawMsg)) {
    return {
      code: 'AI_TIMEOUT',
      message: sanitizePublicError('AI_TIMEOUT'),
      retryable: true,
    };
  }
  if (
    (httpStatus && RETRYABLE_HTTP_CODES.has(httpStatus)) ||
    RETRYABLE_NET_CODES.has(errCode) ||
    /qdrant|vector storage|vector store|embedding|econnrefused|mongo/i.test(rawMsg) ||
    outcomeOrError.transientVectorFailure
  ) {
    return {
      code: /qdrant|vector/i.test(rawMsg) ? 'QDRANT_UNAVAILABLE' : 'TRANSIENT_AI_UNAVAILABLE',
      message: sanitizePublicError(/qdrant|vector/i.test(rawMsg) ? 'QDRANT_UNAVAILABLE' : 'TRANSIENT_AI_UNAVAILABLE'),
      retryable: true,
    };
  }
  return {
    code: 'TRANSIENT_AI_UNAVAILABLE',
    message: sanitizePublicError('TRANSIENT_AI_UNAVAILABLE'),
    retryable: true,
  };
}

function computeRetryDelayMs(attemptCount, { baseMs = DEFAULT_RETRY_BASE_MS, maxMs = DEFAULT_RETRY_MAX_MS, jitterFn = Math.random } = {}) {
  const exp = Math.min(maxMs, baseMs * (2 ** Math.max(0, attemptCount - 1)));
  const jitter = Math.floor(Math.max(0, Math.min(1, jitterFn())) * Math.min(1000, Math.max(100, exp * 0.25)));
  return Math.min(maxMs, exp + jitter);
}

function resolveDocumentPath(doc) {
  if (!doc?.filePath) return null;
  const resolved = path.isAbsolute(doc.filePath)
    ? path.resolve(doc.filePath)
    : path.resolve(config.PROJECT_ROOT, doc.filePath);
  return isPathInsideStorage(resolved) ? resolved : null;
}

/**
 * Create (or deduplicate) a durable MongoDB processing job for a document.
 */
async function enqueueProcessingJob(document, options = {}, deps = {}) {
  const JobModel = deps.ProcessingJob || ProcessingJob;
  const DocModel = deps.Document || Document;
  const kick = deps.kickWorker || scheduleWorkerTick;

  if (!document?._id || !document?.userId) {
    throw new Error('Cannot enqueue processing job without valid documentId and userId.');
  }

  const documentId = document._id;
  const existing = await JobModel.findOne({
    documentId,
    status: { $in: ACTIVE_JOB_STATUSES },
  });
  if (existing) {
    return { job: existing, deduplicated: true };
  }

  const now = new Date();
  const jobId = randomUUID();
  const documentRevision = computeDocumentRevision(document);
  const jobType = options.indexOnly ? 'reindex' : 'process';
  const maxAttempts = Math.max(1, Number(options.maxAttempts) || DEFAULT_MAX_ATTEMPTS);

  let job;
  try {
    job = await JobModel.create({
      jobId,
      documentId,
      ownerId: document.userId,
      documentRevision,
      jobType,
      status: 'queued',
      currentStage: 'queued',
      attemptCount: 0,
      maxAttempts,
      nextRunAt: now,
      lastHeartbeatAt: now,
      retryable: true,
      options: {
        indexOnly: Boolean(options.indexOnly),
        languageOverride: options.languageOverride ?? document.languageOverride ?? null,
        previousStages: options.previousStages || {},
      },
    });
  } catch (err) {
    // Handle concurrent enqueue race via partial unique index
    if (err?.code === 11000) {
      const winner = await JobModel.findOne({ documentId, status: { $in: ACTIVE_JOB_STATUSES } });
      if (winner) return { job: winner, deduplicated: true };
    }
    throw err;
  }

  await DocModel.updateOne(
    { _id: documentId },
    {
      $set: {
        activeJobId: job.jobId,
        documentRevision,
        processingStatus: 'pending',
        processingStage: 'queued',
        processingProgress: 10,
        processingError: null,
      },
    }
  );

  if (!options.deferKick) {
    setImmediate(() => { kick(); });
  }
  return { job, deduplicated: false };
}

/**
 * Atomically claim the next ready job across queued or expired-lease retrying states.
 */
async function claimNextJob(options = {}, deps = {}) {
  const JobModel = deps.ProcessingJob || ProcessingJob;
  const now = options.now ? new Date(options.now) : new Date();
  const leaseMs = options.leaseMs || DEFAULT_LEASE_MS;
  const workerId = options.workerId || WORKER_ID;
  const leaseExpiresAt = new Date(now.getTime() + leaseMs);

  return JobModel.findOneAndUpdate(
    {
      status: { $in: ['queued', 'retrying'] },
      nextRunAt: { $lte: now },
      $or: [{ leaseExpiresAt: null }, { leaseExpiresAt: { $lte: now } }],
    },
    {
      $set: {
        status: 'processing',
        workerId,
        startedAt: now,
        lastHeartbeatAt: now,
        leaseExpiresAt,
      },
      $inc: { attemptCount: 1 },
    },
    { sort: { nextRunAt: 1, createdAt: 1 }, new: true }
  );
}

async function renewJobLease(jobId, attemptCount, options = {}, deps = {}) {
  const JobModel = deps.ProcessingJob || ProcessingJob;
  const now = options.now ? new Date(options.now) : new Date();
  const leaseMs = options.leaseMs || DEFAULT_LEASE_MS;
  return JobModel.updateOne(
    { jobId, attemptCount, status: 'processing' },
    { $set: { lastHeartbeatAt: now, leaseExpiresAt: new Date(now.getTime() + leaseMs) } }
  );
}

/**
 * Execute one claimed job safely with heartbeat renewal, revision guard, and bounded retry.
 */
async function processClaimedJob(job, deps = {}) {
  const DocModel = deps.Document || Document;
  const JobModel = deps.ProcessingJob || ProcessingJob;
  const AnalysisModel = deps.AnalysisResult || AnalysisResult;
  const MetaModel = deps.DocumentMetadata || DocumentMetadata;
  const sendAI = deps.sendToAIService || require('./document.service').sendToAIService;
  const existsSync = deps.existsSync || fs.existsSync;
  const resolvePathFn = deps.resolveDocumentPath || resolveDocumentPath;
  const leaseMs = deps.leaseMs || DEFAULT_LEASE_MS;
  const heartbeatIntervalMs = deps.heartbeatIntervalMs ?? DEFAULT_HEARTBEAT_INTERVAL_MS;

  const doc = await DocModel.findOne({ _id: job.documentId, userId: job.ownerId });
  if (!doc || doc.isDeleted || doc.deletionPending || (doc.activeJobId && doc.activeJobId !== job.jobId)) {
    await JobModel.updateOne(
      { jobId: job.jobId },
      {
        $set: {
          status: 'failed',
          errorCode: 'STALE_REVISION',
          errorMessage: sanitizePublicError('STALE_REVISION'),
          retryable: false,
          completedAt: new Date(),
          leaseExpiresAt: null,
        },
      }
    );
    return { status: 'skipped_stale' };
  }

  const filePath = resolvePathFn(doc);
  if (!filePath || !existsSync(filePath)) {
    const errMsg = sanitizePublicError('SOURCE_FILE_MISSING');
    await Promise.all([
      JobModel.updateOne(
        { jobId: job.jobId },
        {
          $set: {
            status: 'failed',
            currentStage: 'failed',
            errorCode: 'SOURCE_FILE_MISSING',
            errorMessage: errMsg,
            retryable: false,
            completedAt: new Date(),
            leaseExpiresAt: null,
          },
        }
      ),
      DocModel.updateOne(
        { _id: doc._id, activeJobId: job.jobId },
        {
          $set: {
            processingStatus: 'failed',
            processingStage: 'failed',
            processingProgress: 0,
            processingError: errMsg,
            ragAvailable: false,
          },
        }
      ),
    ]);
    return { status: 'failed_missing_file' };
  }

  const processingAttempt = randomUUID();
  const docStageObj = doc.stageStatuses instanceof Map
    ? Object.fromEntries(doc.stageStatuses)
    : (doc.stageStatuses && typeof doc.stageStatuses === 'object' ? doc.stageStatuses : {});
  const prevStages = job.options?.previousStages && Object.keys(job.options.previousStages).length
    ? job.options.previousStages
    : docStageObj;
  let indexOnly = Boolean(job.options?.indexOnly);
  if (!indexOnly && doc.processingStatus === 'partially_processed' && doc.stageStatuses) {
    const reqAnalysis = ['text_extraction', 'language_detection', 'text_chunking', 'named_entity_recognition', 'clause_extraction', 'risk_analysis', 'summary_generation'];
    if (reqAnalysis.every((s) => ['completed', 'not_applicable'].includes(prevStages[s]))) {
      const [hasMeta, analysis] = await Promise.all([
        MetaModel.exists({ documentId: doc._id, userId: doc.userId, extractedText: { $type: 'string', $ne: '' } }),
        AnalysisModel.findOne({ documentId: doc._id, userId: doc.userId }).select('summary.fullSummary').lean(),
      ]);
      if (hasMeta && analysis?.summary?.fullSummary?.trim()) {
        indexOnly = true;
      }
    }
  }

  const now = new Date();
  await Promise.all([
    JobModel.updateOne(
      { jobId: job.jobId },
      { $set: { processingAttempt, jobType: indexOnly ? 'reindex' : 'process', lastHeartbeatAt: now, leaseExpiresAt: new Date(now.getTime() + leaseMs) } }
    ),
    DocModel.updateOne(
      { _id: doc._id, activeJobId: job.jobId },
      {
        $set: {
          processingStatus: 'processing',
          processingStage: indexOnly ? 'embedding_generation' : 'text_extraction',
          processingProgress: Math.max(10, doc.processingProgress || 10),
          processingError: null,
          processingAttempt,
          processingSequence: 0,
          processingStartedAt: now,
        },
      }
    ),
  ]);

  let heartbeatTimer = null;
  if (heartbeatIntervalMs > 0) {
    heartbeatTimer = setInterval(() => {
      void renewJobLease(job.jobId, job.attemptCount, { leaseMs }, { ProcessingJob: JobModel }).catch(() => {});
    }, heartbeatIntervalMs);
    if (typeof heartbeatTimer.unref === 'function') heartbeatTimer.unref();
  }

  let outcome = null;
  let thrownError = null;
  try {
    outcome = await sendAI(
      String(doc._id),
      String(doc.userId),
      filePath,
      {
        documentType: doc.documentType,
        originalName: doc.originalName,
        fileFormat: doc.fileFormat,
        languageOverride: job.options?.languageOverride ?? doc.languageOverride ?? null,
      },
      {
        claimed: true,
        indexOnly,
        previousStages: prevStages,
        jobId: job.jobId,
        documentRevision: job.documentRevision,
        processingAttempt,
      }
    );
  } catch (err) {
    thrownError = err;
  } finally {
    if (heartbeatTimer) clearInterval(heartbeatTimer);
  }

  if (outcome?.stale) {
    await JobModel.updateOne(
      { jobId: job.jobId },
      {
        $set: {
          status: 'failed',
          errorCode: 'STALE_REVISION',
          errorMessage: sanitizePublicError('STALE_REVISION'),
          retryable: false,
          completedAt: new Date(),
          leaseExpiresAt: null,
        },
      }
    );
    return { status: 'stale_discarded' };
  }

  const finishedAt = new Date();
  if (!thrownError && outcome?.processingStatus === 'completed') {
    await JobModel.updateOne(
      { jobId: job.jobId },
      {
        $set: {
          status: 'completed',
          currentStage: 'completed',
          errorCode: null,
          errorMessage: null,
          retryable: false,
          completedAt: finishedAt,
          lastHeartbeatAt: finishedAt,
          leaseExpiresAt: null,
        },
      }
    );
    return { status: 'completed' };
  }

  // Determine whether partial/failed state qualifies for bounded automatic retry
  const classification = classifyProcessingFailure(thrownError || outcome || {});
  const textExtractedOk = ['completed', 'partially_completed'].includes(outcome?.stageStatuses?.text_extraction);
  const canRetry = classification.retryable && job.attemptCount < job.maxAttempts;

  if (canRetry) {
    const delayMs = computeRetryDelayMs(job.attemptCount, deps);
    const nextRunAt = new Date(finishedAt.getTime() + delayMs);
    const shouldReindexNext = Boolean(textExtractedOk && outcome?.processingStatus === 'partially_processed' && !outcome?.ragAvailable);

    await Promise.all([
      JobModel.updateOne(
        { jobId: job.jobId },
        {
          $set: {
            status: 'retrying',
            jobType: shouldReindexNext ? 'reindex' : job.jobType,
            'options.indexOnly': shouldReindexNext || job.options?.indexOnly,
            errorCode: classification.code,
            errorMessage: classification.message,
            retryable: true,
            nextRunAt,
            lastHeartbeatAt: finishedAt,
            leaseExpiresAt: null,
          },
        }
      ),
      DocModel.updateOne(
        { _id: doc._id, activeJobId: job.jobId },
        {
          $set: {
            processingStatus: 'retrying',
            processingError: classification.message,
            ragAvailable: Boolean(outcome?.ragAvailable),
          },
        }
      ),
    ]);
    return { status: 'retrying', nextRunAt, errorCode: classification.code };
  }

  // Final exhausted or permanent failure
  const finalStatus = outcome?.processingStatus === 'partially_processed' ? 'partially_processed' : 'failed';
  const finalErrorCode = (classification.retryable && job.attemptCount >= job.maxAttempts)
    ? 'MAX_ATTEMPTS_EXCEEDED'
    : classification.code;
  const finalErrorMessage = finalStatus === 'partially_processed'
    ? (outcome?.processingError || sanitizePublicError(finalErrorCode))
    : sanitizePublicError(finalErrorCode, outcome?.processingError);

  await Promise.all([
    JobModel.updateOne(
      { jobId: job.jobId },
      {
        $set: {
          status: finalStatus,
          currentStage: finalStatus === 'partially_processed' ? (outcome?.processingStage || 'vector_storage') : 'failed',
          errorCode: finalErrorCode,
          errorMessage: finalErrorMessage,
          retryable: false,
          completedAt: finishedAt,
          lastHeartbeatAt: finishedAt,
          leaseExpiresAt: null,
        },
      }
    ),
    DocModel.updateOne(
      { _id: doc._id, activeJobId: job.jobId },
      {
        $set: {
          processingStatus: finalStatus,
          processingStage: finalStatus === 'partially_processed' ? (outcome?.processingStage || 'vector_storage') : 'failed',
          processingProgress: 0,
          processingError: finalErrorMessage,
          ragAvailable: false,
        },
      }
    ),
  ]);

  return { status: finalStatus, errorCode: finalErrorCode };
}

/**
 * Startup crash & lease recovery:
 * Inspects every 'processing', 'retrying', 'queued' job AND orphan active Documents.
 * Never blindly fails live leases, and safely recovers eligible interrupted jobs.
 */
async function recoverStrandedJobs(options = {}, deps = {}) {
  const JobModel = deps.ProcessingJob || ProcessingJob;
  const DocModel = deps.Document || Document;
  const existsSync = deps.existsSync || fs.existsSync;
  const resolvePathFn = deps.resolveDocumentPath || resolveDocumentPath;

  const now = options.now ? new Date(options.now) : new Date();
  const heartbeatStaleMs = options.heartbeatStaleMs ?? DEFAULT_HEARTBEAT_STALE_MS;
  const maxProcessingAgeMs = options.maxProcessingAgeMs ?? (config.AI_PROCESS_TIMEOUT_MS || 900_000);
  const currentWorkerId = options.currentWorkerId || WORKER_ID;
  const recoverOtherPidOnBoot = options.recoverOtherPidOnBoot !== false;

  const summary = { active: 0, recovered: 0, failed: 0, partialPreserved: 0, missingEnqueued: 0, missingFailed: 0 };

  const activeJobs = await JobModel.find({ status: { $in: ACTIVE_JOB_STATUSES } });
  const coveredDocIds = new Set();

  for (const job of activeJobs) {
    coveredDocIds.add(String(job.documentId));

    if (job.status !== 'processing') {
      summary.active++;
      continue;
    }

    const leaseExpired = !job.leaseExpiresAt || new Date(job.leaseExpiresAt).getTime() <= now.getTime();
    const hbTime = job.lastHeartbeatAt ? new Date(job.lastHeartbeatAt).getTime() : 0;
    const hbStale = (now.getTime() - hbTime) >= heartbeatStaleMs;
    const startTime = job.startedAt ? new Date(job.startedAt).getTime() : new Date(job.createdAt).getTime();
    const exceededTimeout = (now.getTime() - startTime) >= maxProcessingAgeMs;
    const ownedBySameWorker = job.workerId === currentWorkerId;
    const otherPidAssumedDead = recoverOtherPidOnBoot && Boolean(job.workerId) && !ownedBySameWorker;

    // Preserve healthy unexpired leases owned by active live workers unless boot-recovered or expired
    if (!leaseExpired && !hbStale && !exceededTimeout && !otherPidAssumedDead) {
      summary.active++;
      continue;
    }

    const doc = await DocModel.findById(job.documentId);
    const filePath = resolvePathFn(doc);
    const hasFile = Boolean(doc && !doc.isDeleted && !doc.deletionPending && filePath && existsSync(filePath));
    const hasAnalysis = Boolean(
      doc?.stageStatuses && ['completed', 'partially_completed'].includes(
        doc.stageStatuses instanceof Map ? doc.stageStatuses.get('text_extraction') : doc.stageStatuses.text_extraction
      )
    );

    if (hasFile && job.attemptCount < job.maxAttempts && !exceededTimeout) {
      await Promise.all([
        JobModel.updateOne(
          { jobId: job.jobId },
          {
            $set: {
              status: 'retrying',
              workerId: null,
              leaseExpiresAt: null,
              nextRunAt: now,
              errorCode: 'RECOVERED_AFTER_RESTART',
              errorMessage: 'Processing interrupted during server restart; automatically queued for recovery.',
            },
          }
        ),
        DocModel.updateOne(
          { _id: doc._id },
          {
            $set: {
              activeJobId: job.jobId,
              processingStatus: 'retrying',
              processingError: 'Recovering interrupted processing job.',
            },
          }
        ),
      ]);
      summary.recovered++;
    } else if (hasAnalysis && doc) {
      await Promise.all([
        JobModel.updateOne(
          { jobId: job.jobId },
          {
            $set: {
              status: 'partially_processed',
              leaseExpiresAt: null,
              completedAt: now,
              retryable: false,
              errorCode: 'LEASE_EXPIRED',
              errorMessage: sanitizePublicError('LEASE_EXPIRED'),
            },
          }
        ),
        DocModel.updateOne(
          { _id: doc._id },
          {
            $set: {
              processingStatus: 'partially_processed',
              processingStage: 'vector_storage',
              ragAvailable: false,
              processingError: sanitizePublicError('LEASE_EXPIRED'),
            },
          }
        ),
      ]);
      summary.partialPreserved++;
    } else {
      const code = !hasFile ? 'SOURCE_FILE_MISSING' : (job.attemptCount >= job.maxAttempts ? 'MAX_ATTEMPTS_EXCEEDED' : 'LEASE_EXPIRED');
      const msg = sanitizePublicError(code);
      await Promise.all([
        JobModel.updateOne(
          { jobId: job.jobId },
          {
            $set: {
              status: 'failed',
              currentStage: 'failed',
              leaseExpiresAt: null,
              completedAt: now,
              retryable: false,
              errorCode: code,
              errorMessage: msg,
            },
          }
        ),
        doc ? DocModel.updateOne(
          { _id: doc._id },
          {
            $set: {
              processingStatus: 'failed',
              processingStage: 'failed',
              processingProgress: 0,
              ragAvailable: false,
              processingError: msg,
            },
          }
        ) : Promise.resolve(),
      ]);
      summary.failed++;
    }
  }

  // Second pass: find Documents stuck in active states with NO active ProcessingJob
  const orphanDocs = await DocModel.find({
    processingStatus: { $in: ACTIVE_DOC_STATUSES },
    isDeleted: { $ne: true },
    deletionPending: { $ne: true },
  });

  for (const doc of orphanDocs) {
    if (coveredDocIds.has(String(doc._id))) continue;
    const filePath = resolvePathFn(doc);
    if (filePath && existsSync(filePath) && (doc.retryCount || 0) < DEFAULT_MAX_ATTEMPTS) {
      await enqueueProcessingJob(doc, { deferKick: true }, { ProcessingJob: JobModel, Document: DocModel });
      summary.missingEnqueued++;
    } else {
      const msg = sanitizePublicError('SOURCE_FILE_MISSING');
      await DocModel.updateOne(
        { _id: doc._id },
        {
          $set: {
            processingStatus: 'failed',
            processingStage: 'failed',
            processingProgress: 0,
            processingError: msg,
          },
        }
      );
      summary.missingFailed++;
    }
  }

  return summary;
}

// ── Background In-Process Worker Loop ────────────────────────
let workerTimer = null;
let inFlightCount = 0;
let workerRunning = false;
let pumpScheduled = false;

async function drainAvailableJobs(deps = {}) {
  const maxConc = deps.concurrency || DEFAULT_CONCURRENCY;
  while (inFlightCount < maxConc) {
    const claimed = await claimNextJob({}, deps);
    if (!claimed) break;
    inFlightCount++;
    void processClaimedJob(claimed, deps)
      .catch((err) => {
        console.error(`[processingJob] Worker execution error for ${claimed.jobId}:`, err?.message || err);
      })
      .finally(() => {
        inFlightCount = Math.max(0, inFlightCount - 1);
        if (workerRunning) scheduleWorkerTick(deps);
      });
  }
}

function scheduleWorkerTick(deps = {}) {
  if (!workerRunning || pumpScheduled) return;
  pumpScheduled = true;
  setImmediate(() => {
    pumpScheduled = false;
    void drainAvailableJobs(deps).catch((err) => {
      console.error('[processingJob] Drain error:', err?.message || err);
    });
  });
}

async function startWorkerLoop(deps = {}) {
  if (workerRunning) return null;
  workerRunning = true;
  const recovery = await recoverStrandedJobs({}, deps);
  console.log('[processingJob] Startup recovery summary:', recovery);
  scheduleWorkerTick(deps);

  const intervalMs = deps.pollIntervalMs || DEFAULT_POLL_INTERVAL_MS;
  workerTimer = setInterval(() => {
    if (workerRunning) scheduleWorkerTick(deps);
  }, intervalMs);
  if (typeof workerTimer.unref === 'function') workerTimer.unref();
  return recovery;
}

function stopWorkerLoop() {
  workerRunning = false;
  if (workerTimer) {
    clearInterval(workerTimer);
    workerTimer = null;
  }
}

module.exports = {
  WORKER_ID,
  ACTIVE_DOC_STATUSES,
  ACTIVE_JOB_STATUSES,
  computeDocumentRevision,
  classifyProcessingFailure,
  computeRetryDelayMs,
  sanitizePublicError,
  resolveDocumentPath,
  enqueueProcessingJob,
  claimNextJob,
  renewJobLease,
  processClaimedJob,
  recoverStrandedJobs,
  drainAvailableJobs,
  scheduleWorkerTick,
  startWorkerLoop,
  stopWorkerLoop,
};
