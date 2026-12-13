// ============================================================
// Cost-Aware API Rate Limiter Middleware (Phase 8 — Security)
// Supports per-IP and per-user limits with Retry-After headers
// ============================================================

function createRateLimiter({
  windowMs = 60_000,
  max = 60,
  keyGenerator = null,
  skip = null,
  message = 'Too many requests. Please try again later.',
} = {}) {
  const buckets = new Map();

  const cleanupInterval = setInterval(() => {
    const now = Date.now();
    for (const [k, entry] of buckets.entries()) {
      if (entry.resetAt <= now) buckets.delete(k);
    }
  }, Math.max(windowMs, 60_000));
  if (typeof cleanupInterval.unref === 'function') cleanupInterval.unref();

  return function rateLimitMiddleware(req, res, next) {
    if (typeof skip === 'function' && skip(req)) {
      return next();
    }

    const now = Date.now();
    const key = typeof keyGenerator === 'function'
      ? keyGenerator(req)
      : `${req.user?._id || req.ip || 'anon'}:${req.baseUrl || ''}`;

    let entry = buckets.get(key);
    if (!entry || entry.resetAt <= now) {
      entry = { count: 0, resetAt: now + windowMs };
      buckets.set(key, entry);
    }

    entry.count += 1;
    const remaining = Math.max(0, max - entry.count);
    const retryAfterSec = Math.max(1, Math.ceil((entry.resetAt - now) / 1000));

    res.setHeader('X-RateLimit-Limit', String(max));
    res.setHeader('X-RateLimit-Remaining', String(remaining));
    res.setHeader('X-RateLimit-Reset', String(Math.ceil(entry.resetAt / 1000)));

    if (entry.count > max) {
      res.setHeader('Retry-After', String(retryAfterSec));
      return res.status(429).json({
        success: false,
        error: {
          code: 'RATE_LIMIT_EXCEEDED',
          message,
          retryAfterSeconds: retryAfterSec,
        },
      });
    }

    return next();
  };
}

const isInternalCallback = (req) =>
  String(req.originalUrl || req.url || '').includes('/internal/processing-progress');

const authLimiter = createRateLimiter({
  windowMs: 15 * 60 * 1000,
  max: 25,
  keyGenerator: (req) => `auth:${req.ip || 'unknown'}`,
  message: 'Too many authentication attempts. Please wait before retrying.',
});

const uploadLimiter = createRateLimiter({
  windowMs: 10 * 60 * 1000,
  max: 30,
  keyGenerator: (req) => `upload:${req.user?._id || req.ip || 'unknown'}`,
  message: 'Upload rate limit exceeded. Please wait before uploading more documents.',
});

const aiQueryLimiter = createRateLimiter({
  windowMs: 60 * 1000,
  max: 30,
  keyGenerator: (req) => `ai:${req.user?._id || req.ip || 'unknown'}`,
  message: 'AI query rate limit exceeded. Please slow down.',
});

const reportLimiter = createRateLimiter({
  windowMs: 10 * 60 * 1000,
  max: 20,
  keyGenerator: (req) => `report:${req.user?._id || req.ip || 'unknown'}`,
  message: 'Report generation rate limit exceeded.',
});

const adminLimiter = createRateLimiter({
  windowMs: 60 * 1000,
  max: 120,
  keyGenerator: (req) => `admin:${req.user?._id || req.ip || 'unknown'}`,
  message: 'Admin API rate limit exceeded.',
});

const generalApiLimiter = createRateLimiter({
  windowMs: 60 * 1000,
  max: 240,
  skip: isInternalCallback,
  keyGenerator: (req) => `api:${req.user?._id || req.ip || 'unknown'}`,
  message: 'API rate limit exceeded.',
});

module.exports = {
  createRateLimiter,
  authLimiter,
  uploadLimiter,
  aiQueryLimiter,
  reportLimiter,
  adminLimiter,
  generalApiLimiter,
};
