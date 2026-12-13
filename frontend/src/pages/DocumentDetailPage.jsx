import { useCallback, useEffect, useState } from 'react';
import { useLocation, useNavigate, useParams } from 'react-router-dom';
import {
  AlertCircle,
  AlertTriangle,
  ArrowLeft,
  Columns,
  Download,
  GitBranch,
  Globe,
  History,
  Layers,
  MessageSquare,
  RefreshCw,
  ShieldAlert,
} from 'lucide-react';

import DocumentViewerPane from '../components/DocumentViewerPane';
import IntelligenceWorkspacePane from '../components/IntelligenceWorkspacePane';
import DocumentVersionModal from '../components/DocumentVersionModal';
import DocumentCompareWorkspace from '../components/DocumentCompareWorkspace';
import Spinner from '../components/Spinner';

import { documentAPI, reportAPI } from '../services/api';
import { normalizeEvidence } from '../utils/evidence';
import { STORAGE_KEYS, downloadBlobFile } from '../config/constants';

const isValidObjectId = (val) => Boolean(val && typeof val === 'string' && /^[0-9a-fA-F]{24}$/.test(val));

import ProcessingTracker from '../components/ProcessingTracker';
import { streamProcessingStatus } from '../services/api';

export default function DocumentDetailPage() {
  const { id } = useParams();
  const navigate = useNavigate();

  const [docRecord, setDocRecord] = useState(null);
  const [metadata, setMetadata] = useState(null);
  const [analysis, setAnalysis] = useState(null);
  const [risk, setRisk] = useState(null);
  const [loading, setLoading] = useState(true);
  const [generatingReport, setGeneratingReport] = useState(false);
  const [isRetrying, setIsRetrying] = useState(false);

  // Granular error state: 'invalid_id' | 'not_found' | 'access_denied' | 'server_error' | null
  const [errorState, setErrorState] = useState(null);
  const [errorMessage, setErrorMessage] = useState('');

  // Version history & Comparison states
  const [versions, setVersions] = useState([]);
  const [availableDocs, setAvailableDocs] = useState([]);
  const [isVersionModalOpen, setIsVersionModalOpen] = useState(false);
  const [isCompareMode, setIsCompareMode] = useState(false);
  const [compareTargetId, setCompareTargetId] = useState(null);

  // Split-pane layout modes: 'split-50' | 'split-40-60' | 'split-60-40' | 'focus-doc' | 'focus-intel'
  const [splitMode, setSplitMode] = useState(() => {
    try {
      const stored = localStorage.getItem(STORAGE_KEYS.SPLIT_MODE);
      if (stored) return stored;
      const pref = localStorage.getItem(STORAGE_KEYS.DEFAULT_SPLIT_RATIO);
      if (pref === '40/60') return 'split-40-60';
      if (pref === '60/40') return 'split-60-40';
      return 'split-50';
    } catch {
      return 'split-50';
    }
  });

  // Evidence targeting state
  const location = useLocation();
  const [activeEvidence, setActiveEvidence] = useState(() => normalizeEvidence(location.state?.citation));

  const setAndStoreSplitMode = (mode) => {
    setSplitMode(mode);
    try {
      localStorage.setItem(STORAGE_KEYS.SPLIT_MODE, mode);
    } catch {
      // storage unavailable
    }
  };

  const loadData = useCallback(async () => {
    // 1. Validate route parameter before making network requests
    if (!id || id === 'undefined' || id === 'null' || !isValidObjectId(id)) {
      setErrorState('invalid_id');
      setErrorMessage(
        id === 'undefined' || id === 'null'
          ? 'Invalid document identifier in URL route (/documents/undefined).'
          : `Invalid document identifier format: "${id}". Expected a 24-character hexadecimal identifier.`
      );
      setDocRecord(null);
      setLoading(false);
      return;
    }

    try {
      setLoading(true);
      setErrorState(null);
      setErrorMessage('');
      const res = await documentAPI.getById(id);
      const data = res?.data?.data || res?.data || {};
      const doc = data.document || data;

      if (!doc || !doc._id) {
        setErrorState('not_found');
        setErrorMessage('Document not found in this workspace.');
        setDocRecord(null);
        return;
      }

      setDocRecord(doc);
      setMetadata(doc?.metadata || data.metadata || null);
      setAnalysis(doc?.analysis || data.analysis || null);
      setRisk(doc?.riskFindings || doc?.risk || data.risk || null);
    } catch (err) {
      console.error('Failed to load document detail:', err);
      const status = err?.status || err?.response?.status;
      if (status === 403 || status === 401) {
        setErrorState('access_denied');
        setErrorMessage('Access denied. You do not have permission to view this document in this workspace.');
      } else if (status === 404) {
        setErrorState('not_found');
        setErrorMessage('The requested contract was not found. It may have been removed or deleted.');
      } else if (status === 400) {
        setErrorState('invalid_id');
        setErrorMessage(err.message || 'Invalid document identifier.');
      } else {
        setErrorState('server_error');
        setErrorMessage(err.message || 'Unable to load document intelligence workspace due to a network or server error.');
      }
      setDocRecord(null);
    } finally {
      setLoading(false);
    }
  }, [id]);

  const loadVersions = useCallback(async () => {
    if (!isValidObjectId(id)) return;
    try {
      const res = await documentAPI.getVersions(id);
      setVersions(res?.data?.data?.versions || []);
    } catch (err) {
      console.error('Failed to load document versions:', err);
      setVersions([]);
    }
  }, [id]);

  const loadAllDocuments = useCallback(async () => {
    try {
      const res = await documentAPI.list();
      const rawDocs = res?.data?.data?.documents || res?.data?.documents || [];
      setAvailableDocs(Array.isArray(rawDocs) ? rawDocs : []);
    } catch {
      // ignore
    }
  }, []);

  useEffect(() => {
    loadData();
    loadVersions();
    loadAllDocuments();
  }, [loadData, loadVersions, loadAllDocuments]);

  const processingState = docRecord?.processingStatus || docRecord?.status;
  const [processingConnection, setProcessingConnection] = useState('connecting');
  useEffect(() => {
    if (!isValidObjectId(id) || !['pending', 'uploaded', 'queued', 'processing', 'retrying'].includes(processingState)) return;
    const controller = new AbortController();
    let timer;
    let stamp = 0;
    let terminal = false;
    const accept = (status) => {
      if (controller.signal.aborted || terminal || status.documentId !== id) return;
      const updated = Date.parse(status.updatedAt) || 0;
      if (updated && updated <= stamp) return;
      stamp = updated;
      setProcessingConnection('connected');
      setDocRecord((prev) => prev ? { ...prev, ...status } : prev);
      if (['completed', 'partially_processed', 'failed'].includes(status.processingStatus)) {
        terminal = true;
        loadData();
      }
    };
    const connect = async () => {
      try { await streamProcessingStatus(id, controller.signal, accept); }
      catch { if (!controller.signal.aborted) setProcessingConnection('offline'); }
      if (controller.signal.aborted || terminal) return;
      try { accept((await documentAPI.getStatus(id)).data?.data || {}); }
      catch { if (!controller.signal.aborted) setProcessingConnection('offline'); }
      if (!controller.signal.aborted && !terminal) timer = setTimeout(connect, 3500);
    };
    void connect();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [id, processingState, loadData]);

  const handleRetryPipeline = async (options) => {
    try {
      setIsRetrying(true);
      const res = await documentAPI.retry(id, options);
      const updated = res?.data?.data;
      if (updated) {
        setDocRecord((prev) => ({
          ...prev,
          ...updated,
          processingStatus:   updated.processingStatus,
          processingStage:    updated.processingStage,
          processingProgress: updated.processingProgress,
          retryCount:         updated.retryCount,
          processingError:    null,
          ragAvailable:       false,
        }));
      }

    } catch (err) {
      alert(err.message || 'Failed to restart document analysis pipeline');
    } finally {
      setIsRetrying(false);
    }
  };

  const handleSelectEvidence = (evidenceOrText, fallbackPage = null) => {
    const normalized = normalizeEvidence(evidenceOrText, fallbackPage);
    if (!normalized) return;
    setActiveEvidence({ ...normalized });
    // If the document pane was hidden, open 50/50 split so user sees source
    if (splitMode === 'focus-intel') {
      setAndStoreSplitMode('split-50');
    }
  };

  const handleClearEvidence = () => {
    setActiveEvidence(null);
  };

  const handleGeneratePDF = async () => {
    try {
      setGeneratingReport(true);
      const res = await reportAPI.generate(id);
      const report = res?.data?.data || res?.data?.report || res?.data;

      const reportId = report.reportId || report.id || report._id;
      const dlRes = await reportAPI.download(reportId);
      const blob = new Blob([dlRes.data], { type: 'application/pdf' });
      downloadBlobFile(blob, report.fileName || `audit_report_${id}.pdf`);
    } catch (err) {
      alert(err.message || 'Failed to generate PDF audit report');
    } finally {
      setGeneratingReport(false);
    }
  };

  const formatSize = (bytes) => {
    if (!bytes) return null;
    const kb = bytes / 1024;
    return kb > 1024 ? `${(kb / 1024).toFixed(2)} MB` : `${kb.toFixed(1)} KB`;
  };

  if (loading) {
    return (
      <div className="page">
        <div className="container" style={{ paddingTop: '5rem', textAlign: 'center' }}>
          <Spinner label="Loading document intelligence workspace…" />
        </div>
      </div>
    );
  }

  if (errorState || !docRecord) {
    const isInvalid = errorState === 'invalid_id' || id === 'undefined' || id === 'null' || !isValidObjectId(id);
    const isAccessDenied = errorState === 'access_denied';
    const isNotFound = errorState === 'not_found';

    return (
      <div className="page">
        <div className="container" style={{ paddingTop: '3.5rem', maxWidth: '720px' }}>
          <div
            className={`alert ${
              isAccessDenied ? 'alert-warning' : isInvalid ? 'alert-warning' : 'alert-error'
            }`}
            style={{
              display: 'flex',
              alignItems: 'flex-start',
              gap: '1rem',
              padding: '1.5rem',
              borderRadius: '8px',
              border: isAccessDenied
                ? '1px solid var(--color-warning)'
                : isInvalid
                ? '1px solid var(--color-warning)'
                : '1px solid var(--color-danger)',
              background: 'var(--color-surface)',
            }}
          >
            {isAccessDenied ? (
              <ShieldAlert size={24} style={{ flexShrink: 0, marginTop: '2px', color: 'var(--color-warning)' }} />
            ) : isInvalid ? (
              <AlertTriangle size={24} style={{ flexShrink: 0, marginTop: '2px', color: 'var(--color-warning)' }} />
            ) : (
              <AlertCircle size={24} style={{ flexShrink: 0, marginTop: '2px', color: 'var(--color-danger)' }} />
            )}
            <div>
              <h3 style={{ margin: '0 0 0.5rem 0', fontSize: '1.05rem', fontWeight: 600, color: 'var(--color-text)' }}>
                {isAccessDenied
                  ? 'Access Denied — Restricted Contract'
                  : isInvalid
                  ? 'Invalid Document Identifier'
                  : isNotFound
                  ? 'Document Not Found'
                  : 'Workspace Connection Error'}
              </h3>
              <p style={{ margin: 0, fontSize: '0.9rem', lineHeight: 1.5, color: 'var(--color-text-secondary)' }}>
                {errorMessage ||
                  (isInvalid
                    ? 'The document link provided is malformed or missing a valid identifier (e.g. /documents/undefined).'
                    : isAccessDenied
                    ? 'You do not have permission to view this document in this workspace.'
                    : 'The requested document does not exist or may have been deleted.')}
              </p>
            </div>
          </div>

          <div className="flex-center gap-3 mt-4">
            <button className="btn btn-primary flex-center gap-2" onClick={() => navigate('/documents')}>
              <ArrowLeft size={15} />
              <span>Return to Documents Repository</span>
            </button>
            {errorState === 'server_error' && (
              <button className="btn btn-secondary flex-center gap-2" onClick={loadData}>
                <RefreshCw size={15} />
                <span>Retry Connection</span>
              </button>
            )}
            {isInvalid && (
              <button className="btn btn-secondary" onClick={() => navigate('/dashboard')}>
                Go to Dashboard
              </button>
            )}
          </div>
        </div>
      </div>
    );
  }

  const docStatus = docRecord.processingStatus || docRecord.status || 'pending';
  const ragReady = docRecord.ragAvailable === true;
  const needsRetry = ['failed', 'partially_processed'].includes(docStatus) || (docStatus === 'completed' && !ragReady);
  const clauses = analysis?.clauses || [];

  return (
    <div className="page" style={{ paddingBottom: '2rem' }}>
      <div className="container">
        {/* Workspace Top Header */}
        <div className="workspace-split-header">
          <div>
            <button
              className="btn btn-ghost btn-xs flex-center gap-1 mb-2"
              onClick={() => navigate('/documents')}
            >
              <ArrowLeft size={13} />
              <span>Back to Documents Repository</span>
            </button>

            <div className="flex-center gap-2" style={{ flexWrap: 'wrap' }}>
              <h1 className="page-title" style={{ fontSize: '1.4rem', margin: 0 }}>
                {docRecord.title || docRecord.originalName}
              </h1>
              <span className="badge badge-neutral text-mono" style={{ fontSize: '11px', fontWeight: 700 }}>
                v{docRecord.version || 1}.0
              </span>
              <span
                className={`badge ${
                  ragReady
                    ? 'badge-success'
                    : docStatus === 'failed'
                    ? 'badge-danger'
                    : 'badge-warning'
                } text-mono`}
              >
                {docStatus === 'completed' && !ragReady ? 'RE-INDEX REQUIRED' : docStatus.replaceAll('_', ' ').toUpperCase()}
              </span>
            </div>

            {/* Document Metadata Strip */}
            <div className="flex-center gap-3 mt-2 text-xs text-mono muted" style={{ flexWrap: 'wrap' }}>
              <span className="flex-center gap-1">
                <Layers size={12} />
                <span>{docRecord.documentType ? docRecord.documentType.toUpperCase() : 'GENERAL AGREEMENT'}</span>
              </span>
              <span>·</span>
              <span>FORMAT: {docRecord.fileFormat?.toUpperCase() || 'DOCUMENT'}</span>
              {docRecord.fileSize && (
                <>
                  <span>·</span>
                  <span>{formatSize(docRecord.fileSize)}</span>
                </>
              )}
              {metadata?.pageCount && (
                <>
                  <span>·</span>
                  <span>
                    {metadata.pageCount} {metadata.pageCount === 1 ? 'PAGE' : 'PAGES'}
                    {metadata.pageCountIsEstimated ? ' (EST.)' : ''}
                  </span>
                </>
              )}
              {metadata?.detectedLanguage && (
                <>
                  <span>·</span>
                  <span className="flex-center gap-1">
                    <Globe size={11} />
                    <span>{metadata.detectedLanguage.toUpperCase()}</span>
                  </span>
                </>
              )}
            </div>
          </div>

          {/* Right Action Tools & Layout Controls */}
          <div className="flex-center gap-3" style={{ flexWrap: 'wrap' }}>
            {/* Split-pane mode switcher */}
            <div className="workspace-layout-controls" title="Adjust Workspace Split Ratio">
              <button
                className={`workspace-layout-btn ${splitMode === 'split-50' ? 'active' : ''}`}
                onClick={() => setAndStoreSplitMode('split-50')}
                title="50% Document / 50% Intelligence Findings"
              >
                <Columns size={12} />
                <span>50 / 50</span>
              </button>
              <button
                className={`workspace-layout-btn ${splitMode === 'split-40-60' ? 'active' : ''}`}
                onClick={() => setAndStoreSplitMode('split-40-60')}
                title="40% Document / 60% Intelligence Findings"
              >
                <span>40 / 60</span>
              </button>
              <button
                className={`workspace-layout-btn ${splitMode === 'split-60-40' ? 'active' : ''}`}
                onClick={() => setAndStoreSplitMode('split-60-40')}
 
 
                title="60% Document / 40% Intelligence Findings"
              >
                <span>60 / 40</span>
              </button>
              <button
                className={`workspace-layout-btn ${splitMode === 'focus-doc' ? 'active' : ''}`}
                onClick={() => setAndStoreSplitMode('focus-doc')}
                title="Focus Document Only (Collapse Intelligence)"
              >
                <span>Doc Only</span>
              </button>
              <button
                className={`workspace-layout-btn ${splitMode === 'focus-intel' ? 'active' : ''}`}
                onClick={() => setAndStoreSplitMode('focus-intel')}
                title="Focus Findings Only (Collapse Document)"
              >
                <span>Findings Only</span>
              </button>
            </div>

            <button
              className="btn btn-secondary btn-sm flex-center gap-2"
              onClick={() => setIsVersionModalOpen(true)}
              title="Inspect complete version history and upload revisions"
            >
              <History size={13} />
              <span>History ({versions.length || 1})</span>
            </button>

            <button
              className="btn btn-secondary btn-sm flex-center gap-2"
              onClick={() => {
                const other = versions.find((v) => v._id !== id);
                setCompareTargetId(other ? other._id : id);
                setIsCompareMode(true);
              }}
              title="Compare with another version or contract"
            >
              <GitBranch size={13} />
              <span>Compare</span>
            </button>

            <button
              className="btn btn-secondary btn-sm flex-center gap-2"
              onClick={loadData}
              title="Refresh telemetry and analysis records"
            >
              <RefreshCw size={13} />
              <span>Refresh</span>
            </button>

            <button
              className="btn btn-secondary btn-sm flex-center gap-2"
              onClick={() => navigate('/chat', { state: { documentId: id } })}
              disabled={!ragReady}
              title="Query contract with conversational RAG assistant"
            >
              <MessageSquare size={13} />
              <span>AI Chat</span>
            </button>

            <button
              className="btn btn-primary btn-sm flex-center gap-2"
              onClick={handleGeneratePDF}
              disabled={generatingReport || !analysis || ['pending', 'processing'].includes(docStatus)}
              title="Download executive audit report as PDF"
            >
              <Download size={13} />
              <span>{generatingReport ? 'Generating…' : 'Export PDF'}</span>
            </button>
          </div>
        </div>

        {isCompareMode ? (
          <DocumentCompareWorkspace
            baseDocumentId={id}
            targetDocumentId={compareTargetId || id}
            availableDocuments={versions.length > 1 ? versions : availableDocs}
            onClose={() => setIsCompareMode(false)}
            onSwitchDocuments={(_bId, tId) => {
              setCompareTargetId(tId);
            }}
          />
        ) : (
          <>
            <ProcessingTracker key={id} document={docRecord} metadata={metadata} analysis={analysis} risk={risk}
              retrying={isRetrying} connection={processingConnection}
              onRetry={needsRetry ? () => handleRetryPipeline() : undefined} />

            {/* Split-Pane Document Intelligence Grid */}
            <div className={`workspace-split-grid ${splitMode}`}>
              {/* Left Pane: Original Document Viewer */}
              {splitMode !== 'focus-intel' && (
                <DocumentViewerPane
                  document={docRecord}
                  metadata={metadata}
                  clauses={clauses}
                  activeEvidence={activeEvidence}
                  onClearEvidence={handleClearEvidence}
                  isCollapsed={false}
                  onToggleCollapse={() => setAndStoreSplitMode('focus-intel')}
                />
              )}

              {/* Right Pane: 7 Analysis Sections */}
              {splitMode !== 'focus-doc' && (
                <IntelligenceWorkspacePane
                  document={docRecord}
                  metadata={metadata}
                  analysis={analysis}
                  risk={risk}
                  activeEvidence={activeEvidence}
                  onSelectEvidence={handleSelectEvidence}
                  isCollapsed={false}
                  onToggleCollapse={() => setAndStoreSplitMode('focus-doc')}
                />
              )}
            </div>
          </>
        )}

        {/* Version History & Upload Modal */}
        <DocumentVersionModal
          isOpen={isVersionModalOpen}
          onClose={() => setIsVersionModalOpen(false)}
          currentDocId={id}
          currentDocName={docRecord.originalName}
          versions={versions}
          onSelectVersion={(verId) => {
            setIsVersionModalOpen(false);
            navigate(`/documents/${verId}`);
          }}
          onCompareVersions={(_bId, tId) => {
            setIsVersionModalOpen(false);
            setCompareTargetId(tId);
            setIsCompareMode(true);
          }}
          onVersionUploaded={(newDoc) => {
            setIsVersionModalOpen(false);
            loadVersions();
            if (newDoc?._id) navigate(`/documents/${newDoc._id}`);
          }}
        />
      </div>
    </div>
  );
}