// ============================================================
// Document Controller
// Upload | List | Get | Delete | Types
// ============================================================
const fs = require('fs');
const { snapshot } = require('../services/processingProgress');
const path = require('path');
const config = require('../config/env');
const { DocumentMetadata, ProcessingJob } = require('../models');
const { enqueueProcessingJob } = require('../services/processingJob.service');
const {
  resolveMaxUploadSizeMB,
  cleanupTempFile,
} = require('../middleware/upload.middleware');
const {
  validateDocumentType,
  isPathInsideDirectory,
  renderDocumentPage,
  createDocumentRecord,
  sendToAIService,
  retryDocumentProcessing,
  getUserDocuments,
  getDocumentById,
  deleteDocument,
  getDocumentTypes,
  getAllDocuments,
  askDocumentQuestion,
  createDocumentVersionRecord,
  getDocumentVersions,
  compareDocuments,
  getDocumentObligations,
  getDocumentReminders,
  createDocumentReminder,
  updateDocumentReminder,
  deleteDocumentReminder,
  getReminderCalendarIcs,
  getAllUserReminders,
  getUserActivityFeed,
  getUpcomingUserObligations,
} = require('../services/document.service');

// ── POST /api/documents/upload ────────────────────────────
const uploadDocument = async (req, res) => {
  try {
    const { documentType, documentSubtype } = req.body;

    // 1. Validate document type
    const typeValidation = validateDocumentType(documentType, documentSubtype);
    if (!typeValidation.valid) {
      cleanupTempFile(req.file?.path);
      return res.status(400).json({
        success: false,
        error: {
          code:    'INVALID_DOCUMENT_TYPE',
          message: typeValidation.message,
        },
      });
    }

    // 2. Create document record in MongoDB
    const document = await createDocumentRecord(
      req.user._id,
      req.file,
      typeValidation.type,
      typeValidation.subtype
    );

    // 3. Enqueue durable persistent processing job in MongoDB
    const { job } = await enqueueProcessingJob(document);

    // 4. Respond promptly with documentId + jobId
    const docIdStr = document._id.toString();
    res.status(201).json({
      success: true,
      message: 'Document uploaded successfully. Processing job queued.',
      documentId: docIdStr,
      jobId:      job.jobId,
      id: docIdStr,
      _id: docIdStr,
      data: {
        documentId: docIdStr,
        jobId:      job.jobId,
        id:         docIdStr,
        _id:        docIdStr,
        document: {
          _id:              docIdStr,
          id:               docIdStr,
          documentId:       docIdStr,
          activeJobId:      job.jobId,
          originalName:     document.originalName,
          fileFormat:       document.fileFormat,
          fileSize:         document.fileSize,
          documentType:     document.documentType,
          documentSubtype:  document.documentSubtype,
          processingStatus: document.processingStatus,
          processingStage:  document.processingStage,
          processingProgress: document.processingProgress,
          createdAt:        document.createdAt,
        },
      },
    });

  } catch (error) {
    cleanupTempFile(req.file?.path);
    console.error('Upload document error:', error);
    res.status(500).json({
      success: false,
      error: {
        code:    'UPLOAD_FAILED',
        message: 'Document upload failed. Please try again.',
      },
    });
  }
};

// ── GET /api/documents ────────────────────────────────────
const listDocuments = async (req, res) => {
  try {
    const result = await getUserDocuments(req.user._id, req.query);

    res.status(200).json({
      success: true,
      data:    result,
    });

  } catch (error) {
    console.error('List documents error:', error);
    res.status(500).json({
      success: false,
      error: {
        code:    'LIST_FAILED',
        message: 'Failed to retrieve documents.',
      },
    });
  }
};

// ── GET /api/documents/:id ────────────────────────────────
const getDocument = async (req, res) => {
  try {
    const result = await getDocumentById(
      req.params.id,
      req.user._id,
      req.user.role
    );

    if (!result.found) {
      return res.status(404).json({
        success: false,
        error: { code: 'NOT_FOUND', message: 'Document not found.' },
      });
    }

    if (!result.authorized) {
      return res.status(403).json({
        success: false,
        error: { code: 'FORBIDDEN', message: 'Access denied.' },
      });
    }

    res.status(200).json({
      success: true,
      data:    { document: result.document },
    });

  } catch (error) {
    if (error.name === 'CastError') {
      return res.status(400).json({
        success: false,
        error: { code: 'INVALID_ID', message: 'Invalid document ID.' },
      });
    }
    console.error('Get document error:', error);
    res.status(500).json({
      success: false,
      error: { code: 'GET_FAILED', message: 'Failed to retrieve document.' },
    });
  }
};

