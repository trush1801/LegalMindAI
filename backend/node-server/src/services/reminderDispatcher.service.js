// ============================================================
// Scheduled Contract Reminder Dispatcher & Notification Service
// Phase 6 — Issue S
// ============================================================
const { ContractReminder, Notification, User, Document } = require('../models');

const DEFAULT_POLL_INTERVAL_MS = 60000;
const MAX_RETRY_ATTEMPTS = 3;
const RETRY_BACKOFF_MS = 5 * 60 * 1000;

let pollTimer = null;
let cycleActive = false;

function getEmailDeliveryConfigStatus(customSender = null) {
  if (typeof customSender === 'function') {
    return { emailAvailable: true, provider: 'configured_transport', reason: null };
  }
  const host = String(process.env.SMTP_HOST || '').trim();
  const port = String(process.env.SMTP_PORT || '').trim();
  const user = String(process.env.SMTP_USER || process.env.SMTP_FROM || '').trim();

  if (host && port && user) {
    return { emailAvailable: true, provider: 'smtp', reason: null };
  }
  return {
    emailAvailable: false,
    provider: 'none',
    reason: 'SMTP email provider is not configured (set SMTP_HOST, SMTP_PORT, SMTP_USER/SMTP_FROM, and SMTP_PASS).',
  };
}

function buildReminderIdempotencyKey(reminder) {
  const scheduledDate = reminder.reminderDate ? new Date(reminder.reminderDate).toISOString().slice(0, 10) : 'undated';
  return `rem:${String(reminder._id)}:${String(reminder.notificationChannel || 'in_app')}:${scheduledDate}`;
}

async function claimDueReminder(reminderId, now = new Date()) {
  return ContractReminder.findOneAndUpdate(
    {
      _id: reminderId,
      status: { $in: ['scheduled', 'active'] },
      reminderDate: { $lte: now },
      $or: [{ nextAttemptAt: null }, { nextAttemptAt: { $lte: now } }],
    },
    {
      $set: {
        status: 'processing',
        lastAttemptAt: now,
      },
      $inc: { attemptCount: 1 },
    },
    { new: true }
  );
}

