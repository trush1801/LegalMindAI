const { timingSafeEqual } = require('node:crypto');
const Document = require('../models/Document.model');
const ProcessingJob = require('../models/ProcessingJob.model');
const config = require('../config/env');

const stages = new Set([
  'text_extraction', 'multilingual_ocr', 'language_detection', 'text_normalization', 'text_chunking',
  'document_classification', 'inlegalbert_model', 'inlegalbert_analysis', 'inlegalbert_ner', 'inlegalbert_clause_classification', 'named_entity_recognition', 'clause_extraction', 'risk_analysis',
  'summary_generation', 'evidence_validation', 'translation', 'translation_validation', 'embedding_generation', 'vector_storage', 'report_generation',
]);
const statuses = new Set(['pending', 'running', 'completed', 'failed', 'partially_completed', 'not_applicable', 'not_configured', 'retry_wait']);
const active = (s) => ['pending', 'uploaded', 'queued', 'processing', 'retrying'].includes(s);
const JOB_LEASE_MS = Number(process.env.JOB_LEASE_MS) || 120000;

const snapshot = (document, job = null) => ({
  documentId: String(document._id),
  activeJobId: document.activeJobId || job?.jobId || null,
  ...(job ? {
    job: {
      jobId: job.jobId,
      status: job.status,
      currentStage: job.currentStage,
      attemptCount: job.attemptCount,
      maxAttempts: job.maxAttempts,
      retryable: job.retryable,
      errorCode: job.errorCode,
      lastHeartbeatAt: job.lastHeartbeatAt,
    },
  } : {}),
  ...Object.fromEntries([
    'processingStatus', 'processingStage', 'processingProgress', 'processingDurationMs', 'retryCount',
    'lastRetriedAt', 'processingError', 'detectedLanguage', 'embeddingStatus', 'indexingStatus',
    'expectedChunkCount', 'indexedChunkCount', 'ragAvailable', 'processedAt', 'updatedAt',
    'processingStartedAt', 'processingTimings', 'extractionWarnings',
  ].map((key) => [key, document[key]])),
  stageStatuses: document.stageStatuses instanceof Map ? Object.fromEntries(document.stageStatuses) : document.stageStatuses,
});

async function recordProgress(req, res, next) {
  const token = Buffer.from(req.get('X-Internal-API-Key') || '');
  const expected = Buffer.from(config.INTERNAL_API_KEY || '');
  if (!expected.length || token.length !== expected.length || !timingSafeEqual(token, expected)) return res.sendStatus(401);
  const { documentId, attempt, seq, stage, status, durationMs } = req.body || {};
  if (!/^[a-f0-9]{24}$/.test(documentId || '') || !/^[a-f0-9-]{36}$/.test(attempt || '')
    || !Number.isSafeInteger(seq) || seq < 1 || !stages.has(stage) || !statuses.has(status)) return res.sendStatus(400);
  try {
    const fields = { [`stageStatuses.${stage}`]: status, processingSequence: seq };
    if (status === 'running') fields.processingStage = stage;
    if (Number.isSafeInteger(durationMs) && durationMs >= 0) fields[`processingTimings.${stage}`] = durationMs;

    const result = await Document.updateOne(
      { _id: documentId, processingStatus: { $in: ['processing', 'retrying'] }, processingAttempt: attempt, processingSequence: { $lt: seq } },
      { $set: fields }
    );

    // Extend active job heartbeat/lease idempotently whenever telemetry arrives
    const now = new Date();
    const jobFields = {
      lastHeartbeatAt: now,
      leaseExpiresAt: new Date(now.getTime() + JOB_LEASE_MS),
    };
    if (status === 'running') jobFields.currentStage = stage;
    await ProcessingJob.updateOne(
      { documentId, processingAttempt: attempt, status: 'processing' },
      { $set: jobFields }
    ).catch(() => {});

    // Always return 204 for idempotent re-delivered sequence numbers
    if (result?.matchedCount === 0) return res.sendStatus(204);
    return res.sendStatus(204);
  } catch (error) { return next(error); }
}

function streamProgress(req, res) {
  const id = req.document._id;
  const owner = req.document.userId;
  res.set({ 'Content-Type': 'text/event-stream', 'Cache-Control': 'no-cache, no-transform', 'X-Accel-Buffering': 'no' });
  res.flushHeaders();
  let previous = '';
  let timer;
  let closed = false;
  res.on('close', () => { closed = true; clearTimeout(timer); });
  async function send() {
    try {
      const document = await Document.findOne({ _id: id, userId: owner, isDeleted: { $ne: true }, deletionPending: { $ne: true } });
      if (closed) return;
      if (!document) return res.end();
      const job = document.activeJobId
        ? await ProcessingJob.findOne({ jobId: document.activeJobId }).lean().catch(() => null)
        : null;
      const data = JSON.stringify(snapshot(document, job));
      res.write(data === previous ? ': heartbeat\n\n' : `data: ${data}\n\n`);
      previous = data;
      if (!active(document.processingStatus)) return res.end();
      timer = setTimeout(send, 1800);
    } catch { res.end(); }
  }
  void send();
}

module.exports = { snapshot, recordProgress, streamProgress, active };
