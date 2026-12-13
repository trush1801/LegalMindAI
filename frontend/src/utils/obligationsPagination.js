// Pure helpers for Obligations Hub server-side pagination, filter params, and summary derivation.

export function buildUpcomingObligationsParams({
  page = 1,
  limit = 20,
  category = 'ALL',
  certainty = 'ALL',
  status = 'ALL',
  priority = 'ALL',
  search = '',
} = {}) {
  const params = {
    page: Math.max(1, Number(page) || 1),
    limit: Math.min(100, Math.max(1, Number(limit) || 20)),
  };
  if (category && category !== 'ALL') params.category = category;
  if (certainty && certainty !== 'ALL') params.certainty = certainty;
  if (status && status !== 'ALL') params.status = status;
  if (priority && priority !== 'ALL') params.priority = priority;
  if (search && String(search).trim()) params.search = String(search).trim();
  return params;
}

export function classifyObligationDateKind(item) {
  const dt = String(item?.dateType || item?.legacyDateType || '').toLowerCase();
  const cert = String(item?.certainty || '').toUpperCase();
  if (dt === 'absolute' || dt === 'explicit_calendar' || (cert === 'EXPLICIT' && item?.parsedDueDate)) {
    return 'explicit';
  }
  if (dt === 'relative' || dt === 'relative_duration' || dt === 'recurring' || cert === 'RELATIVE' || (cert === 'INFERRED' && dt !== 'conditional' && dt !== 'conditional_trigger')) {
    return 'relative';
  }
  return 'conditional';
}

export function resolvePortfolioSummary(serverSummary, obligationsList = []) {
  if (serverSummary && typeof serverSummary.total === 'number') {
    return {
      total: serverSummary.total,
      explicitCount: serverSummary.explicitDates ?? 0,
      relativeCount: (serverSummary.relativeDurations ?? 0) + (serverSummary.recurringObligations ?? 0),
      conditionalCount: (serverSummary.conditionalTriggers ?? 0) + (serverSummary.undeterminedDates ?? 0),
      activeReminderCount: serverSummary.activeRemindersCount ?? 0,
    };
  }

  let explicitCount = 0;
  let relativeCount = 0;
  let conditionalCount = 0;
  let activeReminderCount = 0;
  for (const item of obligationsList) {
    const kind = classifyObligationDateKind(item);
    if (kind === 'explicit') explicitCount += 1;
    else if (kind === 'relative') relativeCount += 1;
    else conditionalCount += 1;
    if (item?.hasActiveReminder) activeReminderCount += 1;
  }

  return {
    total: obligationsList.length,
    explicitCount,
    relativeCount,
    conditionalCount,
    activeReminderCount,
  };
}
