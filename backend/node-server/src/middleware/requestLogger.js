// ============================================================
// Structured Request Logger & Correlation ID (Phase 8)
// ============================================================
const { randomUUID } = require('node:crypto');
const config = require('../config/env');

function sanitizeUrlForLog(rawUrl) {
  return String(rawUrl || '')
    .replace(/([?&](?:token|key|password|secret|api_key)=)[^&]*/gi, '$1[REDACTED]');
}

const requestLogger = (req, res, next) => {
  const incomingId = req.headers['x-request-id'];
  const requestId = typeof incomingId === 'string' && /^[a-zA-Z0-9._-]{8,64}$/.test(incomingId)
    ? incomingId
    : randomUUID();

  req.requestId = requestId;
  res.setHeader('X-Request-Id', requestId);

  const startedAt = Date.now();
  res.on('finish', () => {
    const durationMs = Date.now() - startedAt;
    const entry = {
      timestamp: new Date().toISOString(),
      service: 'legalmind-express',
      env: config.NODE_ENV,
      level: res.statusCode >= 500 ? 'error' : res.statusCode >= 400 ? 'warn' : 'info',
      requestId,
      method: req.method,
      path: sanitizeUrlForLog(req.originalUrl || req.url),
      statusCode: res.statusCode,
      durationMs,
    };
    if (config.NODE_ENV !== 'test') {
      console.log(JSON.stringify(entry));
    }
  });

  next();
};

module.exports = requestLogger;
