import { useEffect, useState } from 'react';
import { Bookmark, BookmarkCheck, ExternalLink, ShieldAlert } from 'lucide-react';
import { bookmarkAPI } from '../services/api';

const SEVERITIES = ['critical', 'high', 'medium', 'low', 'informational'];
const BADGE = {
  critical: 'badge-critical',
  high: 'badge-danger',
  medium: 'badge-warning',
  low: 'badge-neutral',
  informational: 'badge-neutral',
};
const VALIDATION_LABEL = {
  SUPPORTED: 'Verified',
  PARTIALLY_SUPPORTED: 'Partially Supported',
  REQUIRES_REVIEW: 'Needs Review',
  POTENTIALLY_MISSING: 'Insufficient Evidence',
  INSUFFICIENT_EVIDENCE: 'Insufficient Evidence',
  FAILED: 'Failed',
  NOT_APPLICABLE: 'Not Applicable',
  legacy: 'Legacy',
};
const PROVISION_LABEL = {
  PRESENT: 'Present',
  PARTIALLY_PRESENT: 'Partially Present',
  INCOMPLETE: 'Partially Present',
  PARTIAL: 'Partially Present',
  MISSING: 'Missing',
  POTENTIALLY_MISSING: 'Missing',
  NEEDS_REVIEW: 'Needs Review',
  UNVERIFIABLE: 'Needs Review',
  NOT_APPLICABLE: 'Not Applicable',
};

const titleCase = (value) => (value || '').replaceAll('_', ' ').replace(/\b\w/g, (char) => char.toUpperCase());
const partyOf = (finding) => finding.affectedParty || finding.partyPerspective || 'Unknown';
const labelsOf = (finding) => finding.clauseLabels?.length ? finding.clauseLabels : [finding.clauseType || 'other'];
const categoryOf = (finding) => finding.riskCategory || finding.category || 'other';
const severityOf = (finding) => (finding.riskLevel || 'low').toLowerCase();

function Distribution({ label, values }) {
  const counts = values.reduce((map, value) => map.set(value, (map.get(value) || 0) + 1), new Map());
  if (!counts.size) return null;
  return (
    <div>
      <strong className="text-xs">{label}</strong>
      <div className="flex gap-1 mt-1" style={{ flexWrap: 'wrap' }}>
        {[...counts].map(([value, count]) => <span className="badge badge-neutral" key={value}>{value} ({count})</span>)}
      </div>
    </div>
  );
}

function Filter({ label, choices, value, onChange }) {
  return (
    <label className="text-xs" style={{ display: 'grid', gap: '0.25rem', minWidth: '8rem' }}>
      {label}
      <select className="form-select" value={value} onChange={(event) => onChange(event.target.value)}>
        <option value="">All</option>
        {[...new Set(choices)].sort().map((choice) => <option key={choice} value={choice}>{VALIDATION_LABEL[choice] || titleCase(choice)}</option>)}
      </select>
    </label>
  );
}

function getFindingIdentity(finding, index = 0) {
  return String(
    finding?.riskId ||
    finding?.risk_id ||
    finding?._id ||
    finding?.clauseId ||
    `finding-${index}`
  );
}

