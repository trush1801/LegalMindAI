import { useEffect, useState } from 'react';
import { AlertCircle, CheckCircle2, ChevronDown, Circle, FileText, LoaderCircle, MinusCircle, RotateCcw } from 'lucide-react';
import './ProcessingTracker.css';

const pipeline = [
  ['text_extraction', 'Text extraction', 'Read the original document.'],
  ['multilingual_ocr', 'Multilingual OCR', 'Recognize text on scanned PDF pages.'],
  ['language_detection', 'Language detection', 'Identify the document languages.'],
  ['text_normalization', 'Text normalization', 'Clean text while retaining original evidence.'],
  ['text_chunking', 'Text chunking', 'Group passages for analysis.'],
  ['document_classification', 'Document classification', 'Identify the agreement category.'],
  ['inlegalbert_model', 'Initialize Indian legal model', 'Load the optional English legal encoder.'],
  ['inlegalbert_analysis', 'Indian legal NLP analysis', 'Analyze original English passages and preserve source offsets.'],
  ['indic_nlp', 'Hindi / Gujarati NLP', 'Analyze Indic legal passages while preserving source text.'],
  ['inlegalbert_ner', 'Indian legal NER', 'Run the optional trained token classifier.'],
  ['inlegalbert_clause_classification', 'Indian legal clause classification', 'Run the optional trained multilabel classifier.'],
  ['named_entity_recognition', 'Legal entities', 'Identify parties, dates and amounts.'],
  ['clause_extraction', 'Clause analysis', 'Identify and classify contractual clauses.'],
  ['risk_analysis', 'Risk analysis', 'Review potential risks against original evidence.'],
  ['obligation_extraction', 'Obligation extraction', 'Extract payment, notice, renewal and compliance deadlines.'],
  ['summary_generation', 'Document summary', 'Summarize the agreement and its obligations.'],
  ['translation', 'Translation', 'Translate eligible text where enabled.'],
  ['translation_validation', 'Translation validation', 'Verify translated text against the original.'],
  ['embedding_generation', 'Embeddings', 'Generate vectors for document search.'],
  ['vector_storage', 'Qdrant indexing', 'Store and verify searchable passages.'],
  ['evidence_validation', 'Evidence validation', 'Verify extracted claims, obligations and citations against originals.'],
  ['report_generation', 'Report generation', 'Compile PDF legal analysis report on demand.'],
];
const statuses = {
  pending: ['Pending', Circle], running: ['Processing', LoaderCircle], completed: ['Completed', CheckCircle2],
  not_configured: ['Skipped (head not configured)', MinusCircle], not_applicable: ['Skipped', MinusCircle], failed: ['Failed', AlertCircle],
  partially_completed: ['Partial', AlertCircle], blocked: ['Blocked', MinusCircle], retry_wait: ['Waiting to retry', RotateCcw],
};
const skipReasons = {
  multilingual_ocr: 'Skipped (digital text layer available)',
  translation: 'Skipped (translation not required or disabled)',
  translation_validation: 'Skipped (no translated segments)',
  inlegalbert_model: 'Skipped (model disabled or non-English)',
  indic_nlp: 'Skipped (document is English-only)',
  obligation_extraction: 'Skipped (non-contractual document profile)',
  inlegalbert_ner: 'Skipped (trained NER checkpoint not configured)',
  inlegalbert_clause_classification: 'Skipped (trained clause checkpoint not configured)',
  named_entity_recognition: 'Skipped (non-contractual document profile)',
  clause_extraction: 'Skipped (non-contractual document profile)',
  risk_analysis: 'Skipped (non-contractual document profile)',
  evidence_validation: 'Skipped (no contract analysis claims to validate)',
  report_generation: 'Skipped (available on demand in Reports)',
};
const labels = {
  pending: 'Queued', uploaded: 'Queued', queued: 'Queued', processing: 'Processing document',
  retrying: 'Retrying processing', failed: 'Document processing failed',
  partially_processed: 'Document partially processed', completed: 'Document analysis completed',
};
const languages = { en: 'English', hi: 'हिन्दी', gu: 'ગુજરાતી' };
const duration = (ms) => ms >= 60000 ? `${Math.floor(ms / 60000)}m ${Math.floor(ms / 1000) % 60}s` : `${(ms / 1000).toFixed(1)}s`;

