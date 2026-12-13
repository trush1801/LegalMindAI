// ============================================================
// Bookmark Routes (Phase 6 — Issue L)
// ============================================================
const express = require('express');
const router = express.Router();
const { protect } = require('../middleware/auth.middleware');
const {
  getBookmarksHandler,
  createBookmarkHandler,
  getBookmarkHandler,
  deleteBookmarkHandler,
  getDocumentBookmarksHandler,
  migrateLegacyBookmarksHandler,
} = require('../controllers/bookmark.controller');

router.use(protect);

router.get('/', getBookmarksHandler);
router.post('/', createBookmarkHandler);
router.post('/migrate', migrateLegacyBookmarksHandler);
router.get('/document/:documentId', getDocumentBookmarksHandler);
router.get('/:id', getBookmarkHandler);
router.delete('/:id', deleteBookmarkHandler);

module.exports = router;