async function dispatchSingleReminder(claimedReminder, options = {}) {
  const now = options.now instanceof Date ? options.now : new Date();
  const channel = String(claimedReminder.notificationChannel || 'in_app');
  const idempotencyKey = claimedReminder.idempotencyKey || buildReminderIdempotencyKey(claimedReminder);

  const docRecord = claimedReminder.documentId
    ? await Document.findById(claimedReminder.documentId).select('_id originalName isDeleted').lean().catch(() => null)
    : null;

  if (docRecord?.isDeleted) {
    await ContractReminder.findByIdAndUpdate(claimedReminder._id, {
      $set: {
        status: 'cancelled',
        errorMessage: 'Parent document deleted.',
        idempotencyKey,
      },
    });
    return { status: 'cancelled', reason: 'document_deleted' };
  }

  const dueSuffix = claimedReminder.dueDate
    ? ` (Contract deadline: ${new Date(claimedReminder.dueDate).toISOString().slice(0, 10)})`
    : '';
  const docLabel = docRecord?.originalName ? ` for ${docRecord.originalName}` : '';
  const message = `${claimedReminder.title}${docLabel}${dueSuffix}.`;

  if (channel === 'in_app' || channel === 'calendar_ics' || channel === 'calendar') {
    const notifType = channel === 'in_app' ? 'in_app' : 'calendar';
    await Notification.findOneAndUpdate(
      { idempotencyKey },
      {
        $setOnInsert: {
          userId: claimedReminder.userId,
          reminderId: claimedReminder._id,
          documentId: claimedReminder.documentId,
          title: claimedReminder.title,
          message: channel === 'in_app'
            ? message
            : `${message} Download the .ics calendar invite from Obligations Hub if needed.`,
          notificationType: notifType,
          scheduledAt: claimedReminder.reminderDate,
          deliveredAt: now,
          status: 'unread',
          deliveryStatus: 'delivered',
          idempotencyKey,
        },
      },
      { upsert: true, new: true }
    );

    await ContractReminder.findByIdAndUpdate(claimedReminder._id, {
      $set: {
        status: 'delivered',
        deliveredAt: now,
        errorMessage: null,
        idempotencyKey,
      },
    });

    return { status: 'delivered', channel: notifType, idempotencyKey };
  }

  // Email delivery channel — NEVER fake success when unconfigured
  const emailCfg = getEmailDeliveryConfigStatus(options.emailSender);
  if (!emailCfg.emailAvailable) {
    await ContractReminder.findByIdAndUpdate(claimedReminder._id, {
      $set: {
        status: 'failed',
        errorMessage: emailCfg.reason,
        idempotencyKey,
      },
    });
    return { status: 'failed', reason: 'email_provider_unavailable', error: emailCfg.reason };
  }

  try {
    const user = await User.findById(claimedReminder.userId).select('email name').lean();
    if (!user || !user.email) {
      throw new Error('Recipient user email address not found.');
    }

    await options.emailSender({
      to: user.email,
      recipientName: user.name,
      subject: `LegalMind AI Reminder: ${claimedReminder.title}`,
      text: message,
      reminderId: String(claimedReminder._id),
      idempotencyKey,
    });

    await Notification.findOneAndUpdate(
      { idempotencyKey },
      {
        $setOnInsert: {
          userId: claimedReminder.userId,
          reminderId: claimedReminder._id,
          documentId: claimedReminder.documentId,
          title: claimedReminder.title,
          message,
          notificationType: 'email',
          scheduledAt: claimedReminder.reminderDate,
          deliveredAt: now,
          status: 'unread',
          deliveryStatus: 'delivered',
          idempotencyKey,
        },
      },
      { upsert: true, new: true }
    );

    await ContractReminder.findByIdAndUpdate(claimedReminder._id, {
      $set: {
        status: 'delivered',
        deliveredAt: now,
        errorMessage: null,
        idempotencyKey,
      },
    });

    return { status: 'delivered', channel: 'email', idempotencyKey };
  } catch (err) {
    const attempts = Number(claimedReminder.attemptCount || 1);
    const shouldRetry = attempts < MAX_RETRY_ATTEMPTS;
    await ContractReminder.findByIdAndUpdate(claimedReminder._id, {
      $set: {
        status: shouldRetry ? 'scheduled' : 'failed',
        nextAttemptAt: shouldRetry ? new Date(now.getTime() + RETRY_BACKOFF_MS * attempts) : null,
        errorMessage: err.message || 'Email delivery failed.',
        idempotencyKey,
      },
    });
    return {
      status: shouldRetry ? 'retry_scheduled' : 'failed',
      attemptCount: attempts,
      error: err.message,
    };
  }
}

async function runDueRemindersCycle(options = {}) {
  const now = options.now instanceof Date ? options.now : new Date();
  const candidates = await ContractReminder.find({
    status: { $in: ['scheduled', 'active'] },
    reminderDate: { $lte: now },
    $or: [{ nextAttemptAt: null }, { nextAttemptAt: { $lte: now } }],
  }).select('_id').limit(100).lean();

  const results = [];
  for (const cand of candidates) {
    const claimed = await claimDueReminder(cand._id, now);
    if (!claimed) continue; // Another worker already claimed it atomically
    const outcome = await dispatchSingleReminder(claimed, options);
    results.push({ reminderId: String(cand._id), ...outcome });
  }
  return results;
}

function startReminderDispatcher(intervalMs = DEFAULT_POLL_INTERVAL_MS) {
  if (pollTimer) return pollTimer;
  const tick = async () => {
    if (cycleActive) return;
    cycleActive = true;
    try {
      await runDueRemindersCycle();
    } catch (err) {
      console.warn('[reminderDispatcher] cycle warning:', err.message);
    } finally {
      cycleActive = false;
    }
  };
  pollTimer = setInterval(tick, intervalMs);
  if (typeof pollTimer.unref === 'function') pollTimer.unref();
  return pollTimer;
}

function stopReminderDispatcher() {
  if (pollTimer) {
    clearInterval(pollTimer);
    pollTimer = null;
  }
}

module.exports = {
  getEmailDeliveryConfigStatus,
  buildReminderIdempotencyKey,
  claimDueReminder,
  dispatchSingleReminder,
  runDueRemindersCycle,
  startReminderDispatcher,
  stopReminderDispatcher,
  MAX_RETRY_ATTEMPTS,
};
