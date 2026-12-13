import { useCallback, useEffect, useMemo, useState } from 'react';
import { useNavigate, Link } from 'react-router-dom';
import {
  AlertCircle,
  Bookmark,
  BookmarkCheck,
  ExternalLink,
  FileSearch,
  FileText,
  Plus,
  Search,
  ShieldAlert,
} from 'lucide-react';
import { bookmarkAPI, documentAPI } from '../services/api';
import Spinner from '../components/Spinner';
import UploadModal from '../components/UploadModal';
import '../styles/dashboard.css';

export const LEGACY_BOOKMARKS_STORAGE_KEY = 'legalmind_saved_findings';

// eslint-disable-next-line react-refresh/only-export-components
export function normalizeFindingItem(raw = {}) {
  const severity = String(raw.severity || raw.riskLevel || 'medium').toLowerCase();
  const sourceText = raw.sourceText || raw.originalWording || raw.original_wording || raw.clauseText || '';
  const description = raw.description || raw.identifiedConcern || raw.identified_concern || raw.reason || '';
  const explanation = raw.explanation || raw.potentialImpact || raw.potential_impact || raw.commercialImpact || '';
  const recommendation = raw.recommendation || raw.suggestedImprovement || raw.suggested_improvement || raw.suggestion || '';
  const sourcePage = raw.sourcePage ?? raw.page ?? raw.sourceEvidence?.[0]?.page_number ?? null;
  const sourceSection = raw.sourceSection || raw.section || raw.sourceEvidence?.[0]?.clause_number || null;

  return {
    ...raw,
    id: raw._id || raw.id || raw.riskId || raw.clauseId,
    title: raw.title || raw.riskTitle || (raw.clauseType ? raw.clauseType.replace(/_/g, ' ') : 'Saved Finding'),
    severity,
    riskLevel: severity,
    sourceText,
    clauseText: sourceText,
    description,
    reason: description || explanation,
    explanation,
    recommendation,
    suggestion: recommendation,
    sourcePage,
    page: sourcePage,
    sourceSection,
    section: sourceSection,
  };
}

