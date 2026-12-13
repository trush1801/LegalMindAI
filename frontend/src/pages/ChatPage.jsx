import { useCallback, useEffect, useRef, useState } from 'react';
import { Link, useLocation, useSearchParams } from 'react-router-dom';
import {
  AlertCircle,
  BookOpen,
  Bot,
  FileText,
  MessageSquare,
  Plus,
  Send,
  User,
  X,
} from 'lucide-react';

import { analysisAPI, documentAPI } from '../services/api';
import Spinner from '../components/Spinner';
import '../styles/chat-admin.css';

const SUGGESTED_QUERIES = {
  judicial: ['What issues did the court decide?', 'What was the final disposition?'],
  legislative: ['Which entities are covered?', 'What duties and exceptions does the text describe?'],
  contract: ['What obligations does the document assign?', 'What conditions apply to termination?'],
  general: ['What is the purpose of this document?', 'What are its main provisions?'],
};

const VALIDATION_LABELS = {
  verified: 'Verified',
  partially_supported: 'Partially supported',
  insufficient_evidence: 'Insufficient evidence',
  unable_to_verify: 'Unable to verify',
  clarification_required: 'Clarification needed',
  unsupported: 'Outside document scope',
  unavailable: 'Evidence unavailable',
  provider_unavailable: 'AI service unavailable',
};

const CLAIM_LABELS = { interpretation: 'Interpretation', risk: 'Document-based risk' };

const AGENT_LABELS = {
  rag_agent: 'Document search', risk_agent: 'Risk analysis', summary_agent: 'Document summary', clause_agent: 'Clause analysis',
};
const DEFAULT_CONVERSATION = 'default';

function ClaimCitation({ citation, documentId }) {
  const reference = [
    citation.page_number ? `Page ${citation.page_number}` : null,
    citation.section_title,
  ].filter(Boolean).join(' · ') || (
    citation.chunk_index == null ? `Chunk ${citation.chunk_id}` : citation.chunk_id?.startsWith('stored:') ? 'Extracted passage' : `Passage ${citation.chunk_index + 1}`
  );
  return (
    <details className="citation-card">
      <summary className="citation-source">
        <BookOpen size={13} /> {reference}
      </summary>
      <blockquote className="citation-excerpt" lang={citation.source_language}>{citation.source_excerpt}</blockquote>
      <Link className="btn btn-secondary btn-xs mt-1" to={`/documents/${documentId}`}
        state={{ citation: {
          text: citation.source_excerpt || '',
          page: citation.page_number ?? null,
          section: citation.section_title || null,
          clauseId: citation.clause_id || citation.chunk_id || null,
          charStart: Number.isSafeInteger(citation.char_start) ? citation.char_start : null,
          charEnd: Number.isSafeInteger(citation.char_end) ? citation.char_end : null,
        } }}>
        View source
      </Link>
    </details>
  );
}

