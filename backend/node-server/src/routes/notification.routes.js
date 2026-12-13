// ============================================================
// Notification Routes (Phase 6 — Issue S)
// ============================================================
const express = require('express');
const router = express.Router();
const { protect } = require('../middleware/auth.middleware');
const {
  listNotificationsHandler,
  getUnreadCountHandler,
  markNotificationReadHandler,
  markAllNotificationsReadHandler,
} = require('../controllers/notification.controller');

router.use(protect);

router.get('/', listNotificationsHandler);
router.get('/unread-count', getUnreadCountHandler);
router.patch('/read-all', markAllNotificationsReadHandler);
router.patch('/:id/read', markNotificationReadHandler);

module.exports = router;