function FindingCard({ finding, findingKey, isPinned, isPinLoading, pinError, onTogglePin, onSelectEvidence }) {
  const severity = severityOf(finding);
  const sources = finding.sourceEvidence || [];
  const versioned = Boolean(finding.validationStatus);
  const valKey = finding.validationStatus || 'legacy';
  const originalText = finding.originalWording || finding.original_wording || (!versioned ? finding.clauseText : '');
  const concern = finding.identifiedConcern || finding.identified_concern || finding.reason;
  const impact = finding.potentialImpact || finding.potential_impact || finding.commercialImpact;
  const improvement = finding.suggestedImprovement || finding.suggested_improvement || finding.suggestion;

  return (
    <article className={`finding-card severity-${severity}`}>
      <div className="flex items-start justify-between gap-2" style={{ marginBottom: '0.5rem' }}>
        <h5 style={{ margin: 0, fontSize: '0.95rem' }}>{finding.riskTitle || titleCase(finding.clauseType)}</h5>
        {onTogglePin && (
          <button
            type="button"
            className={`btn btn-xs ${isPinned ? 'btn-primary' : 'btn-ghost'} flex-center gap-1`}
            disabled={isPinLoading}
            onClick={() => onTogglePin(finding, findingKey)}
            aria-label={isPinned ? 'Unpin finding' : 'Pin finding'}
            title={isPinned ? 'Unpin finding from Saved Findings' : 'Pin finding across devices'}
          >
            {isPinned ? <BookmarkCheck size={13} /> : <Bookmark size={13} />}
            <span>{isPinLoading ? 'Saving…' : isPinned ? 'Pinned' : 'Pin'}</span>
          </button>
        )}
      </div>
      {pinError && <p className="text-xs text-danger" role="alert" style={{ margin: '0 0 0.4rem' }}>{pinError}</p>}
      <div className="flex gap-1 mb-2" style={{ flexWrap: 'wrap' }}>
        <span className={`badge ${BADGE[severity] || 'badge-neutral'}`}>{titleCase(severity)}</span>
        <span className={`badge ${valKey === 'SUPPORTED' ? 'badge-success' : 'badge-warning'}`}>
          {VALIDATION_LABEL[valKey] || titleCase(valKey)}
        </span>
        {finding.confidenceLevel && <span className="badge badge-neutral">Confidence · {titleCase(finding.confidenceLevel.toLowerCase())}</span>}
        <span className="badge badge-neutral">{titleCase(categoryOf(finding))}</span>
        {Number.isFinite(finding.scoreContribution) && (
          <span className="badge badge-neutral text-mono">+{finding.scoreContribution} pts</span>
        )}
      </div>
      <p className="text-xs muted">
        <strong>Affected party:</strong> {partyOf(finding)}
        {labelsOf(finding).length > 0 && ` · Related clauses: ${labelsOf(finding).map(titleCase).join(', ')}`}
      </p>
      {concern && <p className="text-sm"><strong>Identified concern:</strong> {concern}</p>}
      {impact && <p className="text-sm"><strong>Potential impact:</strong> {impact}</p>}
      {improvement && <p className="text-sm"><strong>Suggested improvement (AI guidance):</strong> {improvement}</p>}
      {!!sources.length && (
        <details>
          <summary>Original contractual wording &amp; source evidence ({sources.length})</summary>
          {sources.map((source) => {
            const location = [
              source.page_number && `Page ${source.page_number}`,
              source.clause_number && `Clause ${source.clause_number}`,
              source.section_title,
            ].filter(Boolean).join(' · ') || 'Extracted passage';
            return (
              <div className="source-verbatim-box mt-2" key={source.chunk_id}>
                <button className="btn btn-secondary btn-xs flex-center gap-1" type="button"
                  onClick={() => onSelectEvidence({
                    text: source.source_excerpt || '',
                    page: source.page_number ?? null,
                    section: source.clause_number || source.section_title || null,
                    clauseId: source.clause_id || source.sentence_id || source.chunk_id || null,
                    charStart: Number.isSafeInteger(source.char_start) ? source.char_start : null,
                    charEnd: Number.isSafeInteger(source.char_end) ? source.char_end : null,
                  })}>
                  <ExternalLink size={12} /> {location}
                </button>
                <blockquote style={{ margin: '0.5rem 0 0', whiteSpace: 'pre-wrap' }}>{source.source_excerpt}</blockquote>
                {!!source.surrounding_context?.length && <p className="text-xs muted">{source.surrounding_context.join(' ')}</p>}
              </div>
            );
          })}
        </details>
      )}
      {!sources.length && originalText && <blockquote className="source-verbatim-box">{originalText}</blockquote>}
      {finding.absenceAssessment && <p className="text-xs muted">
        Searched {finding.absenceAssessment.passages} original passages. {finding.absenceAssessment.reason}
      </p>}
      {(finding.conditions?.length > 0 || finding.exceptions?.length > 0 || finding.clarificationQuestions?.length > 0
        || finding.scoreReason || finding.suggestedRevision || finding.severityRationale || finding.assumptions?.length > 0) && (
        <details className="mt-2">
          <summary>Conditions, score rationale &amp; review notes</summary>
          {finding.scoreReason && <p className="text-xs"><strong>Score explanation:</strong> {finding.scoreReason}</p>}
          {finding.severityRationale && <p className="text-xs">{finding.severityRationale}</p>}
          {finding.conditions?.length > 0 && <p className="text-xs"><strong>Conditions:</strong> {finding.conditions.join(' ')}</p>}
          {finding.exceptions?.length > 0 && <p className="text-xs"><strong>Exceptions:</strong> {finding.exceptions.join(' ')}</p>}
          {finding.assumptions?.length > 0 && <p className="text-xs">{finding.assumptions.join(' ')}</p>}
          {finding.clarificationQuestions?.length > 0 && <ul className="text-xs">{finding.clarificationQuestions.map((question) => <li key={question}>{question}</li>)}</ul>}
          {finding.suggestedRevision && <p className="text-xs"><strong>Proposed wording:</strong> {finding.suggestedRevision}</p>}
        </details>
      )}
      {finding.requiresLegalReview && <p className="text-xs muted">Professional legal review recommended.</p>}
    </article>
  );
}