// ── GET /api/documents/:id/status ─────────────────────────
const getDocumentStatus = async (req, res) => {
  try {
    // req.document is already fetched & ownership-verified by requireDocumentOwnership middleware
    const document = req.document;
    const job = document.activeJobId
      ? await ProcessingJob.findOne({ jobId: document.activeJobId }).lean().catch(() => null)
      : null;

    res.status(200).json({ success: true, data: snapshot(document, job) });

  } catch (error) {
    res.status(500).json({
      success: false,
      error: { code: 'STATUS_FAILED', message: 'Failed to get document status.' },
    });
  }
};

// ── POST /api/documents/:id/retry ─────────────────────────
const retryDocument = async (req, res) => {
  try {
    const languageOverride = req.body?.languageOverride;
    if (languageOverride !== undefined && ![null, 'en', 'hi', 'gu'].includes(languageOverride)) {
      return res.status(400).json({ success: false, error: { code: 'INVALID_LANGUAGE', message: 'Unsupported document language.' } });
    }
    const result = await retryDocumentProcessing(
      req.params.id,
      req.user._id,
      req.user.role,
      { languageOverride }
    );

    if (!result.found) {
      return res.status(404).json({
        success: false,
        error: { code: 'NOT_FOUND', message: result.error || 'Document not found.' },
      });
    }

    if (!result.authorized) {
      return res.status(403).json({
        success: false,
        error: { code: 'FORBIDDEN', message: result.error || 'Access denied.' },
      });
    }

    if (result.error) {
      return res.status(400).json({
        success: false,
        error: { code: 'RETRY_REJECTED', message: result.error },
      });
    }

    res.status(200).json({
      success: true,
      message: 'Document analysis pipeline restarted successfully.',
      data: {
        documentId:         result.document._id,
        jobId:              result.jobId || null,
        processingStatus:   result.document.processingStatus,
        processingStage:    result.document.processingStage,
        processingProgress: result.document.processingProgress,
        retryCount:         result.document.retryCount,
        lastRetriedAt:      result.document.lastRetriedAt,
      },
    });

  } catch (error) {
    console.error('Retry document error:', error);
    res.status(500).json({
      success: false,
      error: { code: 'RETRY_FAILED', message: 'Failed to restart document analysis pipeline.' },
    });
  }
};

// ── DELETE /api/documents/:id ─────────────────────────────
const removeDocument = async (req, res) => {
  try {
    const result = await deleteDocument(
      req.params.id,
      req.user._id,
      req.user.role
    );

    if (!result.found) {
      return res.status(404).json({
        success: false,
        error: { code: 'NOT_FOUND', message: 'Document not found.' },
      });
    }

    if (!result.authorized) {
      return res.status(403).json({
        success: false,
        error: { code: 'FORBIDDEN', message: 'Access denied.' },
      });
    }

    if (result.error) {
      return res.status(409).json({ success: false, message: result.error });
    }
    res.status(200).json({
      success: true,
      message: 'Document deleted successfully.',
    });

  } catch (error) {
    res.status(error.status || 500).json({
      success: false,
      error: { code: 'DELETE_FAILED', message: error.status ? error.message : 'Failed to delete document.' },
    });
  }
};

// ── GET /api/documents/types ──────────────────────────────
const listDocumentTypes = async (req, res) => {
  const maxUploadSizeMB = await resolveMaxUploadSizeMB();
  res.status(200).json({
    success: true,
    data: {
      documentTypes: getDocumentTypes(),
      maxUploadSizeMB,
    },
  });
};

// ── GET /api/admin/documents (admin only) ─────────────────
const adminListDocuments = async (req, res) => {
  try {
    const result = await getAllDocuments(req.query);
    res.status(200).json({
      success: true,
      data:    result,
    });
  } catch (error) {
    console.error('Admin list documents error:', error);
    res.status(500).json({
      success: false,
      error: { code: 'LIST_FAILED', message: 'Failed to retrieve documents.' },
    });
  }
};
/**
 * POST /api/documents/:id/chat
/**
 * Part 12 — Ask a question about a document (Agentic RAG)
 */
