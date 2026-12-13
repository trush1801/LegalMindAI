// ============================================================
// Prometheus-Compatible In-Process Metrics Registry (Phase 8)
// Low-cardinality counters & latency summaries
// ============================================================

const state = {
  requestsTotal: 0,
  rateLimited429Total: 0,
  serverErrors5xxTotal: 0,
  durationMsSum: 0,
  durationCount: 0,
};

function metricsMiddleware(req, res, next) {
  const start = Date.now();
  res.on('finish', () => {
    state.requestsTotal += 1;
    if (res.statusCode === 429) state.rateLimited429Total += 1;
    if (res.statusCode >= 500) state.serverErrors5xxTotal += 1;
    state.durationMsSum += Math.max(0, Date.now() - start);
    state.durationCount += 1;
  });
  next();
}

function renderPrometheusMetrics() {
  const avgMs = state.durationCount > 0
    ? (state.durationMsSum / state.durationCount).toFixed(2)
    : '0.00';

  return [
    '# HELP legalmind_http_requests_total Total HTTP requests handled by Express',
    '# TYPE legalmind_http_requests_total counter',
    `legalmind_http_requests_total ${state.requestsTotal}`,
    '# HELP legalmind_http_429_total Total HTTP 429 rate-limited responses',
    '# TYPE legalmind_http_429_total counter',
    `legalmind_http_429_total ${state.rateLimited429Total}`,
    '# HELP legalmind_http_5xx_total Total HTTP 5xx server error responses',
    '# TYPE legalmind_http_5xx_total counter',
    `legalmind_http_5xx_total ${state.serverErrors5xxTotal}`,
    '# HELP legalmind_http_request_duration_ms_avg Average HTTP request latency in milliseconds',
    '# TYPE legalmind_http_request_duration_ms_avg gauge',
    `legalmind_http_request_duration_ms_avg ${avgMs}`,
    '',
  ].join('\n');
}

module.exports = {
  metricsMiddleware,
  renderPrometheusMetrics,
};