export default function SavedFindingsPage() {
  const navigate = useNavigate();

  const [documents, setDocuments] = useState([]);
  const [bookmarks, setBookmarks] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [migrationNote, setMigrationNote] = useState(null);
  const [activeTab, setActiveTab] = useState('bookmarked_clauses'); // 'flagged_risks' | 'bookmarked_clauses'
  const [search, setSearch] = useState('');
  const [typeFilter, setTypeFilter] = useState('ALL');
  const [severityFilter, setSeverityFilter] = useState('ALL');
  const [docFilter, setDocFilter] = useState('ALL');
  const [uploadModalOpen, setUploadModalOpen] = useState(false);

  const loadData = useCallback(async () => {
    try {
      setLoading(true);
      setError(null);

      // Idempotent legacy localStorage -> server migration (preserves unmigrated items if any)
      let legacyRaw = null;
      try {
        legacyRaw = localStorage.getItem(LEGACY_BOOKMARKS_STORAGE_KEY);
      } catch {
        legacyRaw = null;
      }
      if (legacyRaw) {
        try {
          const parsed = JSON.parse(legacyRaw);
          if (Array.isArray(parsed) && parsed.length > 0) {
            const migRes = await bookmarkAPI.migrateLegacy(parsed);
            const unmigrated = migRes?.data?.data?.unmigrated || [];
            if (unmigrated.length === 0) {
              localStorage.removeItem(LEGACY_BOOKMARKS_STORAGE_KEY);
            } else {
              localStorage.setItem(LEGACY_BOOKMARKS_STORAGE_KEY, JSON.stringify(unmigrated));
              setMigrationNote(`${unmigrated.length} legacy browser bookmark(s) could not be linked to active documents and were preserved locally.`);
            }
          }
        } catch {
          // Keep existing localStorage untouched if migration fails
        }
      }

      const [docsRes, bmRes] = await Promise.all([
        documentAPI.list(),
        bookmarkAPI.list(),
      ]);

      const rawDocs =
        docsRes?.data?.data?.documents ||
        docsRes?.data?.documents ||
        (Array.isArray(docsRes?.data?.data) ? docsRes.data.data : null) ||
        (Array.isArray(docsRes?.data) ? docsRes.data : []);
      setDocuments(Array.isArray(rawDocs) ? rawDocs : []);

      const rawBookmarks = bmRes?.data?.data?.bookmarks || [];
      setBookmarks(Array.isArray(rawBookmarks) ? rawBookmarks.map(normalizeFindingItem) : []);
    } catch (err) {
      console.error('Failed to load saved findings:', err);
      setError(err?.message || 'Unable to load saved findings.');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadData();
  }, [loadData]);

  // All flagged findings across live user documents (keyed by immutable riskId)
  const allFlaggedFindings = useMemo(() => {
    const findings = [];
    for (const doc of documents) {
      const riskRecord = Array.isArray(doc.riskFindings) ? doc.riskFindings[0] : doc.riskFindings;
      const clauses = riskRecord?.flaggedClauses || [];
      for (const [idx, fc] of clauses.entries()) {
        const immutableRiskId = String(fc.riskId || fc._id || `legacy:${doc._id}:${fc.clauseType || 'clause'}:${idx}`);
        findings.push(normalizeFindingItem({
          ...fc,
          riskId: immutableRiskId,
          documentId: doc._id,
          documentRevision: doc.documentRevision || riskRecord?.sourceRevision || `v${doc.version || 1}`,
          documentTitle: doc.originalName || doc.title,
          documentType: doc.documentType,
        }));
      }
    }
    return findings;
  }, [documents]);

  const bookmarkByKey = useMemo(() => {
    const map = new Map();
    for (const b of bookmarks) {
      const key = `${b.documentId}:${b.riskId || b.clauseId || b.id}`;
      map.set(key, b);
    }
    return map;
  }, [bookmarks]);

  const handleToggleBookmark = async (finding) => {
    try {
      if (finding._id && activeTab === 'bookmarked_clauses') {
        await bookmarkAPI.remove(finding._id);
        setBookmarks((prev) => prev.filter((b) => String(b._id) !== String(finding._id)));
        return;
      }

      const key = `${finding.documentId}:${finding.riskId || finding.clauseId || finding.id}`;
      const existing = bookmarkByKey.get(key);
      if (existing?._id) {
        await bookmarkAPI.remove(existing._id);
        setBookmarks((prev) => prev.filter((b) => String(b._id) !== String(existing._id)));
      } else {
        const res = await bookmarkAPI.create({
          documentId: finding.documentId,
          documentRevision: finding.documentRevision || 'rev-1',
          documentTitle: finding.documentTitle,
          riskId: finding.riskId || String(finding.id),
          bookmarkType: 'risk_finding',
          title: finding.title,
          description: finding.description,
          explanation: finding.explanation,
          recommendation: finding.recommendation,
          severity: finding.severity,
          clauseType: finding.clauseType || 'other',
          sourceText: finding.sourceText,
          sourcePage: finding.sourcePage,
          sourceSection: finding.sourceSection,
        });
        const created = res?.data?.data?.bookmark;
        if (created) {
          setBookmarks((prev) => [normalizeFindingItem(created), ...prev]);
        }
      }
    } catch (err) {
      setError(err?.message || 'Unable to update server bookmark.');
    }
  };

  const currentItems = activeTab === 'flagged_risks' ? allFlaggedFindings : bookmarks;

  const filteredItems = useMemo(() => {
    return currentItems.filter((item) => {
      if (typeFilter !== 'ALL' && item.clauseType !== typeFilter) return false;
      if (severityFilter !== 'ALL' && item.severity !== severityFilter) return false;
      if (docFilter !== 'ALL' && String(item.documentId) !== String(docFilter)) return false;
      if (search.trim()) {
        const q = search.toLowerCase();
        const matches =
          (item.title || '').toLowerCase().includes(q) ||
          (item.clauseType || '').toLowerCase().includes(q) ||
          (item.sourceText || '').toLowerCase().includes(q) ||
          (item.documentTitle || '').toLowerCase().includes(q) ||
          (item.description || '').toLowerCase().includes(q);
        if (!matches) return false;
      }
      return true;
    });
  }, [currentItems, typeFilter, severityFilter, docFilter, search]);

  const uniqueClauseTypes = useMemo(() => {
    const set = new Set();
    currentItems.forEach((i) => { if (i.clauseType) set.add(i.clauseType); });
    return Array.from(set);
  }, [currentItems]);

  const uniqueDocs = useMemo(() => {
    const map = new Map();
    currentItems.forEach((i) => {
      if (i.documentId && !map.has(String(i.documentId))) {
        map.set(String(i.documentId), i.documentTitle || 'Contract');
      }
    });
    return Array.from(map.entries());
  }, [currentItems]);

  const openEvidence = (item) => {
    if (item.sourceStatus === 'deleted') return;
    navigate(`/documents/${item.documentId}?section=3`, {
      state: {
        citation: {
          text: item.sourceText || '',
          page: item.sourcePage ?? null,
          section: item.sourceSection || null,
        },
      },
    });
  };

  return (
    <div className="page">
      <div className="container">
        <div className="page-header">
          <div>
            <div className="flex items-center gap-2 mb-1">
              <span className="badge badge-neutral" style={{ letterSpacing: '0.08em' }}>CLAUSE GOVERNANCE</span>
            </div>
            <h1 className="page-title">Saved Findings &amp; Critical Clauses</h1>
            <p className="page-subtitle">
              Inspect server-persisted pinned findings, review flagged risk clauses, and jump straight to supporting evidence across devices.
            </p>
          </div>
          <div className="flex gap-2">
            <button className="btn btn-primary flex-center gap-2" onClick={() => setUploadModalOpen(true)}>
              <Plus size={16} />
              <span>Upload Contract</span>
            </button>
          </div>
        </div>

        {migrationNote && (
          <div className="alert alert-warning mb-4 flex items-center gap-2 text-xs">
            <AlertCircle size={15} />
            <span>{migrationNote}</span>
          </div>
        )}

        {error && (
          <div className="alert alert-danger mb-4 flex items-center gap-2 text-xs">
            <AlertCircle size={15} />
            <span>{error}</span>
          </div>
        )}

        <div className="section-segment-nav mb-4">
          <button
            type="button"
            className={`section-segment-btn ${activeTab === 'bookmarked_clauses' ? 'active' : ''}`}
            onClick={() => { setActiveTab('bookmarked_clauses'); setTypeFilter('ALL'); }}
          >
            <BookmarkCheck size={14} />
            <span>Bookmarked Provisions ({bookmarks.length})</span>
          </button>
          <button
            type="button"
            className={`section-segment-btn ${activeTab === 'flagged_risks' ? 'active' : ''}`}
            onClick={() => { setActiveTab('flagged_risks'); setTypeFilter('ALL'); }}
          >
            <ShieldAlert size={14} />
            <span>Flagged Risk Findings ({allFlaggedFindings.length})</span>
          </button>
        </div>

        <div className="card mb-4" style={{ padding: 'var(--space-4)' }}>
          <div className="flex items-center justify-between gap-3 flex-wrap">
            <div className="search-bar" style={{ flex: '1 1 220px' }}>
              <Search size={14} />
              <input
                type="text"
                placeholder="Search title, clause text, document, or explanation..."
                value={search}
                onChange={(e) => setSearch(e.target.value)}
              />
            </div>

            <div className="flex items-center gap-2 flex-wrap">
              <select
                aria-label="Filter by severity"
                className="input-select"
                style={{ padding: '0.4rem 0.75rem', fontSize: 'var(--text-xs)' }}
                value={severityFilter}
                onChange={(e) => setSeverityFilter(e.target.value)}
              >
                <option value="ALL">All Severities</option>
                <option value="critical">Critical</option>
                <option value="high">High</option>
                <option value="medium">Medium</option>
                <option value="low">Low</option>
                <option value="informational">Informational</option>
              </select>

              <select
                aria-label="Filter by document"
                className="input-select"
                style={{ padding: '0.4rem 0.75rem', fontSize: 'var(--text-xs)' }}
                value={docFilter}
                onChange={(e) => setDocFilter(e.target.value)}
              >
                <option value="ALL">All Documents</option>
                {uniqueDocs.map(([docId, docName]) => (
                  <option key={docId} value={docId}>{docName}</option>
                ))}
              </select>

              <select
                aria-label="Filter by clause type"
                className="input-select"
                style={{ padding: '0.4rem 0.75rem', fontSize: 'var(--text-xs)' }}
                value={typeFilter}
                onChange={(e) => setTypeFilter(e.target.value)}
              >
                <option value="ALL">All Clause Types</option>
                {uniqueClauseTypes.map((t) => (
                  <option key={t} value={t}>{t.replace(/_/g, ' ').toUpperCase()}</option>
                ))}
              </select>
            </div>
          </div>
        </div>

        {loading ? (
          <Spinner label="Loading saved findings &amp; clauses…" />
        ) : filteredItems.length === 0 ? (
          <div className="card empty-state p-6 text-center">
            <FileSearch size={36} color="var(--color-text-secondary)" style={{ margin: '0 auto 1rem' }} />
            <h3>No provisions found</h3>
            <p className="muted text-sm mt-1 max-w-md" style={{ margin: '0 auto' }}>
              {activeTab === 'flagged_risks'
                ? 'No flagged risk clauses match your current filters.'
                : 'You have not pinned any findings yet. Pin clauses in Document Intelligence to access them across devices.'}
            </p>
            <button className="btn btn-secondary mt-4" onClick={() => navigate('/documents')}>
              Explore Documents
            </button>
          </div>
        ) : (
          <div className="flex flex-col gap-4">
            {filteredItems.map((item, idx) => {
              const isBookmarked =
                activeTab === 'bookmarked_clauses' ||
                bookmarkByKey.has(`${item.documentId}:${item.riskId || item.clauseId || item.id}`);
              const severityClass =
                item.severity === 'critical' || item.severity === 'high'
                  ? 'badge-danger'
                  : item.severity === 'medium'
                  ? 'badge-warning'
                  : 'badge-neutral';

              return (
                <div key={item._id || item.riskId || idx} className="card" style={{ padding: 'var(--space-4)' }}>
                  <div className="flex items-start justify-between flex-wrap gap-2 mb-2">
                    <div className="flex items-center gap-2 flex-wrap">
                      <span className="badge badge-neutral text-xs text-mono" style={{ textTransform: 'uppercase' }}>
                        {(item.clauseType || 'other').replace(/_/g, ' ')}
                      </span>
                      <span className={`badge ${severityClass} text-xs text-mono`}>
                        {item.severity.toUpperCase()}
                      </span>
                      {item.sourcePage && (
                        <span className="badge badge-neutral text-xs text-mono">Page {item.sourcePage}</span>
                      )}
                      {item.sourceStatus === 'deleted' && (
                        <span className="badge badge-danger text-xs">Source Document Deleted</span>
                      )}
                      {item.sourceStatus === 'stale_revision' && (
                        <span className="badge badge-warning text-xs">Updated Revision Available</span>
                      )}
                    </div>

                    <div className="flex items-center gap-2">
                      {item.sourceStatus !== 'deleted' && (
                        <Link
                          to={`/documents/${item.documentId}?section=3`}
                          className="text-xs flex items-center gap-1 muted hover:underline text-mono"
                        >
                          <FileText size={12} />
                          <span>{item.documentTitle}</span>
                          <ExternalLink size={11} />
                        </Link>
                      )}
                      <button
                        type="button"
                        className={`btn btn-sm ${isBookmarked ? 'btn-primary' : 'btn-ghost'}`}
                        style={{ padding: '0.25rem 0.6rem', fontSize: '11px' }}
                        onClick={() => handleToggleBookmark(item)}
                        title={isBookmarked ? 'Unpin bookmark' : 'Pin finding'}
                      >
                        {isBookmarked ? <BookmarkCheck size={13} /> : <Bookmark size={13} />}
                      </button>
                    </div>
                  </div>

                  <h4 style={{ margin: '0 0 0.4rem', fontSize: '0.95rem' }}>{item.title}</h4>

                  {item.sourceText && (
                    <div
                      style={{
                        background: 'var(--color-surface-2)',
                        borderLeft: '3px solid var(--color-border-strong)',
                        padding: '0.75rem 1rem',
                        fontFamily: 'var(--font-mono)',
                        fontSize: 'var(--text-xs)',
                        color: 'var(--color-text)',
                        borderRadius: '0 var(--radius-sm) var(--radius-sm) 0',
                        lineHeight: 1.6,
                        margin: '0.5rem 0',
                      }}
                    >
                      &ldquo;{item.sourceText}&rdquo;
                    </div>
                  )}

                  {item.description && (
                    <div className="mt-2 text-xs" style={{ color: 'var(--color-text-secondary)' }}>
                      <strong>Risk Analysis:</strong> {item.description}
                    </div>
                  )}

                  {item.recommendation && (
                    <div
                      className="mt-2 p-2 border border-subtle text-xs"
                      style={{
                        borderRadius: 'var(--radius-sm)',
                        background: 'rgba(34, 197, 94, 0.05)',
                        color: 'var(--color-text)',
                      }}
                    >
                      <strong>Remediation Recommendation:</strong> {item.recommendation}
                    </div>
                  )}

                  <div className="flex justify-end mt-3 pt-2 border-t border-subtle">
                    <button
                      type="button"
                      className="btn btn-secondary btn-sm text-xs flex items-center gap-1"
                      disabled={item.sourceStatus === 'deleted'}
                      onClick={() => openEvidence(item)}
                    >
                      <span>{item.sourceStatus === 'deleted' ? 'Source Unavailable' : 'Open Exact Evidence'}</span>
                      {item.sourceStatus !== 'deleted' && <ExternalLink size={11} />}
                    </button>
                  </div>
                </div>
              );
            })}
          </div>
        )}

        <UploadModal
          isOpen={uploadModalOpen}
          onClose={() => setUploadModalOpen(false)}
          onSuccess={(newDoc) => {
            loadData();
            const targetId = newDoc?._id || newDoc?.id || newDoc?.documentId;
            if (targetId && targetId !== 'undefined' && targetId !== 'null') {
              navigate(`/documents/${targetId}`);
            } else {
              navigate('/documents');
            }
          }}
        />
      </div>
    </div>
  );
}
