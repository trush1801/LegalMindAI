// ============================================================
// Health Check Routes
// ============================================================
const express  = require('express');
const mongoose = require('mongoose');
const os       = require('os');
const fs       = require('fs');
const path     = require('path');
const router   = express.Router();
const { checkAIServiceHealth, chainTest, geminiProbe, nlpModelHealth, qdrantHealth } = require('../services/aiService');
const Document = require('../models/Document.model');
const User     = require('../models/User.model');
const AuditLog = require('../models/AuditLog.model');
const config   = require('../config/env');
const { protect } = require('../middleware/auth.middleware');
const { adminOnly } = require('../middleware/role.middleware');
const { renderPrometheusMetrics } = require('../services/metrics.service');

function mapNlpStatus(rawStatus) {
  if (rawStatus === 'completed' || rawStatus === 'ready') return 'healthy';
  if (rawStatus === 'retry_wait') return 'degraded';
  if (rawStatus === 'disabled') return 'not_applicable';
  if (rawStatus === 'pending' || rawStatus === 'not_initialized' || rawStatus === 'running' || rawStatus === 'initializing') return 'not_configured';
  return 'unavailable';
}

function mapHeadStatus(rawStatus, baseHealthy) {
  if (rawStatus === 'completed') return 'healthy';
  if (rawStatus === 'not_configured') return 'not_configured';
  if (rawStatus === 'failed') return 'unavailable';
  if (!baseHealthy) return 'unavailable';
  return 'not_configured';
}

// ── GET /api/health/live (Liveness probe — zero DB/AI init) ──
router.get('/live', (req, res) => {
  res.status(200).json({
    success: true,
    status: 'alive',
    uptimeSeconds: Math.floor(process.uptime()),
    timestamp: new Date().toISOString(),
  });
});

// ── GET /api/health/ready (Readiness probe) ──────────────────
router.get('/ready', async (req, res) => {
  const dbReady = mongoose.connection.readyState === 1;
  let aiReady = false;
  try {
    const ai = await checkAIServiceHealth();
    aiReady = Boolean(ai?.success || ai?.status === 'operational' || ai?.status === 'healthy');
  } catch {
    aiReady = false;
  }
  const ready = dbReady && aiReady;
  res.status(ready ? 200 : 503).json({
    success: ready,
    status: ready ? 'ready' : 'not_ready',
    dependencies: {
      mongodb: dbReady ? 'connected' : 'disconnected',
      aiService: aiReady ? 'reachable' : 'unavailable',
    },
    timestamp: new Date().toISOString(),
  });
});

// ── GET /api/health/metrics (Prometheus text exposition) ─────
router.get('/metrics', protect, adminOnly, (req, res) => {
  res.setHeader('Content-Type', 'text/plain; version=0.0.4; charset=utf-8');
  res.status(200).send(renderPrometheusMetrics());
});

// ── GET /api/health ─────────────────────────────────────
router.get('/', (req, res) => {
  res.json({
    success:     true,
    service:     'LegalMind AI — Express Backend',
    message:     'Express server is running',
    version:     '0.1.0',
    environment: config.NODE_ENV,
    timestamp:   new Date().toISOString(),
    database: {
      status: mongoose.connection.readyState === 1
        ? 'connected' : 'disconnected',
      name: mongoose.connection.name || 'N/A',
    },
  });
});

// ── GET /api/health/ai-service ───────────────────────────
router.get('/ai-service', async (req, res) => {
  try {
    const [ai, nlp, qdrant, gemini] = await Promise.all([
      checkAIServiceHealth(),
      nlpModelHealth(),
      qdrantHealth(),
      geminiProbe(),
    ]);
    const baseReady = nlp?.lifecycle_state === 'ready' || nlp?.initialization_status === 'completed';
    res.json({
      success:    true,
      message:    'Express is running',
      ai_message: ai.message,
      ai_service: ai,
      subsystems: {
        fastapi: { status: ai?.success ? 'healthy' : 'unavailable' },
        qdrant: { status: qdrant?.success ? 'healthy' : 'unavailable', mode: qdrant?.mode || null, collection: qdrant?.collection || null },
        gemini: { status: gemini?.configured ? 'configured' : 'not_configured', configured: Boolean(gemini?.configured), model: gemini?.model || null },
        inlegalbert: {
          status: nlp?.enabled === false ? 'not_applicable' : mapNlpStatus(nlp?.lifecycle_state || nlp?.initialization_status),
          lifecycleState: nlp?.lifecycle_state || nlp?.initialization_status || 'unavailable',
          device: nlp?.device || null,
          modelId: nlp?.model_id || null,
        },
        nerHead: { status: mapHeadStatus(nlp?.task_heads?.ner, baseReady) },
        clauseHead: { status: mapHeadStatus(nlp?.task_heads?.clauses, baseReady) },
      },
      timestamp:  new Date().toISOString(),
    });
  } catch {
    res.status(503).json({
      success:  false,
      message:  'Express running — cannot reach AI service',
      subsystems: {
        fastapi: { status: 'unavailable' },
        qdrant: { status: 'unavailable' },
        gemini: { status: 'unavailable', configured: false },
        inlegalbert: { status: 'unavailable' },
        nerHead: { status: 'unavailable' },
        clauseHead: { status: 'unavailable' },
      },
      timestamp: new Date().toISOString(),
    });
  }
});

