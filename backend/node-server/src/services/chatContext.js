// Build a bounded service-to-service context from records already scoped to a document.
const { createHash, randomUUID } = require('node:crypto');
const { visibleChatMessages } = require('./chatValidation');

const DEFAULT_CONVERSATION = 'default';
const CONVERSATION_ID = /^(?:default|[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12})$/;

const clipped = (value, max) => typeof value === 'string' ? value.trim().slice(0, max) : '';
const tag = (value) => (clipped(value, 80).toLowerCase().replace(/[^a-z0-9_-]+/g, '_').replace(/^_+|_+$/g, ''));
const positive = (value) => Number.isSafeInteger(value) && value > 0 ? value : null;

const revisionFor = (document, metadata) => [
  document.version || 1, document.vectorIndexId || 'unindexed',
  metadata?.sourceRevision || (metadata?.extractedAt ? new Date(metadata.extractedAt).getTime() : 'legacy'),
].join(':');

const matchesSourceRevision = (metadata, record) =>
  (metadata?.sourceRevision ?? null) === (record?.sourceRevision ?? null);

const messagesForConversation = (messages, conversationId = DEFAULT_CONVERSATION) =>
  (messages || []).filter((message) => (message.conversationId || DEFAULT_CONVERSATION) === conversationId);

const selectedConversation = (chat, conversationId) =>
  conversationId === DEFAULT_CONVERSATION
  || (chat?.conversations || []).some((item) => item.id === conversationId);

const listConversations = (chat) => [
  { id: DEFAULT_CONVERSATION, title: 'Main conversation' },
  ...(chat?.conversations || []).map(({ id, title }) => ({ id, title })),
];

const newConversation = (title) => ({ id: randomUUID(), title: clipped(title, 70) || 'New conversation' });

function buildMemory(chat, scope, conversationId) {
  const messages = messagesForConversation(chat?.messages, conversationId).slice(-200);
  const rawById = new Map(messages.map((item) => [String(item._id), item]));
  const visible = visibleChatMessages(messages, scope.documentId);
  const claimMemory = (message) => message.answerItems.slice(0, 12).map((claim) => ({
    text: clipped(claim.text, 1200),
    source_ids: [...new Set(message.citations
      .filter((ref) => ref.claim_id === claim.claim_id)
      .map((ref) => ref.chunk_id))].slice(0, 8),
  }));
  const isCurrentAnswer = (message) => message.citationValidated
    && rawById.get(String(message._id))?.documentRevision === scope.revision;
  const recent = visible.slice(-24).flatMap((message) => {
    if (message.role === 'user' && message.content && rawById.get(String(message._id))?.documentRevision === scope.revision) return [{ role: 'user', content: clipped(message.content, 4000) }];
    if (!isCurrentAnswer(message)) return [];
    return [{
      role: 'assistant',
      claims: claimMemory(message),
      agents: (rawById.get(String(message._id)).agentsUsed || [])
        .filter((agent) => ['risk_agent', 'summary_agent', 'rag_agent', 'clause_agent'].includes(agent)),
    }];
  });
  const older = visible.slice(0, -24);
  const earlierTopics = [...new Set(older.filter((item) => item.role === 'user' && rawById.get(String(item._id))?.documentRevision === scope.revision)
    .map((item) => clipped(item.content, 150)))].slice(-12);
  const earlierClaims = older.filter(isCurrentAnswer).slice(-4).flatMap(claimMemory).slice(-12);
  return {
    conversation_id: conversationId, actor_id: scope.actorId, document_id: scope.documentId,
    revision: scope.revision, recent, earlier_topics: earlierTopics, earlier_claims: earlierClaims,
  };
}

function sourceSpans(text) {
  // Preserve original code points and avoid splitting an abbreviation or decimal.
  const boundary = /\n\s*\n|[.!?।](?=\s|$)/gu;
  let start = 0;
  const spans = [];
  for (const match of text.matchAll(boundary)) {
    const end = match.index + match[0].length;
    const excerpt = text.slice(start, end).trim();
    if (/\b(?:mr|mrs|ms|dr|no|rs|pvt|ltd|co|sec|art|inc)\.$/i.test(excerpt) && end !== text.length) continue;
    if (excerpt) spans.push(excerpt);
    start = end;
  }
  if (text.slice(start).trim()) spans.push(text.slice(start).trim());
  return spans.flatMap((span) => {
    if (span.length <= 2500) return [span];
    return span.match(/[\s\S]{1,2400}(?:\s|$)|[\s\S]{1,2500}/gu) || [];
  }).filter((span) => span.trim());
}