const chatWithDocument = async (req, res, next) => {
  try {
    const documentId = req.params.id;
    const userId = req.user._id;
    const question = req.body.query || req.body.question;
    const queryText = typeof question === 'string' ? question.trim() : '';

    if (queryText.length < 2 || queryText.length > 4000) {
      return res.status(400).json({
        success: false,
        error: 'INVALID_QUESTION',
        message: 'Please provide a question between 2 and 4000 characters.',
      });
    }

    const outcome = await askDocumentQuestion(
      documentId,
      userId,
      queryText,
      req.user.role,
      { conversationId: req.body.conversationId, language: req.body.language, savedLanguage: req.user.preferredLanguage, party: req.body.party }
    );

    if (outcome && outcome.found === false) {
      return res.status(404).json({
        success: false,
        error: 'DOCUMENT_NOT_FOUND',
        message: 'Document not found',
      });
    }

    if (outcome && outcome.authorized === false) {
      return res.status(403).json({
        success: false,
        error: 'FORBIDDEN',
        message: 'You do not own this document',
      });
    }

    if (outcome && outcome.ready === false) {
      return res.status(409).json({
        success: false,
        error: 'DOCUMENT_NOT_READY',
        message: outcome.message,
      });
    }

    return res.status(200).json({
      success: true,
      data: outcome.result || outcome,
    });
  } catch (error) {
    if (error.status || error.statusCode) {
      return res.status(error.status || error.statusCode).json({
        success: false,
        error: error.code || 'CHAT_ERROR',
        message: error.message || 'Chat error',
      });
    }
    next(error);
  }
};
// Add to backend/node-server/src/controllers/document.controller.js

const ChatHistory = require('../models/ChatHistory.model');
const { visibleChatMessages } = require('../services/chatValidation');
const { DEFAULT_CONVERSATION, CONVERSATION_ID, messagesForConversation,
  selectedConversation, listConversations, newConversation } = require('../services/chatContext');

const getChatHistory = async (req, res, next) => {
  try {
    if (req.document?.isDeleted || req.document?.deletionPending) {
      return res.status(404).json({ success: false, message: 'Document not found.' });
    }
    const { id } = req.params;
    const chat = await ChatHistory.findOne({ documentId: id, userId: req.user._id });
    const conversationId = req.query.conversationId ?? DEFAULT_CONVERSATION;
    if (typeof conversationId !== 'string' || !CONVERSATION_ID.test(conversationId)) {
      return res.status(400).json({ success: false, message: 'Invalid conversation.' });
    }
    if (!selectedConversation(chat, conversationId)) {
      return res.status(404).json({ success: false, message: 'Conversation not found.' });
    }
    const messages = visibleChatMessages(messagesForConversation(chat?.messages, conversationId), id);
    res.json({
      success: true,
      data: {
        messages,
        totalMessages: messages.length,
        conversationId,
        conversations: listConversations(chat),
      },
    });
  } catch (err) {
    next(err);
  }
};

const createChatConversation = async (req, res, next) => {
  try {
    if (req.document?.isDeleted || req.document?.deletionPending) {
      return res.status(404).json({ success: false, message: 'Document not found.' });
    }
    const scope = { documentId: req.params.id, userId: req.user._id };
    const conversation = newConversation(req.body?.title);
    try {
      await ChatHistory.updateOne(scope, { $push: { conversations: conversation } }, { upsert: true });
    } catch (error) {
      if (error.code !== 11000) throw error;
      await ChatHistory.updateOne(scope, { $push: { conversations: conversation } });
    }
    res.status(201).json({ success: true, data: conversation });
  } catch (error) {
    next(error);
  }
};


const streamDocumentFile = async (req, res) => {
  try {
    const document = req.document;
    if (!document) {
      return res.status(404).json({
        success: false,
        error: { code: 'NOT_FOUND', message: 'Document not found.' },
      });
    }

    let targetPath = document.filePath;
    if (targetPath && !path.isAbsolute(targetPath)) {
      targetPath = path.resolve(config.PROJECT_ROOT, targetPath);
    }

    if (targetPath && isPathInsideDirectory(config.STORAGE_DIR, targetPath) && fs.existsSync(targetPath)) {
      res.setHeader('Content-Type', document.mimeType || 'application/octet-stream');
      res.setHeader('Content-Disposition', `inline; filename="${encodeURIComponent(document.originalName)}"`);
      return fs.createReadStream(targetPath).pipe(res);
    }

    // Fallback: check if metadata has extractedText
    const metadata = await DocumentMetadata.findOne({ documentId: document._id });
    if (metadata && metadata.extractedText) {
      res.setHeader('Content-Type', 'text/plain; charset=utf-8');
      res.setHeader('Content-Disposition', `inline; filename="${encodeURIComponent(document.originalName)}.txt"`);
      return res.send(metadata.extractedText);
    }

    return res.status(404).json({
      success: false,
      error: { code: 'FILE_NOT_FOUND', message: 'Original file not found on disk or storage.' },
    });
  } catch (error) {
    console.error('Stream document file error:', error);
    res.status(500).json({
      success: false,
      error: { code: 'STREAM_FAILED', message: 'Failed to stream document file.' },
    });
  }
};