// ── GET /api/health/chain-test ───────────────────────────
router.get('/chain-test', async (req, res) => {
  const steps     = [];
  const startTime = Date.now();

  // Step 1 — Express OK
  steps.push({
    step:      1,
    service:   'Express Backend',
    status:    'ok',
    message:   'Request received by Express',
    timestamp: new Date().toISOString(),
  });

  // Step 2 — FastAPI
  try {
    const ai = await chainTest();
    steps.push({
      step:      2,
      service:   'FastAPI AI Service',
      status:    'ok',
      message:   ai.message,
      timestamp: new Date().toISOString(),
    });
  } catch (error) {
    steps.push({
      step:      2,
      service:   'FastAPI AI Service',
      status:    'error',
      message:   `Cannot reach FastAPI: ${error.message}`,
      timestamp: new Date().toISOString(),
    });
  }

  // Step 3 — MongoDB
  steps.push({
    step:    3,
    service: 'MongoDB',
    status:  mongoose.connection.readyState === 1 ? 'ok' : 'disconnected',
    message: mongoose.connection.readyState === 1
      ? `Connected — database: ${mongoose.connection.name}`
      : 'MongoDB not connected — check Docker',
    timestamp: new Date().toISOString(),
  });

  const allOk = steps.every((s) => s.status === 'ok');

  res.status(allOk ? 200 : 207).json({
    success:       allOk,
    message:       allOk
      ? '✅ Full chain test passed: React → Express → FastAPI → MongoDB'
      : '⚠️  Chain test completed with some issues',
    chain:         'React → Express → FastAPI → MongoDB',
    steps,
    total_time_ms: Date.now() - startTime,
    timestamp:     new Date().toISOString(),
  });
});