function buildAnalysis(document, metadata, analysis, risks, scope) {
  const raw = typeof metadata?.extractedText === 'string' && metadata.extractedText !== metadata.plainSummary
    && metadata.originalExtraction !== false ? metadata.extractedText : '';
  const truncated = raw.endsWith('[Truncated at 12MB]');
  const sources = new Map();
  let budget = 155000;
  let omitted = false;
  // Python evidence offsets count Unicode code points. JavaScript slices use UTF-16 units.
  const supplementary = [];
  for (const match of raw.matchAll(/[\u{10000}-\u{10FFFF}]/gu)) {
    supplementary.push(match.index - supplementary.length);
  }
  const utf16Index = (offset) => {
    let lower = 0;
    let upper = supplementary.length;
    while (lower < upper) {
      const middle = Math.floor((lower + upper) / 2);
      if (supplementary[middle] < offset) lower = middle + 1;
      else upper = middle;
    }
    return offset + lower;
  };
  const exactSource = (value, description = {}) => {
    const excerpt = typeof value === 'string' ? value.trim() : '';
    if (!excerpt || excerpt.length > 2600) return null;
    const { char_start: offset, char_end: endOffset } = description;
    const located = offset != null;
    if (located && (!Number.isSafeInteger(offset) || offset < 0)) return null;
    const start = located ? utf16Index(offset) : raw.indexOf(excerpt);
    if (start < 0 || !raw.startsWith(excerpt, start)) return null;
    if (endOffset != null && (!Number.isSafeInteger(endOffset) || !located
      || utf16Index(endOffset) !== start + excerpt.length)) return null;
    const key = start + ':' + excerpt;
    const existing = sources.get(key);
    if (existing) return existing.chunk_id;
    const excerptBytes = Buffer.byteLength(excerpt);
    if (sources.size >= 112 || budget < excerptBytes + 300) {
      omitted = true;
      return null;
    }
    budget -= excerptBytes + 300;
    const chunkId = `stored:${createHash('sha256').update(JSON.stringify([scope.documentId, scope.revision, start, excerpt])).digest('hex')}`;
    sources.set(key, {
      chunk_id: chunkId, original_text: excerpt, chunk_index: start,
      char_start: located ? offset : supplementary.length ? Array.from(raw.slice(0, start)).length : start,
      page_number: positive(description.page_number),
      section_title: clipped(description.section_title, 300) || null,
      section: clipped(description.clause_number || description.section, 300) || null,
      language: clipped(metadata.detectedLanguage, 20) || null,
    });
    return chunkId;
  };
  const riskData = matchesSourceRevision(metadata, risks) ? risks : null;
  const analysisData = matchesSourceRevision(metadata, analysis) ? analysis : null;
  const storedRisks = riskData?.flaggedClauses || [];
  let riskCoverageReduced = storedRisks.length > 60;
  const riskRows = storedRisks.slice(0, 60).flatMap((risk) => {
    const citations = risk.sourceEvidence || [];
    const mapped = citations.slice(0, 12).map((citation) => (
      citation.document_id === scope.documentId && Number.isSafeInteger(citation.char_start)
        ? exactSource(citation.source_excerpt, citation) : null
    ));
    const sourceIds = [...new Set(mapped.filter(Boolean))];
    const title = typeof risk.riskTitle === 'string' ? risk.riskTitle.trim() : '';
    const party = [risk.affectedParty, risk.affectedPartyRole].filter(Boolean).join(' / ').trim();
    const detail = [risk.reason, risk.commercialImpact, ...(risk.conditions || []), ...(risk.exceptions || [])].filter(Boolean).join(' ').trim();
    if (risk.validationStatus === 'SUPPORTED' && (!sourceIds.length
      || mapped.some((id) => !id) || citations.length > mapped.length
      || title.length > 300 || party.length > 200 || detail.length > 4000)) {
      riskCoverageReduced = true;
      return [];
    }
    return [{
      title: clipped(title, 300), labels: [risk.riskType, risk.contradictionStatus, risk.riskCategory, ...risk.clauseLabels || []].map(tag).filter(Boolean).slice(0, 20),
      source_ids: sourceIds, party: clipped(party, 200),
      severity: ['informational', 'low', 'medium', 'high', 'critical'].includes(risk.riskLevel) ? risk.riskLevel : '',
      status: clipped(risk.validationStatus, 32),
      detail: clipped(detail, 4000),
    }];
  });
  const clauses = (analysisData?.clauses || []).slice(0, 80).map((clause) => ({
    title: clipped(clause.clauseName || clause.clauseType, 300),
    ...(clause.inlegalbertCorroboratedLabels?.length ? {
      corroborated_labels: clause.inlegalbertCorroboratedLabels.map(tag)
        .filter((label) => label && (clause.labels || []).map(tag).includes(label)).slice(0, 20),
    } : {}),
    labels: [...new Set([clause.clauseType, ...(clause.labels || [])].map(tag).filter(Boolean))].slice(0, 20),
    source_ids: [...new Set((clause.labelEvidence?.length ? clause.labelEvidence.slice(0, 12).map((item) => exactSource(item.excerpt, {
      ...item, section: item.clause_id?.match(/:s(\d+(?:\.\d+)*)$/)?.[1] || clause.section,
    }))
      : [exactSource(clause.clauseText, { section: clause.section })]).filter(Boolean))],
    status: clipped(clause.status, 32),
  }));
  const provisions = (analysisData?.missingProvisions || []).slice(0, 50).map((item) => ({
    title: clipped(item.provision_name || item.name, 300), status: clipped(item.status, 32),
    source_ids: (item.status === 'PRESENT' ? [exactSource(item.supporting_text)] : []).filter(Boolean),
  }));
  if (raw && raw.length <= 65000 && !truncated) {
    for (const span of sourceSpans(raw)) exactSource(span);
  } else if (raw) {
    omitted = true;
    // For large documents include important scope qualifiers across the original text.
    for (const match of raw.matchAll(/[^\n.!?।]{0,300}\b(?:notwithstanding|supersedes?|amendment|except|subject to)\b[^\n.!?।]{0,500}[.!?।]?/giu)) {
      exactSource(match[0]);
      if (sources.size >= 112) break;
    }
  }
  const facts = [
    ...(analysisData?.parties || []).map((party) => [party.name, party.role].filter(Boolean).join(' · ')),
    ...(analysisData?.structuredDates || []).slice(0, 20).map((item) => item.original_text || item.date_text || item.value),
    ...(analysisData?.structuredFinances || []).slice(0, 20).map((item) => item.original_text || item.value),
    ...(analysisData?.structuredObligations || []).slice(0, 20).map((item) => item.supporting_evidence || item.action),
    ...(analysisData?.summary?.keyPoints || []).slice(0, 10),
  ].map((value) => clipped(value, 260)).filter(Boolean).slice(0, 80);
  const rawLegalNlp = metadata?.legalNlp && typeof metadata.legalNlp === 'object' ? metadata.legalNlp : null;
  const terminologyTopics = rawLegalNlp?.terminology_matches
    ? [...new Set(rawLegalNlp.terminology_matches
        .flatMap((entry) => (entry.terms || []).map((t) => tag(t.name)))
        .filter(Boolean))].slice(0, 24)
    : [];
  const taskStatuses = rawLegalNlp?.task_statuses && typeof rawLegalNlp.task_statuses === 'object'
    ? Object.fromEntries(
        Object.entries(rawLegalNlp.task_statuses)
          .filter(([k, v]) => typeof k === 'string' && typeof v === 'string')
          .map(([k, v]) => [clipped(k, 40), clipped(v, 40)])
      )
    : {};
  const legalNlpContext = rawLegalNlp ? {
    status: clipped(rawLegalNlp.status || 'not_applicable', 40),
    model_id: clipped(rawLegalNlp.model_id || '', 120),
    task_statuses: taskStatuses,
    terminology_topics: terminologyTopics,
  } : null;

  return {
    document_id: scope.documentId, owner_id: scope.ownerId, revision: scope.revision,
    title: clipped(document.title || document.originalName, 300),
    document_type: clipped(document.documentType || document.documentSubtype, 100),
    document_family: clipped(analysisData?.classification?.profile_analysis?.family || document.classification?.family || 'contractual', 40),
    processing_status: clipped(document.processingStatus, 40),
    analysis_version: clipped(riskData?.analysisVersion || analysisData?.sourceRevision, 40),
    coverage: !sources.size ? 'unavailable' : raw && !truncated && !omitted && raw.length <= 65000
      && metadata?.extractionComplete !== false && riskData?.extractionCoverage?.complete !== false ? 'complete' : 'partial',
    risk_status: riskCoverageReduced ? 'partial' : clipped(riskData?.analysisStatus, 40) || 'unavailable',
    summary: clipped(analysisData?.summary?.fullSummary, 3500),
    ...(legalNlpContext ? { legal_nlp: legalNlpContext } : {}),
    facts, sources: [...sources.values()].sort((left, right) => left.chunk_index - right.chunk_index),
    risks: riskRows, clauses, provisions,
  };
}

