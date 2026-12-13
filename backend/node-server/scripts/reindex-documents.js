/** Inventory legacy artifacts or re-index original uploads without rewriting analysis. */
const fs = require('node:fs');
const path = require('node:path');
const mongoose = require('mongoose');
const config = require('../src/config/env');
const Document = require('../src/models/Document.model');
const AnalysisResult = require('../src/models/AnalysisResult.model');
const { aiServiceClient } = require('../src/services/aiService');
const { retryDocumentProcessing } = require('../src/services/document.service');

const args = process.argv.slice(2);
const apply = args.includes('--apply');
const legacyOnly = args.includes('--legacy-only');
const all = args.includes('--all');
const single = args.find(arg => arg.startsWith('--document='))?.split('=')[1];

async function run() {
  if (args.some(arg => !['--apply', '--all', '--legacy-only'].includes(arg) && !arg.startsWith('--document='))
    || (single !== undefined && !mongoose.Types.ObjectId.isValid(single))) {
    throw new Error('Use --apply, --all, --legacy-only, or --document=<MongoDB ObjectId>.');
  }

  const legacyPath = path.resolve(process.env.LEGACY_FAISS_PATH || path.join(config.PROJECT_ROOT, 'faiss_indexes'));
  const artifacts = fs.existsSync(legacyPath) ? fs.readdirSync(legacyPath) : [];
  const legacyIds = new Set(artifacts.filter(name => /^[a-f0-9]{24}\.index$/.test(name)).map(name => name.slice(0, -6)));
  console.log(`Found ${legacyIds.size} legacy index files. Mode: ${apply ? 'apply' : 'inventory only'}.`);
  if (apply) {
    const { data } = await aiServiceClient.get('/health/ready', { timeout: 120000 });
    if (data.success !== true) throw new Error('FastAPI did not confirm readiness.');
    console.log(`Target collection: ${data.vector_collection} (${data.embedding_model}, ${data.embedding_dimension} dimensions).`);
  }

  await mongoose.connect(config.MONGODB_URI, { serverSelectionTimeoutMS: 5000 });
  const filter = { isDeleted: { $ne: true } };
  if (single) filter._id = single;
  const counts = { candidates: 0, indexed: 0, skipped: 0, failed: 0 };
  for await (const doc of Document.find(filter).cursor()) {
    const id = String(doc._id);
    if ((legacyOnly && !legacyIds.has(id)) || (!all && !single && doc.ragAvailable)) continue;
    counts.candidates++;
    const hasAnalysis = await AnalysisResult.exists({ documentId: id, userId: doc.userId });
    if (!hasAnalysis || !doc.filePath || !fs.existsSync(doc.filePath)
      || ['pending', 'processing'].includes(doc.processingStatus) || doc.deletionPending) {
      counts.skipped++;
      console.log(`${id} ${legacyIds.has(id) ? 'legacy-index' : 'no-legacy-index'} skipped (original, analysis or idle status required)`);
      continue;
    }
    if (!apply) {
      console.log(`${id} ${legacyIds.has(id) ? 'legacy-index' : 'no-legacy-index'} ready for re-indexing`);
      continue;
    }
    const result = await retryDocumentProcessing(id, doc.userId, 'normal_user', { indexOnly: true, wait: true });
    if (result.document?.ragAvailable) {
      counts.indexed++;
      console.log(`${id} indexed (${result.document.indexedChunkCount} vectors verified)`);
    } else {
      counts.failed++;
      console.log(`${id} ${result.error || 'indexing could not be verified'}`);
    }
  }
  console.log(counts);
  if (counts.failed || (apply && counts.skipped)) process.exitCode = 1;
}

run().catch(error => {
  console.error(`Re-indexing stopped (${error.code || error.name}). Check MongoDB, FastAPI readiness and command options.`);
  process.exitCode = 1;
}).finally(() => mongoose.disconnect());