const streamDocumentPage = async (req, res) => {
  const page = Number(req.params.page);
  if (!Number.isSafeInteger(page) || page < 1) return res.sendStatus(400);
  try {
    const image = await renderDocumentPage(req.document, page);
    const rev = req.document?.documentRevision || `v${req.document?.version || 1}`;
    const etag = `"${req.document._id}-${String(rev).replace(/[^a-zA-Z0-9._-]/g, '')}-p${page}"`;
    return res
      .set('Cache-Control', 'private, max-age=3600')
      .set('ETag', etag)
      .type('png')
      .send(image);
  } catch (error) {
    const code = error.response?.status || error.status;
    if (code === 400) return res.sendStatus(400);
    if (code === 403) return res.sendStatus(403);
    if (code === 404) return res.sendStatus(404);
    return res.sendStatus(503);
  }
};

// ── POST /api/documents/:id/versions ───────────────────────
const uploadDocumentVersion = async (req, res) => {
  try {
    const parentDocumentId = req.params.id;
    const { versionComment, documentSubtype } = req.body;

    if (!req.file) {
      return res.status(400).json({
        success: false,
        error: { code: 'FILE_REQUIRED', message: 'Revision document file is required.' },
      });
    }

    const { newVersionDoc, rootDoc } = await createDocumentVersionRecord(
      parentDocumentId,
      req.user._id,
      req.file,
      versionComment,
      documentSubtype
    );

    // Enqueue durable background revision processing job
    const { job } = await enqueueProcessingJob(newVersionDoc);

    const vDocIdStr = newVersionDoc._id.toString();
    res.status(201).json({
      success: true,
      message: `Version ${newVersionDoc.version} uploaded successfully. Processing job queued.`,
      documentId: vDocIdStr,
      jobId:      job.jobId,
      id: vDocIdStr,
      _id: vDocIdStr,
      data: {
        documentId:     vDocIdStr,
        jobId:          job.jobId,
        id:             vDocIdStr,
        _id:            vDocIdStr,
        document:       newVersionDoc,
        rootDocumentId: rootDoc.parentDocumentId || rootDoc._id,
      },
    });
  } catch (error) {
    cleanupTempFile(req.file?.path);
    console.error('Upload document version error:', error);
    res.status(error.status || 500).json({
      success: false,
      error: {
        code: error.code || 'VERSION_UPLOAD_FAILED',
        message: error.message || 'Failed to upload document version.',
      },
    });
  }
};

// ── GET /api/documents/:id/versions ────────────────────────
const listDocumentVersions = async (req, res) => {
  try {
    const result = await getDocumentVersions(
      req.params.id,
      req.user._id,
      req.user.role
    );

    if (!result.found) {
      return res.status(404).json({
        success: false,
        error: { code: 'NOT_FOUND', message: 'Document not found.' },
      });
    }

    if (!result.authorized) {
      return res.status(403).json({
        success: false,
        error: { code: 'FORBIDDEN', message: 'Not authorized to access version history.' },
      });
    }

    res.status(200).json({
      success: true,
      data: result,
    });
  } catch (error) {
    console.error('List document versions error:', error);
    res.status(500).json({
      success: false,
      error: { code: 'VERSIONS_FETCH_FAILED', message: 'Failed to retrieve version history.' },
    });
  }
};

// ── GET /api/documents/:baseId/compare/:targetId ───────────
const compareDocumentsHandler = async (req, res) => {
  try {
    const { baseId, targetId } = req.params;

    const result = await compareDocuments(
      baseId,
      targetId,
      req.user._id,
      req.user.role
    );

    if (!result.found) {
      return res.status(404).json({
        success: false,
        error: { code: 'NOT_FOUND', message: `Document ${result.missingId} not found.` },
      });
    }

    if (!result.authorized) {
      return res.status(403).json({
        success: false,
        error: { code: 'FORBIDDEN', message: 'Not authorized to compare these documents.' },
      });
    }

    res.status(200).json({
      success: true,
      data: result,
    });
  } catch (error) {
    console.error('Compare documents error:', error);
    res.status(500).json({
      success: false,
      error: { code: 'COMPARE_FAILED', message: 'Failed to compare documents.' },
    });
  }
};