// ── GET /api/health/diagnostics (Admin Only) ──────────────
router.get('/diagnostics', protect, adminOnly, async (req, res) => {
  try {
    const startTime = Date.now();

    // 1. Host System Metrics
    const totalMem = os.totalmem();
    const freeMem = os.freemem();
    const memUsage = process.memoryUsage();
    const cpus = os.cpus();
    const loadAvg = os.loadavg();

    // 2. Disk Storage Metrics via native fs.statfsSync
    let diskMetrics = null;
    try {
      const rootDir = path.resolve(__dirname, '../../../../');
      const stat = fs.statfsSync(rootDir);
      const totalBytes = stat.bsize * stat.blocks;
      const freeBytes = stat.bsize * stat.bavail;
      const usedBytes = totalBytes - freeBytes;
      diskMetrics = {
        totalGB: Number((totalBytes / (1024 ** 3)).toFixed(2)),
        freeGB: Number((freeBytes / (1024 ** 3)).toFixed(2)),
        usedGB: Number((usedBytes / (1024 ** 3)).toFixed(2)),
        usedPercent: Number(((usedBytes / totalBytes) * 100).toFixed(1)),
        isHealthy: (freeBytes / totalBytes) > 0.05,
      };
    } catch (e) {
      console.error('Disk statfs error:', e.message);
    }

    // 3. Database Ping & Diagnostics
    let dbPingMs = null;
    let dbStatus = 'disconnected';
    if (mongoose.connection.readyState === 1) {
      try {
        const pingStart = Date.now();
        await mongoose.connection.db.admin().ping();
        dbPingMs = Date.now() - pingStart;
        dbStatus = 'connected';
      } catch {
        dbStatus = 'degraded';
      }
    }

    // 4. Counts from DB
    const [docCount, userCount, auditCount] = await Promise.all([
      Document.countDocuments({ isDeleted: { $ne: true } }).catch(() => 0),
      User.countDocuments({ isDeleted: { $ne: true } }).catch(() => 0),
      AuditLog.countDocuments().catch(() => 0),
    ]);

    // 5. AI Service & Subsystem Readiness (non-initializing, credential-safe)
    const aiStartTime = Date.now();
    let aiProbe = null;
    let geminiInfo = null;
    let nlpInfo = null;
    let qdrantInfo = null;
    let aiPingMs = null;

    try {
      aiProbe = await checkAIServiceHealth();
      aiPingMs = Date.now() - aiStartTime;
      [geminiInfo, nlpInfo, qdrantInfo] = await Promise.all([
        geminiProbe(),
        nlpModelHealth(),
        qdrantHealth(),
      ]);
    } catch {
      aiProbe = { success: false };
    }

    const baseReady = nlpInfo?.lifecycle_state === 'ready' || nlpInfo?.initialization_status === 'completed';
    const subsystems = {
      express: { status: 'healthy' },
      mongodb: { status: dbStatus === 'connected' ? 'healthy' : dbStatus, pingMs: dbPingMs },
      fastapi: { status: aiProbe?.success ? 'healthy' : 'unavailable', pingMs: aiPingMs },
      qdrant: {
        status: aiProbe?.success ? (qdrantInfo?.success ? 'healthy' : 'unavailable') : 'unavailable',
        mode: qdrantInfo?.mode || null,
        collection: qdrantInfo?.collection || null,
      },
      gemini: {
        status: aiProbe?.success ? (geminiInfo?.configured ? 'configured' : 'not_configured') : 'unavailable',
        configured: Boolean(geminiInfo?.configured),
        model: geminiInfo?.model || null,
      },
      inlegalbert: {
        status: !aiProbe?.success
          ? 'unavailable'
          : nlpInfo?.enabled === false
          ? 'not_applicable'
          : mapNlpStatus(nlpInfo?.lifecycle_state || nlpInfo?.initialization_status),
        lifecycleState: nlpInfo?.lifecycle_state || nlpInfo?.initialization_status || 'unavailable',
        device: nlpInfo?.device || null,
        modelId: nlpInfo?.model_id || null,
        baseRevision: nlpInfo?.base_revision || null,
        retryCount: nlpInfo?.retry_count ?? 0,
        failureCategory: nlpInfo?.failure_category || null,
      },
      nerHead: {
        status: aiProbe?.success ? mapHeadStatus(nlpInfo?.task_heads?.ner, true) : 'unavailable',
        rawStatus: nlpInfo?.task_heads?.ner || 'unavailable',
        ready: Boolean(nlpInfo?.task_heads_ready?.ner || baseReady && nlpInfo?.task_heads?.ner === 'completed'),
      },
      clauseHead: {
        status: aiProbe?.success ? mapHeadStatus(nlpInfo?.task_heads?.clauses, true) : 'unavailable',
        rawStatus: nlpInfo?.task_heads?.clauses || 'unavailable',
        ready: Boolean(nlpInfo?.task_heads_ready?.clauses || baseReady && nlpInfo?.task_heads?.clauses === 'completed'),
      },
    };

    res.status(200).json({
      success: true,
      timestamp: new Date().toISOString(),
      latencyMs: Date.now() - startTime,
      host: {
        platform: process.platform,
        architecture: process.arch,
        nodeVersion: process.version,
        processUptimeSec: Math.floor(process.uptime()),
        systemUptimeSec: Math.floor(os.uptime()),
        cpuCores: cpus.length,
        cpuModel: cpus[0]?.model || 'Unknown',
        loadAverage: loadAvg,
        memory: {
          systemTotalMB: Math.round(totalMem / (1024 * 1024)),
          systemFreeMB: Math.round(freeMem / (1024 * 1024)),
          processHeapUsedMB: Math.round(memUsage.heapUsed / (1024 * 1024)),
          processRssMB: Math.round(memUsage.rss / (1024 * 1024)),
        },
      },
      storage: {
        disk: diskMetrics,
        paths: {
          storageDir: config.STORAGE_DIR ? path.basename(config.STORAGE_DIR) : 'storage',
          reportsDir: config.REPORTS_DIR ? path.basename(config.REPORTS_DIR) : 'reports',
        },
        records: {
          activeDocuments: docCount,
          activeUsers: userCount,
          auditEvents: auditCount,
        },
      },
      database: {
        engine: 'MongoDB',
        status: dbStatus,
        databaseName: mongoose.connection.name || 'legalmind',
        pingMs: dbPingMs,
      },
      aiService: {
        configured: Boolean(config.AI_SERVICE_URL),
        status: aiProbe?.success ? 'operational' : 'unreachable',
        pingMs: aiPingMs,
        gemini: geminiInfo
          ? { configured: Boolean(geminiInfo.configured), status: geminiInfo.status, model: geminiInfo.model }
          : { configured: false, status: 'unavailable', model: null },
      },
      subsystems,
    });
  } catch (error) {
    console.error('Diagnostics endpoint error:', error);
    res.status(500).json({
      success: false,
      error: { code: 'DIAGNOSTICS_ERROR', message: 'Failed to run full diagnostics.' },
    });
  }
});

module.exports = router;