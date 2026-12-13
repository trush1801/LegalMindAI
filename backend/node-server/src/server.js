// ============================================================
// Server Entry Point
// ============================================================
const app       = require('./app');
const connectDB = require('./config/database');
const config    = require('./config/env');
const { startWorkerLoop, stopWorkerLoop } = require('./services/processingJob.service');
const { startReminderDispatcher, stopReminderDispatcher } = require('./services/reminderDispatcher.service');

const startServer = async () => {
  await connectDB();
  await startWorkerLoop();
  startReminderDispatcher();

  const server = app.listen(config.PORT, () => {
    console.log('');
    console.log('⚖️  ================================');
    console.log('   LegalMind AI — Express Backend');
    console.log('⚖️  ================================');
    console.log(`🚀 Port      : ${config.PORT}`);
    console.log(`🌍 Env       : ${config.NODE_ENV}`);
    console.log(`📡 API Base  : http://localhost:${config.PORT}/api`);
    console.log(`🤖 AI Service: ${config.AI_SERVICE_URL}`);
    console.log('⚖️  ================================');
    console.log('');
  });

  const shutdown = () => {
    stopWorkerLoop();
    stopReminderDispatcher();
    server.close(() => process.exit(0));
  };
  process.once('SIGTERM', shutdown);
  process.once('SIGINT', shutdown);
};

startServer().catch((err) => {
  console.error('❌ Failed to start server:', err);
  process.exit(1);
});