// ── GET /api/documents/:id/obligations ───────────────────────
const getDocumentObligationsHandler = async (req, res) => {
  try {
    const result = await getDocumentObligations(req.params.id, req.user._id, req.user.role);
    if (!result.found) {
      return res.status(404).json({
        success: false,
        error: { code: 'NOT_FOUND', message: 'Document not found.' },
      });
    }
    if (!result.authorized) {
      return res.status(403).json({
        success: false,
        error: { code: 'FORBIDDEN', message: 'Access denied.' },
      });
    }
    res.status(200).json({
      success: true,
      data: result.data,
    });
  } catch (error) {
    console.error('Get document obligations error:', error);
    res.status(500).json({
      success: false,
      error: { code: 'OBLIGATIONS_FAILED', message: 'Failed to extract contract obligations.' },
    });
  }
};

// ── GET /api/documents/:id/reminders ─────────────────────────
const listDocumentRemindersHandler = async (req, res) => {
  try {
    const result = await getDocumentReminders(req.params.id, req.user._id, req.user.role);
    if (!result.found) {
      return res.status(404).json({
        success: false,
        error: { code: 'NOT_FOUND', message: 'Document not found.' },
      });
    }
    if (!result.authorized) {
      return res.status(403).json({
        success: false,
        error: { code: 'FORBIDDEN', message: 'Access denied.' },
      });
    }
    res.status(200).json({
      success: true,
      data: result.reminders,
    });
  } catch (error) {
    console.error('List reminders error:', error);
    res.status(500).json({
      success: false,
      error: { code: 'REMINDERS_FAILED', message: 'Failed to retrieve reminders.' },
    });
  }
};

// ── POST /api/documents/:id/reminders ────────────────────────
const createDocumentReminderHandler = async (req, res) => {
  try {
    const result = await createDocumentReminder(
      req.params.id,
      req.user._id,
      req.user.tenantId,
      req.body
    );
    if (!result.found) {
      return res.status(404).json({
        success: false,
        error: { code: 'NOT_FOUND', message: 'Document not found.' },
      });
    }
    if (result.error) {
      return res.status(400).json({
        success: false,
        error: { code: 'BAD_REQUEST', message: result.error },
      });
    }
    res.status(201).json({
      success: true,
      data: result.reminder,
    });
  } catch (error) {
    console.error('Create reminder error:', error);
    res.status(500).json({
      success: false,
      error: { code: 'CREATE_REMINDER_FAILED', message: 'Failed to schedule contract reminder.' },
    });
  }
};

// ── PATCH /api/documents/:id/reminders/:reminderId ───────────
const updateDocumentReminderHandler = async (req, res) => {
  try {
    const result = await updateDocumentReminder(
      req.params.id,
      req.params.reminderId,
      req.user._id,
      req.user.role,
      req.body
    );
    if (!result.found) {
      return res.status(404).json({
        success: false,
        error: { code: 'NOT_FOUND', message: 'Reminder or document not found.' },
      });
    }
    if (!result.authorized) {
      return res.status(403).json({
        success: false,
        error: { code: 'FORBIDDEN', message: 'Access denied.' },
      });
    }
    res.status(200).json({
      success: true,
      data: result.reminder,
    });
  } catch (error) {
    console.error('Update reminder error:', error);
    res.status(500).json({
      success: false,
      error: { code: 'UPDATE_REMINDER_FAILED', message: 'Failed to update reminder.' },
    });
  }
};

// ── DELETE /api/documents/:id/reminders/:reminderId ──────────
const deleteDocumentReminderHandler = async (req, res) => {
  try {
    const result = await deleteDocumentReminder(
      req.params.id,
      req.params.reminderId,
      req.user._id,
      req.user.role
    );
    if (!result.found) {
      return res.status(404).json({
        success: false,
        error: { code: 'NOT_FOUND', message: 'Reminder or document not found.' },
      });
    }
    if (!result.authorized) {
      return res.status(403).json({
        success: false,
        error: { code: 'FORBIDDEN', message: 'Access denied.' },
      });
    }
    res.status(200).json({
      success: true,
      message: 'Reminder successfully removed.',
    });
  } catch (error) {
    console.error('Delete reminder error:', error);
    res.status(500).json({
      success: false,
      error: { code: 'DELETE_REMINDER_FAILED', message: 'Failed to delete reminder.' },
    });
  }
};