function ElapsedTime({ startedAt }) {
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, []);
  const start = Date.parse(startedAt);
  return Number.isFinite(start) ? <span>Elapsed {duration(Math.max(0, now - start))}</span> : null;
}

export default function ProcessingTracker({ document, metadata, risk, analysis, retrying, onRetry, compact = false, connection }) {
  const [expanded, setExpanded] = useState(null);
  const state = document.processingStatus || document.status || 'pending';
  const active = ['pending', 'uploaded', 'queued', 'processing', 'retrying'].includes(state);
  const nlpAttention = ['failed', 'partially_completed'].includes(document.stageStatuses?.inlegalbert_analysis);
  const attention = ['failed', 'partially_processed'].includes(state) || (state === 'completed' && document.ragAvailable === false);
  const open = expanded ?? (!compact && (active || attention || nlpAttention));
  const rawStages = document.stageStatuses || {};
  const actual = {
    ...rawStages,
    evidence_validation: rawStages.evidence_validation || (
      rawStages.risk_analysis === 'completed' && rawStages.summary_generation === 'completed'
        ? 'completed'
        : ['failed', 'partially_completed'].includes(rawStages.risk_analysis) || ['failed', 'partially_completed'].includes(rawStages.summary_generation)
          ? 'partially_completed'
          : rawStages.risk_analysis === 'not_applicable'
            ? 'not_applicable'
            : active ? 'pending' : undefined
    ),
    report_generation: rawStages.report_generation || (
      state === 'completed' || state === 'partially_processed' ? 'not_applicable' : undefined
    ),
  };
  const entries = pipeline.filter(([id]) => actual[id] || (id === 'vector_storage' && actual.embedding_generation === 'failed'));
  const done = entries.filter(([id]) => actual[id] === 'completed').length;
  const required = entries.filter(([id]) => !['not_applicable', 'not_configured'].includes(actual[id])).length;
  const current = pipeline.find(([id]) => id === document.processingStage && actual[id] === 'running');
  const percent = state === 'completed' && !attention ? 100 : attention && required ? Math.min(99, Math.round(done * 100 / required)) : undefined;
  const available = [
    ['Source text', Boolean(metadata?.extractedText)],
    ['Summary', Boolean(analysis?.summary?.fullSummary || metadata?.plainSummary)],
    ['Clause analysis', Boolean(analysis?.clauses?.length)],
    ['Risk analysis', Boolean(risk)],
    ['Semantic chat', document.ragAvailable === true],
  ];
  const detected = metadata?.languageDetails?.detected_languages || [document.detectedLanguage];
  const readable = detected.filter((code) => code && code !== 'unknown').map((code) => languages[code] || code).join(', ');
  return (
    <section className={`processing-card card ${compact ? 'processing-compact' : 'mb-4'}`} aria-label="Document processing">
      <header className="processing-header">
        <div className="processing-heading">
          {state === 'completed' ? <CheckCircle2 className="processing-success" size={22} aria-hidden="true" /> : <FileText size={22} aria-hidden="true" />}
          <div><h3 aria-live="polite">{retrying ? 'Retrying document processing' : attention && state === 'completed' ? 'Search index requires attention' : labels[state] || 'Document processing'}</h3>
            <p className="muted">{document.originalName}</p></div>
        </div>
        <button className="btn btn-secondary btn-sm" type="button" aria-expanded={open} onClick={(event) => { event.preventDefault(); event.stopPropagation(); setExpanded(!open); }}>
          {open ? 'Hide processing details' : 'View processing details'} <ChevronDown size={15} aria-hidden="true" />
        </button>
      </header>
      <progress className="processing-meter" max={100} value={percent} aria-label={active ? 'Processing progress' : 'Stage completion'} />
      <div className="processing-meta">
        {current && <span aria-live="polite">{current[1]}</span>}
        {!!required && <span>{done} of {required} {active ? 'reported ' : ''}stages completed</span>}
        {active && document.processingStartedAt && <ElapsedTime startedAt={document.processingStartedAt} />}
        {Number.isFinite(document.processingDurationMs) && !active && <span>Duration {duration(document.processingDurationMs)}</span>}
        {document.updatedAt && <span>Updated {new Date(document.updatedAt).toLocaleTimeString()}</span>}
        {active && connection === 'offline' && <span role="status">Connection interrupted. Reconnecting…</span>}
        {readable && <span>{readable}</span>}
      </div>
      {attention && <div className="processing-notice" role="status">
        <p>{document.processingError || 'Some processing stages did not finish.'}</p>
        {onRetry && <button type="button" className="btn btn-secondary btn-sm" disabled={retrying} onClick={onRetry}>
          <RotateCcw size={14} aria-hidden="true" /> {retrying ? 'Retrying…' : 'Retry processing'}
        </button>}
      </div>}
      {open && <>
        {entries.length > 0 && <ol className="processing-timeline">
          {entries.map(([id, title, description]) => {
            const stageStatus = !active && ['pending', 'running', undefined].includes(actual[id]) ? 'blocked' : actual[id];
            const [defaultLabel, Icon] = statuses[stageStatus] || statuses.pending;
            let label = defaultLabel;
            if (id === 'inlegalbert_model' && stageStatus === 'running') {
              label = 'Initializing model';
            } else if (id === 'inlegalbert_analysis' && stageStatus === 'not_applicable') {
              label = metadata?.legalNlp?.reason === 'disabled'
                ? 'Skipped (InLegalBERT disabled)'
                : metadata?.legalNlp?.reason === 'no_eligible_english_text'
                  ? 'Skipped (non-English / no eligible English text)'
                  : 'Skipped (no eligible English text)';
            } else if (stageStatus === 'not_applicable' && skipReasons[id]) {
              label = skipReasons[id];
            } else if (stageStatus === 'not_configured' && skipReasons[id]) {
              label = skipReasons[id];
            } else if (stageStatus === 'failed' && id === 'inlegalbert_model') {
              label = 'Failed (local checkpoint unavailable)';
            } else if (stageStatus === 'failed' && (id === 'inlegalbert_ner' || id === 'inlegalbert_clause_classification')) {
              label = 'Failed (task head error; rule fallback active)';
            }
            const time = document.processingTimings?.[id];
            return <li key={id} data-state={stageStatus}>
              <Icon className={stageStatus === 'running' ? 'processing-stage-active' : ''} aria-hidden="true" size={18} />
              <div><strong>{title}</strong><p className="muted">{description}</p></div>
              <span>{label}{Number.isFinite(time) && ` · ${duration(time)}`}</span>
            </li>;
          })}
        </ol>}
        {document.extractionWarnings?.length > 0 && <ul className="processing-warnings">
          {document.extractionWarnings.map((warning) => <li key={warning}>{warning}</li>)}
        </ul>}
        {!active && <div className="processing-meta" aria-label="Analysis counts">
          {Number.isFinite(metadata?.pageCount) && <span>{metadata.pageCount} {metadata.pageCountIsEstimated ? 'estimated pages' : 'pages'}</span>}
          {Number.isFinite(analysis?.clauses?.length) && <span>{analysis.clauses.length} clauses</span>}
          {Number.isFinite(risk?.flaggedClauses?.length) && <span>{risk.flaggedClauses.length} potential risks</span>}
          {Number.isFinite(document.indexedChunkCount) && <span>{document.indexedChunkCount} verified vectors</span>}
        </div>}
        <ul className="processing-features" aria-label="Feature availability">
          {available.map(([label, ready]) => <li key={label}>{label} <span>{ready ? 'Available' : active ? 'Processing' : 'Unavailable'}</span></li>)}
        </ul>
      </>}
    </section>
  );
}
