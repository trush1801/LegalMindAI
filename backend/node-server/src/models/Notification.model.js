// ============================================================
// Notification Model (Phase 6 — Issue S)
// Persistent user-scoped in-app & email delivery notifications
// ============================================================
const mongoose = require('mongoose');

const NotificationSchema = new mongoose.Schema(
  {
    userId: {
      type:     mongoose.Schema.Types.ObjectId,
      ref:      'User',
      required: true,
    },

    reminderId: {
      type:    mongoose.Schema.Types.ObjectId,
      ref:     'ContractReminder',
      default: null,
    },

    documentId: {
      type:    mongoose.Schema.Types.ObjectId,
      ref:     'Document',
      default: null,
    },

    title: {
      type:     String,
      required: true,
      trim:     true,
    },

    message: {
      type:     String,
      required: true,
      trim:     true,
    },

    notificationType: {
      type:    String,
      enum:    ['in_app', 'email', 'calendar'],
      default: 'in_app',
    },

    scheduledAt: {
      type:    Date,
      default: null,
    },

    deliveredAt: {
      type:    Date,
      default: null,
    },

    readAt: {
      type:    Date,
      default: null,
    },

    status: {
      type:    String,
      enum:    ['unread', 'read', 'failed'],
      default: 'unread',
    },

    deliveryStatus: {
      type:    String,
      enum:    ['delivered', 'failed', 'unavailable'],
      default: 'delivered',
    },

    idempotencyKey: {
      type:     String,
      required: true,
      trim:     true,
    },
  },
  {
    timestamps: true,
  }
);

NotificationSchema.index({ userId: 1, readAt: 1, createdAt: -1 });
NotificationSchema.index({ userId: 1, createdAt: -1 });
NotificationSchema.index({ idempotencyKey: 1 }, { unique: true });

module.exports = mongoose.model('Notification', NotificationSchema);
