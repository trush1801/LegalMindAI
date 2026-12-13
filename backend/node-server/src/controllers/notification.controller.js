// ============================================================
// Notification Controller (Phase 6 — Issue S)
// Strictly user-scoped notification listing & read-state updates
// ============================================================
const mongoose = require('mongoose');
const { Notification } = require('../models');
const { getEmailDeliveryConfigStatus } = require('../services/reminderDispatcher.service');

const listNotificationsHandler = async (req, res) => {
  try {
    const limit = Math.min(100, Math.max(1, parseInt(req.query?.limit, 10) || 25));
    const [notifications, unreadCount] = await Promise.all([
      Notification.find({ userId: req.user._id }).sort({ createdAt: -1 }).limit(limit).lean(),
      Notification.countDocuments({ userId: req.user._id, readAt: null }),
    ]);

    res.status(200).json({
      success: true,
      data: {
        notifications,
        unreadCount,
        emailProviderStatus: getEmailDeliveryConfigStatus(),
      },
    });
  } catch (err) {
    console.error('List notifications error:', err);
    res.status(500).json({
      success: false,
      error: { code: 'NOTIFICATIONS_LIST_FAILED', message: 'Failed to retrieve notifications.' },
    });
  }
};

const getUnreadCountHandler = async (req, res) => {
  try {
    const unreadCount = await Notification.countDocuments({ userId: req.user._id, readAt: null });
    res.status(200).json({
      success: true,
      data: {
        unreadCount,
        emailProviderStatus: getEmailDeliveryConfigStatus(),
      },
    });
  } catch (err) {
    console.error('Get unread count error:', err);
    res.status(500).json({
      success: false,
      error: { code: 'UNREAD_COUNT_FAILED', message: 'Failed to retrieve unread notification count.' },
    });
  }
};

const markNotificationReadHandler = async (req, res) => {
  try {
    if (!mongoose.Types.ObjectId.isValid(req.params.id)) {
      return res.status(400).json({
        success: false,
        error: { code: 'INVALID_ID', message: 'Invalid notification ID.' },
      });
    }
    const updated = await Notification.findOneAndUpdate(
      { _id: req.params.id, userId: req.user._id },
      { $set: { readAt: new Date(), status: 'read' } },
      { new: true }
    ).lean();

    if (!updated) {
      return res.status(404).json({
        success: false,
        error: { code: 'NOT_FOUND', message: 'Notification not found.' },
      });
    }

    return res.status(200).json({
      success: true,
      data: { notification: updated },
    });
  } catch (err) {
    console.error('Mark notification read error:', err);
    return res.status(500).json({
      success: false,
      error: { code: 'NOTIFICATION_UPDATE_FAILED', message: 'Failed to update notification.' },
    });
  }
};

const markAllNotificationsReadHandler = async (req, res) => {
  try {
    const result = await Notification.updateMany(
      { userId: req.user._id, readAt: null },
      { $set: { readAt: new Date(), status: 'read' } }
    );
    res.status(200).json({
      success: true,
      data: { updatedCount: result?.modifiedCount ?? 0 },
    });
  } catch (err) {
    console.error('Mark all notifications read error:', err);
    res.status(500).json({
      success: false,
      error: { code: 'NOTIFICATIONS_READ_ALL_FAILED', message: 'Failed to mark notifications as read.' },
    });
  }
};

module.exports = {
  listNotificationsHandler,
  getUnreadCountHandler,
  markNotificationReadHandler,
  markAllNotificationsReadHandler,
};