function limitAssistantPayload(payload) {
  const size = () => Buffer.byteLength(JSON.stringify(payload));
  const limit = 300000;
  if (size() <= limit) return payload;

  for (const record of [...payload.analysis.clauses, ...payload.analysis.provisions]) {
    delete record.detail;
  }
  payload.analysis.facts = [];
  payload.analysis.summary = '';
  delete payload.analysis.legal_nlp;
  payload.conversation.earlier_claims = [];
  while (size() > limit && payload.conversation.recent.length) payload.conversation.recent.shift();
  if (size() > limit) {
    const sources = payload.analysis.sources;
    while (size() > limit && sources.length) sources.pop();
    const ids = new Set(sources.map((record) => record.chunk_id));
    const risks = payload.analysis.risks.filter((record) => record.source_ids.every((id) => ids.has(id)));
    if (risks.length !== payload.analysis.risks.length) {
      payload.analysis.risks = risks;
      payload.analysis.risk_status = 'partial';
    }
    for (const record of [...payload.analysis.clauses, ...payload.analysis.provisions]) {
      record.source_ids = record.source_ids.filter((id) => ids.has(id));
    }
    payload.analysis.coverage = sources.length ? 'partial' : 'unavailable';
  }
  return payload;
}

module.exports = {
  DEFAULT_CONVERSATION, CONVERSATION_ID, revisionFor, matchesSourceRevision, selectedConversation,
  messagesForConversation, listConversations, newConversation, buildMemory, buildAnalysis, limitAssistantPayload,
};