export default function ChatPage() {
  const location = useLocation();
  const [search, setSearch] = useSearchParams();
  const initialDocId = search.get('document') || location.state?.documentId || '';
  const initialConversationId = search.get('conversation') || DEFAULT_CONVERSATION;

  const [documents, setDocuments] = useState([]);
  const [selectedDocId, setSelectedDocId] = useState(initialDocId);
  const [loadingDocs, setLoadingDocs] = useState(true);
  const [loadingHistory, setLoadingHistory] = useState(false);
  const [conversationId, setConversationId] = useState(initialConversationId);
  const [conversations, setConversations] = useState([]);
  const [creatingConversation, setCreatingConversation] = useState(false);
  const generation = useRef(0);
  const documentsRef = useRef([]);
  const queryAbortRef = useRef(null);

  const getWelcomeMessage = useCallback((doc) => ({
    sender: 'ai',
    text: doc
      ? `Ask about the provisions, findings or deadlines in "${doc.title || doc.originalName}".`
      : 'Select a document to ask a question about its contents.',
    timestamp: new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }),
  }), []);

  const [messages, setMessages] = useState([getWelcomeMessage(null)]);
  const [inputQuestion, setInputQuestion] = useState('');
  const [responseLanguage, setResponseLanguage] = useState('auto');
  const [querying, setQuerying] = useState(false);
  const [error, setError] = useState('');

  const messagesEndRef = useRef(null);

  useEffect(() => {
    const fetchDocs = async () => {
      try {
        setLoadingDocs(true);
        const res = await documentAPI.list();
        const rawDocs =
          res?.data?.data?.documents ||
          res?.data?.documents ||
          (Array.isArray(res?.data?.data) ? res.data.data : null) ||
          (Array.isArray(res?.data) ? res.data : []);
        const safeList = Array.isArray(rawDocs) ? rawDocs : [];
        const docs = safeList.filter(
          (d) => ['completed', 'partially_processed'].includes(d.processingStatus || d.status)
        );
        setDocuments(docs);
        documentsRef.current = docs;
        if (docs.length > 0) {
          setSelectedDocId(prev => docs.some(doc => (doc._id || doc.id) === prev) ? prev : (docs[0]._id || docs[0].id));
        }
      } catch (err) {
        console.error('Failed to load documents for chat:', err);
      } finally {
        setLoadingDocs(false);
      }
    };

    fetchDocs();
  }, []);

  // Keep URL back/forward navigation synchronized with document/conversation selection
  useEffect(() => {
    const paramDoc = search.get('document') || '';
    const paramConv = search.get('conversation') || DEFAULT_CONVERSATION;
    if (paramDoc && paramDoc !== selectedDocId) {
      setSelectedDocId(paramDoc);
    }
    if (paramConv !== conversationId) {
      setConversationId(paramConv);
    }
  }, [search]); // eslint-disable-line react-hooks/exhaustive-deps

  // Synchronize persistent chat history when selected document or conversation changes (ERR-UI-001 & Issue K)
  useEffect(() => {
    if (!selectedDocId) {
      setConversations([]);
      setMessages([getWelcomeMessage(null)]);
      return;
    }

    const controller = new AbortController();
    let isSubscribed = true;

    const loadHistory = async () => {
      setLoadingHistory(true);
      setError('');
      try {
        const res = await documentAPI.getChatHistory(selectedDocId, conversationId, { signal: controller.signal });
        if (!isSubscribed) return;

        const convList = res.data?.data?.conversations;
        setConversations(Array.isArray(convList) && convList.length ? convList : [{ id: DEFAULT_CONVERSATION, title: 'Main conversation' }]);
        const rawMessages =
          res?.data?.data?.messages ||
          res?.data?.messages ||
          (Array.isArray(res?.data) ? res.data : []);

        if (Array.isArray(rawMessages) && rawMessages.length > 0) {
          const formatted = rawMessages.map((m, idx) => {
            const isUser = m.role === 'user';
            const ts = m.timestamp ? new Date(m.timestamp) : null;
            const timeStr = ts && !isNaN(ts.getTime())
              ? ts.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
              : new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });

            return {
              id: m._id || `msg_${idx}`,
              sender: isUser ? 'user' : 'ai',
              text: m.content || m.answer || m.text || '',
              intent: m.queryType || m.intent || null,
              path: m.routedPath || m.path || null,
              validationStatus: m.validationStatus,
              executionStatus: m.executionStatus,
              agentsUsed: m.agentsUsed || [],
              limitations: m.limitations || [],
              answerItems: m.answerItems || [],
              partialNotice: m.partialNotice,
              disclaimer: m.disclaimer,
              citations: m.citations || [],
              timestamp: timeStr,
            };
          });
          setMessages(formatted);
        } else {
          const doc = documentsRef.current.find((d) => (d._id || d.id) === selectedDocId);
          setMessages([getWelcomeMessage(doc)]);
        }
      } catch (err) {
        if (!isSubscribed || err?.raw?.name === 'CanceledError' || err?.raw?.code === 'ERR_CANCELED') return;
        if (err.status === 404 && conversationId !== DEFAULT_CONVERSATION) {
          setError('Selected conversation is no longer available. Switched to main conversation.');
          setConversationId(DEFAULT_CONVERSATION);
          setSearch({ document: selectedDocId, conversation: DEFAULT_CONVERSATION }, { replace: true });
          return;
        }
        setError(err.message || 'Conversation history could not be loaded.');
        const doc = documentsRef.current.find((d) => (d._id || d.id) === selectedDocId);
        setMessages([getWelcomeMessage(doc)]);
      } finally {
        if (isSubscribed) {
          setLoadingHistory(false);
        }
      }
    };

    loadHistory();

    return () => {
      isSubscribed = false;
      controller.abort();
    };
  }, [selectedDocId, conversationId, getWelcomeMessage, setSearch]);

  useEffect(() => {
    messagesEndRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [messages, querying, loadingHistory]);

  const switchConversation = (documentId, selected = DEFAULT_CONVERSATION) => {
    if (queryAbortRef.current) {
      queryAbortRef.current.abort();
      queryAbortRef.current = null;
    }
    generation.current += 1;
    setSelectedDocId(documentId);
    setConversationId(selected);
    setMessages([]);
    setQuerying(false);
    setError('');
    if (documentId !== selectedDocId) {
      setConversations([]);
    }
    setSearch({ document: documentId, conversation: selected });
  };

  const createConversation = async () => {
    if (!selectedDocId || creatingConversation) return;
    const startedFor = generation.current;
    setCreatingConversation(true);
    try {
      const response = await documentAPI.createConversation(selectedDocId, `Conversation ${conversations.length + 1}`);
      if (startedFor === generation.current) {
        const created = response.data.data;
        setConversations((prev) => (prev.some((c) => c.id === created.id) ? prev : [...prev, { id: created.id, title: created.title }]));
        switchConversation(selectedDocId, created.id);
      }
    } catch {
      if (startedFor === generation.current) setError('The conversation could not be created.');
    } finally {
      setCreatingConversation(false);
    }
  };

  const handleCancelQuery = () => {
    if (queryAbortRef.current) {
      queryAbortRef.current.abort();
      queryAbortRef.current = null;
      generation.current += 1;
      setQuerying(false);
    }
  };

  const handleSend = async (e, customText = null) => {
    if (e && e.preventDefault) e.preventDefault();
    const queryText = (customText || inputQuestion).trim();
    if (!queryText || querying || loadingHistory) return;

    if (!selectedDocId) {
      setError('Please select a completed contract to query.');
      return;
    }

    if (queryAbortRef.current) queryAbortRef.current.abort();
    const controller = new AbortController();
    queryAbortRef.current = controller;

    setInputQuestion('');
    setError('');

    const userMsg = {
      sender: 'user',
      text: queryText,
      timestamp: new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }),
    };

    setMessages((prev) => [...prev, userMsg]);
    setQuerying(true);

    const startedFor = generation.current;
    try {
      const res = await analysisAPI.query(
        selectedDocId,
        queryText,
        {
          conversationId,
          ...(responseLanguage !== 'auto' ? { language: responseLanguage } : {}),
        },
        { signal: controller.signal }
      );
      if (startedFor !== generation.current) return;
      const data = res.data?.data || res.data || {};

      const answerText = data.answer || data.response || data.text || 'No conclusive answer retrieved.';
      const intent = data.queryType || data.intent || 'GENERAL';
      const path = data.routedPath || data.path || 'RAG';

      const aiMsg = {
        sender: 'ai',
        text: answerText,
        intent,
        path,
        validationStatus: data.validationStatus,
        executionStatus: data.executionStatus,
        agentsUsed: data.agentsUsed || [],
        limitations: data.limitations || [],
        answerItems: data.answerItems || [],
        citations: data.citations || [],
        partialNotice: data.partialNotice,
        disclaimer: data.disclaimer,
        timestamp: new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }),
      };

      setMessages((prev) => [...prev, aiMsg]);
      // Keep sidebar conversation list synchronized after new messages
      documentAPI.getChatHistory(selectedDocId, conversationId)
        .then((histRes) => {
          if (startedFor === generation.current && Array.isArray(histRes?.data?.data?.conversations)) {
            setConversations(histRes.data.data.conversations);
          }
        })
        .catch(() => {});
    } catch (err) {
      if (startedFor !== generation.current || err?.raw?.name === 'CanceledError' || err?.raw?.code === 'ERR_CANCELED') return;
      setError(err.message || 'Failed to retrieve analysis from AI Service');
      setMessages((prev) => [
        ...prev,
        {
          sender: 'ai',
          text: `Query could not be completed: ${err.message || 'AI service unavailable.'}`,
          isError: true,
          timestamp: new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }),
        },
      ]);
    } finally {
      if (queryAbortRef.current === controller) queryAbortRef.current = null;
      if (startedFor === generation.current) setQuerying(false);
    }
  };

  const selectedDoc = documents.find((d) => (d._id || d.id) === selectedDocId);
  const family = selectedDoc?.classification?.family;
  const suggestedQueries = SUGGESTED_QUERIES[family]
    || SUGGESTED_QUERIES[selectedDoc?.classification?.contractAnalysis === true ? 'contract' : 'general'];

  return (
    <div className="page">
      <div className="container">
        {/* Page Header */}
        <div className="page-header">
          <div>
            <h1 className="page-title">Legal Analysis &amp; Research Assistant</h1>
            <p className="page-subtitle">
              Ask questions about your documents and follow citations to the original text.
            </p>
          </div>
        </div>

        <div className="chat-layout">
          {/* Left Sidebar: Document Selection */}
          <div className="chat-sidebar">
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: '0.25rem' }}>
              <h3 style={{ margin: 0, fontSize: '0.9rem', fontWeight: 700, textTransform: 'uppercase', letterSpacing: '0.04em' }}>
                Documents
              </h3>
              <span className="badge badge-neutral">{documents.length}</span>
            </div>

            {loadingDocs ? (
              <Spinner label="Loading documents…" />
            ) : documents.length === 0 ? (
              <div className="alert alert-info text-xs">
                No processed documents found.
              </div>
            ) : (
              <div style={{ display: 'grid', gap: '0.4rem' }}>
                {documents.map((doc) => {
                  const docId = doc._id || doc.id;
                  const isSelected = docId === selectedDocId;

                  return (
                    <div
                      key={docId}
                      className={`chat-doc-item ${isSelected ? 'active' : ''}`}
                      onClick={() => { if (docId !== selectedDocId) switchConversation(docId); }}
                    >
                      <div style={{ fontWeight: 600, fontSize: 'var(--text-sm)', color: 'var(--color-text)' }}>
                        {doc.title || doc.originalName}
                      </div>
                      <div className="flex-center" style={{ justifyContent: 'space-between' }}>
                        <span className="badge badge-neutral" style={{ fontSize: '10px' }}>
                          {doc.documentType || 'General'}
                        </span>
                        <span className="text-xs text-mono muted">
                          {doc.ragAvailable ? 'Indexed' : 'Retrieval unavailable'}
                        </span>
                      </div>
                    </div>
                  );
                })}
              </div>
            )}

            {selectedDoc && (
              <div style={{ marginTop: '0.85rem', paddingTop: '0.85rem', borderTop: '1px solid var(--color-border)' }}>
                <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: '0.4rem' }}>
                  <span className="form-hint" style={{ margin: 0, textTransform: 'uppercase', fontWeight: 700 }}>
                    Conversations ({conversations.length})
                  </span>
                  <button
                    type="button"
                    className="btn btn-secondary btn-xs flex-center gap-1"
                    disabled={creatingConversation}
                    onClick={createConversation}
                    title="Start a new conversation for this document"
                  >
                    <Plus size={12} />
                    <span>New</span>
                  </button>
                </div>
                <div style={{ display: 'grid', gap: '0.3rem', maxHeight: '180px', overflowY: 'auto' }}>
                  {conversations.map((conv) => {
                    const isActive = conv.id === conversationId;
                    return (
                      <button
                        key={conv.id}
                        type="button"
                        className={`chat-doc-item ${isActive ? 'active' : ''}`}
                        style={{ textAlign: 'left', width: '100%', padding: '0.45rem 0.6rem', display: 'flex', alignItems: 'center', gap: '0.45rem' }}
                        onClick={() => { if (!isActive) switchConversation(selectedDocId, conv.id); }}
                      >
                        <MessageSquare size={13} />
                        <span style={{ fontSize: 'var(--text-xs)', fontWeight: isActive ? 600 : 500, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                          {conv.title || 'Main conversation'}
                        </span>
                      </button>
                    );
                  })}
                </div>
                <div className="text-xs text-mono muted mt-2">
                  Active: {conversations.find((c) => c.id === conversationId)?.title || 'Main conversation'}
                </div>
              </div>
            )}
          </div>

          {/* Right Main Chat Window */}
          <div className="chat-window">
            {/* Header */}
            <div className="chat-header">
              <div className="flex-center gap-2">
                <FileText size={16} color="var(--color-text)" />
                <span style={{ fontWeight: 600, fontSize: 'var(--text-sm)' }}>
                  {selectedDoc
                    ? `Contract Analysis Context: ${selectedDoc.title || selectedDoc.originalName}`
                    : 'Select a document to begin inquiry'}
                </span>
              </div>
              <button className="btn btn-secondary btn-sm" type="button" disabled={!selectedDocId || creatingConversation}
                onClick={createConversation}>New conversation</button>
            </div>

            {/* Conversation Messages */}
            <div className="chat-messages">
              {loadingHistory ? (
                <div style={{ display: 'grid', placeItems: 'center', height: '100%', minHeight: '200px' }}>
                  <Spinner label="Loading conversation history…" />
                </div>
              ) : (
                <>
                  {messages.map((msg, idx) => (
                    <div key={idx} className={`chat-message ${msg.sender}`}>
                      <div className={`chat-avatar ${msg.sender === 'user' ? 'user-avatar-icon' : 'ai-avatar-icon'}`}>
                        {msg.sender === 'user' ? <User size={15} /> : <Bot size={15} />}
                      </div>

                      <div className="chat-bubble">
                        {msg.sender === 'ai' && (msg.intent || msg.validationStatus) && (
                          <div className="rag-meta-strip">
                            {(msg.agentsUsed || []).map((agent) => <span className="badge badge-neutral" key={agent}>{AGENT_LABELS[agent]}</span>)}
                            {(msg.validationStatus || msg.executionStatus) && (
                              <span className={`badge ${msg.validationStatus === 'verified' ? 'badge-success' : ''}`}>
                                {VALIDATION_LABELS[msg.executionStatus] || VALIDATION_LABELS[msg.validationStatus]}
                              </span>
                            )}
                          </div>
                        )}

                        {msg.answerItems?.length ? (
                          <>
                            {msg.answerItems.map((claim) => (
                              <div key={claim.claim_id} style={{ marginBottom: '0.85rem' }}>
                                <div style={{ whiteSpace: 'pre-line' }}>
                                  {CLAIM_LABELS[claim.kind] && <strong>{CLAIM_LABELS[claim.kind]}. </strong>}
                                  {claim.text}
                                </div>
                                {msg.citations.filter((citation) => citation.claim_id === claim.claim_id)
                                  .map((citation) => <ClaimCitation key={citation.citation_id} citation={citation} documentId={selectedDocId} />)}
                              </div>
                            ))}
                            {msg.partialNotice && <p>{msg.partialNotice}</p>}
                          </>
                        ) : <div style={{ whiteSpace: 'pre-line' }}>{msg.text}</div>}

                        {!!msg.limitations?.length && <ul className="text-xs muted">
                          {msg.limitations.map((item) => <li key={item}>{item}</li>)}
                        </ul>}
                        {msg.disclaimer && <div className="text-xs muted">{msg.disclaimer}</div>}

                        <div className="text-xs text-mono muted" style={{ textAlign: 'right', marginTop: '0.4rem', fontSize: '10px' }}>
                          {msg.timestamp}
                        </div>
                      </div>
                    </div>
                  ))}

                  {querying && (
                    <div className="chat-message ai">
                      <div className="chat-avatar ai-avatar-icon">
                        <Bot size={15} />
                      </div>
                      <div className="chat-bubble flex-center gap-2">
                        <Spinner label="" />
                        <span className="text-sm muted">
                          Checking the question against the document…
                        </span>
                      </div>
                    </div>
                  )}

                  {/* Suggested Questions */}
                  {messages.length === 1 && selectedDoc && !querying && (
                    <div style={{ marginTop: 'auto', paddingTop: '1rem' }}>
                      <div className="form-hint" style={{ marginBottom: '0.5rem' }}>Suggested Questions:</div>
                      <div style={{ display: 'flex', flexWrap: 'wrap', gap: '0.4rem' }}>
                        {suggestedQueries.map((sq) => (
                          <button
                            key={sq}
                            type="button"
                            className="btn btn-secondary btn-sm"
                            onClick={() => handleSend(null, sq)}
                          >
                            {sq}
                          </button>
                        ))}
                      </div>
                    </div>
                  )}
                </>
              )}

              <div ref={messagesEndRef} />
            </div>

            {/* Input Composer */}
            <div className="chat-input-area">
              {error && (
                <div className="alert alert-error mb-2">
                  <AlertCircle size={14} />
                  <span>{error}</span>
                </div>
              )}

              <form onSubmit={handleSend} className="chat-input-wrapper">
                <select
                  aria-label="Response language"
                  className="input-select"
                  style={{ width: 'auto', minWidth: '115px', fontSize: 'var(--text-xs)' }}
                  value={responseLanguage}
                  onChange={(e) => setResponseLanguage(e.target.value)}
                  disabled={querying}
                  title="Select response language"
                >
                  <option value="auto">Auto-detect</option>
                  <option value="en">English</option>
                  <option value="hi">Hindi (हिन्दी)</option>
                  <option value="gu">Gujarati (ગુજરાતી)</option>
                </select>
                <input
                  className="form-input"
                  style={{ flex: 1 }}
                  placeholder={
                    selectedDoc
                      ? `Ask a specific question regarding "${selectedDoc.title || selectedDoc.originalName}"…`
                      : 'Select a document from the left sidebar…'
                  }
                  value={inputQuestion}
                  onChange={(e) => setInputQuestion(e.target.value)}
                  disabled={querying || !selectedDocId}
                />
                {querying ? (
                  <button
                    type="button"
                    className="btn btn-secondary flex-center gap-2"
                    onClick={handleCancelQuery}
                  >
                    <X size={15} />
                    <span>Cancel</span>
                  </button>
                ) : (
                  <button
                    type="submit"
                    className="btn btn-primary flex-center gap-2"
                    disabled={!inputQuestion.trim() || !selectedDocId}
                  >
                    <Send size={15} />
                    <span>Ask AI</span>
                  </button>
                )}
              </form>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}