// ── GET /api/documents/:id/reminders/:reminderId/ics ─────────
const downloadReminderIcsHandler = async (req, res) => {
  try {
    const result = await getReminderCalendarIcs(
      req.params.id,
      req.params.reminderId,
      req.user._id,
      req.user.role
    );
    if (!result.found) {
      return res.status(404).json({
        success: false,
        error: { code: 'NOT_FOUND', message: 'Reminder not found.' },
      });
    }
    if (!result.authorized) {
      return res.status(403).json({
        success: false,
        error: { code: 'FORBIDDEN', message: 'Access denied.' },
      });
    }
    res.setHeader('Content-Type', 'text/calendar; charset=utf-8');
    res.setHeader('Content-Disposition', `attachment; filename="${result.filename}"`);
    res.status(200).send(result.ics);
  } catch (error) {
    console.error('Download reminder ICS error:', error);
    res.status(500).json({
      success: false,
      error: { code: 'ICS_FAILED', message: 'Failed to generate calendar invite.' },
    });
  }
};

// ── GET /api/documents/reminders/all ─────────────────────────
const listAllUserRemindersHandler = async (req, res) => {
  try {
    const reminders = await getAllUserReminders(req.user._id);
    res.status(200).json({
      success: true,
      data: { reminders },
    });
  } catch (error) {
    console.error('List all user reminders error:', error);
    res.status(500).json({
      success: false,
      error: { code: 'REMINDERS_FAILED', message: 'Failed to retrieve reminders.' },
    });
  }
};

// ── GET /api/documents/activity/feed ─────────────────────────
const getUserActivityFeedHandler = async (req, res) => {
  try {
    const events = await getUserActivityFeed(req.user._id);
    res.status(200).json({
      success: true,
      data: { events },
    });
  } catch (error) {
    console.error('Get user activity feed error:', error);
    res.status(500).json({
      success: false,
      error: { code: 'ACTIVITY_FEED_FAILED', message: 'Failed to retrieve activity feed.' },
    });
  }
};

// ── GET /api/documents/obligations/upcoming & /api/obligations/upcoming ──────
const getUpcomingUserObligationsHandler = async (req, res) => {
  try {
    const upcoming = await getUpcomingUserObligations(req.user._id, req.query || {});
    const obligations = Array.isArray(upcoming) ? upcoming : (upcoming.obligations || []);
    const timeline = Array.isArray(upcoming.timeline) ? upcoming.timeline : obligations;
    const processingCount = upcoming.processingCount || 0;
    res.status(200).json({
      success: true,
      data: {
        obligations,
        timeline,
        summary: upcoming.summary || {
          total: obligations.length,
          explicitDates: 0,
          relativeDurations: 0,
          conditionalTriggers: 0,
          recurringObligations: 0,
          undeterminedDates: 0,
          inferredOrConditional: 0,
          overdueCount: 0,
          activeRemindersCount: 0,
        },
        reminders: upcoming.reminders || [],
        pagination: upcoming.pagination || {
          page: 1,
          limit: obligations.length || 20,
          total: obligations.length,
          totalPages: 1,
          hasNextPage: false,
          hasPrevPage: false,
        },
        processingCount,
      },
    });
  } catch (error) {
    console.error('Get upcoming user obligations error:', error);
    res.status(500).json({
      success: false,
      error: { code: 'OBLIGATIONS_FAILED', message: 'Failed to retrieve upcoming obligations.' },
    });
  }
};

module.exports = {
  uploadDocument,
  listDocuments,
  getDocument,
  getDocumentStatus,
  retryDocument,
  removeDocument,
  listDocumentTypes,
  adminListDocuments,
  chatWithDocument,
  getChatHistory,
  createChatConversation,
  streamDocumentFile,
  streamDocumentPage,
  uploadDocumentVersion,
  listDocumentVersions,
  compareDocumentsHandler,
  getDocumentObligationsHandler,
  listDocumentRemindersHandler,
  createDocumentReminderHandler,
  updateDocumentReminderHandler,
  deleteDocumentReminderHandler,
  downloadReminderIcsHandler,
  listAllUserRemindersHandler,
  getUserActivityFeedHandler,
  getUpcomingUserObligationsHandler,
};