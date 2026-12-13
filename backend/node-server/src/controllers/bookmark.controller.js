// ============================================================
// Bookmark Controller (Phase 6 — Issue L)
// ============================================================
const {
  listUserBookmarks,
  createUserBookmark,
  getBookmarkById,
  deleteBookmarkById,
  listDocumentBookmarks,
  migrateLegacyBookmarks,
} = require('../services/bookmark.service');

const getBookmarksHandler = async (req, res) => {
  try {
    const bookmarks = await listUserBookmarks(req.user._id, req.query || {});
    res.status(200).json({
      success: true,
      data: { bookmarks, total: bookmarks.length },
    });
  } catch (err) {
    console.error('List bookmarks error:', err);
    res.status(500).json({
      success: false,
      error: { code: 'BOOKMARKS_LIST_FAILED', message: 'Failed to retrieve bookmarks.' },
    });
  }
};

const createBookmarkHandler = async (req, res) => {
  try {
    const result = await createUserBookmark(req.user._id, req.body || {});
    if (result.error) {
      return res.status(result.error.status).json({
        success: false,
        error: { code: result.error.code, message: result.error.message },
      });
    }
    if (result.duplicate) {
      return res.status(409).json({
        success: false,
        error: { code: 'DUPLICATE_BOOKMARK', message: 'This finding is already bookmarked.' },
        data: { bookmark: result.bookmark },
      });
    }
    return res.status(201).json({
      success: true,
      data: { bookmark: result.bookmark },
    });
  } catch (err) {
    if (err.code === 11000) {
      return res.status(409).json({
        success: false,
        error: { code: 'DUPLICATE_BOOKMARK', message: 'This finding is already bookmarked.' },
      });
    }
    console.error('Create bookmark error:', err);
    return res.status(500).json({
      success: false,
      error: { code: 'BOOKMARK_CREATE_FAILED', message: 'Failed to create bookmark.' },
    });
  }
};

const getBookmarkHandler = async (req, res) => {
  try {
    const result = await getBookmarkById(req.params.id, req.user._id);
    if (result.error) {
      return res.status(result.error.status).json({
        success: false,
        error: { code: result.error.code, message: result.error.message },
      });
    }
    if (!result.found) {
      return res.status(404).json({
        success: false,
        error: { code: 'NOT_FOUND', message: 'Bookmark not found.' },
      });
    }
    return res.status(200).json({
      success: true,
      data: { bookmark: result.bookmark },
    });
  } catch (err) {
    console.error('Get bookmark error:', err);
    return res.status(500).json({
      success: false,
      error: { code: 'BOOKMARK_GET_FAILED', message: 'Failed to retrieve bookmark.' },
    });
  }
};

const deleteBookmarkHandler = async (req, res) => {
  try {
    const result = await deleteBookmarkById(req.params.id, req.user._id);
    if (result.error) {
      return res.status(result.error.status).json({
        success: false,
        error: { code: result.error.code, message: result.error.message },
      });
    }
    if (!result.found) {
      return res.status(404).json({
        success: false,
        error: { code: 'NOT_FOUND', message: 'Bookmark not found.' },
      });
    }
    return res.status(200).json({
      success: true,
      message: 'Bookmark removed successfully.',
      data: { deletedId: result.deletedId },
    });
  } catch (err) {
    console.error('Delete bookmark error:', err);
    return res.status(500).json({
      success: false,
      error: { code: 'BOOKMARK_DELETE_FAILED', message: 'Failed to delete bookmark.' },
    });
  }
};

const getDocumentBookmarksHandler = async (req, res) => {
  try {
    const result = await listDocumentBookmarks(req.params.documentId, req.user._id);
    if (result.error) {
      return res.status(result.error.status).json({
        success: false,
        error: { code: result.error.code, message: result.error.message },
      });
    }
    if (!result.found) {
      return res.status(404).json({
        success: false,
        error: { code: 'NOT_FOUND', message: 'Document not found.' },
      });
    }
    return res.status(200).json({
      success: true,
      data: { bookmarks: result.bookmarks },
    });
  } catch (err) {
    console.error('Document bookmarks error:', err);
    return res.status(500).json({
      success: false,
      error: { code: 'BOOKMARKS_DOCUMENT_FAILED', message: 'Failed to retrieve document bookmarks.' },
    });
  }
};

const migrateLegacyBookmarksHandler = async (req, res) => {
  try {
    const items = Array.isArray(req.body?.items) ? req.body.items : [];
    const result = await migrateLegacyBookmarks(req.user._id, items);
    return res.status(200).json({
      success: true,
      data: result,
    });
  } catch (err) {
    console.error('Migrate bookmarks error:', err);
    return res.status(500).json({
      success: false,
      error: { code: 'BOOKMARK_MIGRATION_FAILED', message: 'Failed to migrate bookmarks.' },
    });
  }
};

module.exports = {
  getBookmarksHandler,
  createBookmarkHandler,
  getBookmarkHandler,
  deleteBookmarkHandler,
  getDocumentBookmarksHandler,
  migrateLegacyBookmarksHandler,
};