export default function RiskAnalysisPanel({
  documentId = null,
  documentRevision = 'rev-1',
  documentTitle = '',
  risk,
  findings = [],
  provisions,
  onSelectEvidence,
}) {
  const [filters, setFilters] = useState({});
  const [pinnedByKey, setPinnedByKey] = useState({});
  const [pinLoadingKey, setPinLoadingKey] = useState(null);
  const [pinErrorByKey, setPinErrorByKey] = useState({});

  useEffect(() => {
    if (!documentId || !bookmarkAPI?.byDocument) return undefined;
    let active = true;
    bookmarkAPI.byDocument(documentId)
      .then((res) => {
        if (!active) return;
        const list = res?.data?.data?.bookmarks || [];
        const map = {};
        for (const b of list) {
          const k = b.riskId || b.clauseId;
          if (k) map[String(k)] = b;
        }
        setPinnedByKey(map);
      })
      .catch(() => {});
    return () => { active = false; };
  }, [documentId, documentRevision]);

  const handleTogglePin = async (finding, findingKey) => {
    if (!documentId) return;
    setPinLoadingKey(findingKey);
    setPinErrorByKey((prev) => ({ ...prev, [findingKey]: null }));
    try {
      const existing = pinnedByKey[findingKey];
      if (existing?._id || existing?.id) {
        await bookmarkAPI.remove(existing._id || existing.id);
        setPinnedByKey((prev) => {
          const next = { ...prev };
          delete next[findingKey];
          return next;
        });
      } else {
        const firstSource = finding.sourceEvidence?.[0] || {};
        const payload = {
          documentId,
          documentRevision,
          documentTitle,
          riskId: findingKey,
          bookmarkType: 'risk_finding',
          title: finding.riskTitle || titleCase(finding.clauseType || 'Risk Finding'),
          description: finding.identifiedConcern || finding.identified_concern || finding.reason || '',
          explanation: finding.potentialImpact || finding.potential_impact || finding.commercialImpact || finding.reason || '',
          recommendation: finding.suggestedImprovement || finding.suggested_improvement || finding.suggestion || '',
          severity: severityOf(finding),
          clauseType: finding.clauseType || 'other',
          sourceText: finding.originalWording || finding.original_wording || finding.clauseText || firstSource.source_excerpt || '',
          sourcePage: finding.page || firstSource.page_number || null,
          sourceSection: finding.section || firstSource.clause_number || firstSource.section_title || null,
        };
        const res = await bookmarkAPI.create(payload);
        const created = res?.data?.data?.bookmark;
        if (created) {
          setPinnedByKey((prev) => ({ ...prev, [findingKey]: created }));
        }
      }
    } catch (err) {
      if (err?.status === 409 && err?.data?.data?.bookmark) {
        setPinnedByKey((prev) => ({ ...prev, [findingKey]: err.data.data.bookmark }));
      } else {
        setPinErrorByKey((prev) => ({
          ...prev,
          [findingKey]: err?.message || 'Unable to update bookmark.',
        }));
      }
    } finally {
      setPinLoadingKey(null);
    }
  };
  const score = risk?.overallRiskScore;
  const analysisStatus = risk?.analysisStatus || (risk ? 'legacy' : 'unavailable');
  const statusLabel = {
    complete: 'Verified',
    partial: 'Partially Supported',
    unverifiable: 'Insufficient Evidence',
    failed: 'Failed',
    not_applicable: 'Not Applicable',
    legacy: 'Legacy',
    unavailable: 'Unavailable',
  }[analysisStatus] || titleCase(analysisStatus);
  const visible = findings.filter((finding) =>
    (!filters.severity || severityOf(finding) === filters.severity) &&
    (!filters.category || categoryOf(finding) === filters.category) &&
    (!filters.party || [partyOf(finding), 'Both parties'].includes(filters.party)
      || partyOf(finding) === 'Both parties') &&
    (!filters.clause || labelsOf(finding).includes(filters.clause)) &&
    (!filters.validation || (finding.validationStatus || 'legacy') === filters.validation)
  );
  const supportedVisible = visible.filter((f) => (f.validationStatus || 'legacy') === 'SUPPORTED');
  const unverifiedVisible = visible.filter((f) => (f.validationStatus || 'legacy') !== 'SUPPORTED');
  const focusedParty = filters.party && filters.party !== 'Both parties';
  const conflicting = findings.filter((finding) => finding.detectionMethods?.includes('cross_clause')
    || (finding.sourceEvidence?.length > 1 && finding.validationStatus === 'REQUIRES_REVIEW'));
  return (
    <section className="mb-6" id="intel-section-risk">
      <div className="flex-center gap-2 mb-3">
        <ShieldAlert size={16} color="var(--color-primary)" />
        <h4 style={{ margin: 0 }}>Risk findings</h4>
        <span className={`badge ${analysisStatus === 'complete' ? 'badge-success' : analysisStatus === 'failed' ? 'badge-danger' : 'badge-neutral'}`}>
          {statusLabel}
        </span>
      </div>
      <div className="risk-score-card mb-4" style={{ padding: '1rem', flexWrap: 'wrap' }}>
        {typeof score === 'number' && (
          <div className={`risk-circle-badge risk-bg-${risk.overallRiskLevel || 'low'}`}>
            <span className="score-val">{score}</span><span className="score-label">/ 100</span>
          </div>
        )}
        <div style={{ flex: '1 1 11rem' }}>
          <strong>{typeof score === 'number' ? 'Overall document score' : 'Risk score unavailable'}</strong>
          {typeof score === 'number' && (
            <p className="text-xs muted" style={{ margin: '0.2rem 0 0' }}>
              Strongest supported finding weighted by confidence plus capped distinct exposures. Findings awaiting review contribute 0 points.
            </p>
          )}
          <div className="flex gap-1 mt-2" style={{ flexWrap: 'wrap' }}>
            {SEVERITIES.map((severity) => (
              <span key={severity} className={`badge ${BADGE[severity]}`}>
                {titleCase(severity)} {findings.filter((item) => severityOf(item) === severity).length}
              </span>
            ))}
          </div>
          {risk?.limitations?.map((limitation) => <p className="text-xs muted" key={limitation}>{limitation}</p>)}
          {analysisStatus === 'legacy' && <p className="text-xs muted">Legacy analysis. Reprocessing provides sentence-level evidence validation.</p>}
        </div>
      </div>
      <div className="mb-3" style={{ display: 'grid', gap: '0.5rem' }}>
        <Distribution label="Risk categories" values={findings.map((finding) => titleCase(categoryOf(finding)))} />
        <Distribution label="Affected parties" values={findings.map(partyOf)} />
        {conflicting.length > 0 && <p className="text-sm">Cross-clause conflicts requiring review: {conflicting.length}</p>}
      </div>
      <div className="flex gap-2 mb-3" style={{ flexWrap: 'wrap' }}>
        {[
          ['severity', 'Severity', SEVERITIES],
          ['category', 'Risk category', findings.map(categoryOf)],
          ['party', 'Affected party', findings.map(partyOf)],
          ['clause', 'Clause type', findings.flatMap(labelsOf)],
          ['validation', 'Verification status', findings.map((finding) => finding.validationStatus || 'legacy')],
        ].map(([key, label, choices]) => (
          <Filter key={key} label={label} choices={choices} value={filters[key] || ''}
            onChange={(value) => setFilters((current) => ({ ...current, [key]: value }))} />
        ))}
      </div>
      {focusedParty && <p className="text-xs muted">Perspective: {filters.party}. The overall score covers the entire document.</p>}
      {visible.length === 0 && <p className="text-sm muted">No findings match the current filters.</p>}
      {supportedVisible.length > 0 && (
        <div className="mb-4">
          <h5 className="text-xs muted" style={{ textTransform: 'uppercase', letterSpacing: '0.04em' }}>
            Verified &amp; Supported Findings ({supportedVisible.length})
          </h5>
          <div style={{ display: 'grid', gap: '0.75rem' }}>
            {supportedVisible.map((finding, index) => {
              const fKey = getFindingIdentity(finding, index);
              return (
                <FindingCard
                  key={fKey}
                  finding={finding}
                  findingKey={fKey}
                  isPinned={Boolean(pinnedByKey[fKey])}
                  isPinLoading={pinLoadingKey === fKey}
                  pinError={pinErrorByKey[fKey]}
                  onTogglePin={documentId ? handleTogglePin : null}
                  onSelectEvidence={onSelectEvidence}
                />
              );
            })}
          </div>
        </div>
      )}
      {unverifiedVisible.length > 0 && (
        <div className="mb-3">
          <h5 className="text-xs muted" style={{ textTransform: 'uppercase', letterSpacing: '0.04em' }}>
            Needs Review / Insufficient Evidence ({unverifiedVisible.length})
          </h5>
          <div style={{ display: 'grid', gap: '0.75rem' }}>
            {unverifiedVisible.map((finding, index) => {
              const fKey = getFindingIdentity(finding, index);
              return (
                <FindingCard
                  key={fKey}
                  finding={finding}
                  findingKey={fKey}
                  isPinned={Boolean(pinnedByKey[fKey])}
                  isPinLoading={pinLoadingKey === fKey}
                  pinError={pinErrorByKey[fKey]}
                  onTogglePin={documentId ? handleTogglePin : null}
                  onSelectEvidence={onSelectEvidence}
                />
              );
            })}
          </div>
        </div>
      )}
      {!!provisions?.length && (
        <details className="mt-3">
          <summary>Provision checklist ({provisions.length})</summary>
          <ul className="text-sm">
            {provisions.map((provision, index) => (
              <li key={provision.id || index} className="mt-2">
                <strong>{titleCase(provision.name || provision.provision_name)}</strong> · {PROVISION_LABEL[provision.status] || titleCase(provision.status)}
                {provision.details && <div className="text-xs muted">{provision.details}</div>}
              </li>
            ))}
          </ul>
        </details>
      )}
    </section>
  );
}
