// ============================================================
// AI Service Communication Layer
// Node.js/Express → FastAPI
// React NEVER calls FastAPI directly
// ============================================================
const axios  = require('axios');
const config = require('../config/env');

const aiServiceClient = axios.create({
  baseURL: config.AI_SERVICE_URL,
  timeout: 30000,
  headers: {
    'Content-Type':      'application/json',
    'X-Internal-API-Key': config.INTERNAL_API_KEY,
  },
});

const checkAIServiceHealth = async () => {
  const res = await aiServiceClient.get('/health');
  return res.data;
};

const chainTest = async () => {
  const res = await aiServiceClient.get('/health/chain-test');
  return res.data;
};

const geminiProbe = async () => {
  try {
    const res = await aiServiceClient.get('/health/gemini-probe', { timeout: 5000 });
    return res.data;
  } catch (err) {
    return {
      success: false,
      configured: false,
      status: 'unavailable',
      error: err.message,
    };
  }
};

const nlpModelHealth = async () => {
  try {
    const res = await aiServiceClient.get('/health/nlp-model', { timeout: 5000 });
    return res.data;
  } catch {
    return {
      enabled: false,
      initialization_status: 'unavailable',
      lifecycle_state: 'unavailable',
      task_heads: { ner: 'unavailable', clauses: 'unavailable' },
    };
  }
};

const qdrantHealth = async () => {
  try {
    const res = await aiServiceClient.get('/health/qdrant', { timeout: 5000 });
    return res.data;
  } catch (err) {
    return {
      success: false,
      status: 'unavailable',
      mode: err.response?.data?.mode || null,
      collection: err.response?.data?.collection || null,
    };
  }
};

module.exports = {
  checkAIServiceHealth,
  chainTest,
  geminiProbe,
  nlpModelHealth,
  qdrantHealth,
  aiServiceClient,
  post: (url, data, conf) => aiServiceClient.post(url, data, conf),
  get: (url, conf) => aiServiceClient.get(url, conf),
};