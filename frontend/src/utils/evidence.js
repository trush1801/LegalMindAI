/**
 * Standardized interactive evidence object used across RiskAnalysisPanel,
 * ContractObligationsTimeline, IntelligenceWorkspacePane, ChatPage citations,
 * DocumentDetailPage, and DocumentViewerPane.
 */

export function normalizeEvidence(input, fallbackPage = null) {
  if (!input) return null;

  // Backward-compatible support for legacy (textString, pageNumber) call sites
  if (typeof input === 'string') {
    const trimmed = input.trim();
    const pageNum = Number.isSafeInteger(Number(fallbackPage)) && Number(fallbackPage) > 0
      ? Number(fallbackPage)
      : null;
    if (!trimmed && !pageNum) return null;
    return {
      text: input,
      page: pageNum,
      section: null,
      clauseId: null,
      charStart: null,
      charEnd: null,
      key: null,
    };
  }

  if (typeof input !== 'object') return null;

  const text = typeof input.text === 'string'
    ? input.text
    : (typeof input.sourcePassage === 'string' ? input.sourcePassage : '');
  const rawPage = input.page ?? input.page_number ?? fallbackPage;
  const parsedPage = Number(rawPage);
  const page = Number.isSafeInteger(parsedPage) && parsedPage > 0 ? parsedPage : null;
  const section = typeof input.section === 'string' && input.section.trim()
    ? input.section.trim()
    : (typeof input.clause_number === 'string' && input.clause_number.trim() ? input.clause_number.trim() : null);
  const rawClauseId = input.clauseId ?? input.clause_id ?? input.id ?? null;
  const clauseId = rawClauseId !== null && rawClauseId !== undefined && String(rawClauseId).trim()
    ? String(rawClauseId).trim()
    : null;
  const charStart = Number.isSafeInteger(input.charStart) && input.charStart >= 0
    ? input.charStart
    : (Number.isSafeInteger(input.char_start) && input.char_start >= 0 ? input.char_start : null);
  const charEnd = Number.isSafeInteger(input.charEnd) && charStart !== null && input.charEnd > charStart
    ? input.charEnd
    : (Number.isSafeInteger(input.char_end) && charStart !== null && input.char_end > charStart ? input.char_end : null);
  const key = typeof input.key === 'string' && input.key.trim() ? input.key.trim() : null;

  if (!text.trim() && !page && !section && !clauseId && !key) {
    return null;
  }

  return {
    text,
    page,
    section,
    clauseId,
    charStart,
    charEnd,
    key,
  };
}

/**
 * Resolves exact character highlighting without highlighting unrelated ambiguous matches.
 * Priority:
 *  1. Verified charStart..charEnd range matching evidence.text
 *  2. Unique global occurrence of evidence.text inside extractedRawText
 *  3. Ambiguity or missing-offset diagnostic notice
 */
export function resolveEvidenceHighlight(extractedRawText, evidence, clauses = []) {
  const raw = typeof extractedRawText === 'string' ? extractedRawText : '';
  const target = typeof evidence?.text === 'string' ? evidence.text : '';
  const trimmedTarget = target.trim();

  if (!evidence) {
    return { status: 'none', start: null, end: null, matchedClauseKey: null, message: null };
  }

  const originalCharacters = Array.from(raw);

  // 1. Authoritative character offset check
  if (
    trimmedTarget &&
    Number.isSafeInteger(evidence.charStart) &&
    Number.isSafeInteger(evidence.charEnd) &&
    evidence.charEnd > evidence.charStart &&
    originalCharacters.slice(evidence.charStart, evidence.charEnd).join('') === target
  ) {
    return {
      status: 'exact_offset',
      start: evidence.charStart,
      end: evidence.charEnd,
      matchedClauseKey: findMatchingClauseKey(clauses, evidence, target, { allowTextFallback: true }),
      message: null,
    };
  }

  // 2. Safe unique substring fallback across full extracted text
  if (trimmedTarget.length >= 6 && raw) {
    const firstIdx = raw.indexOf(trimmedTarget);
    if (firstIdx >= 0) {
      const secondIdx = raw.indexOf(trimmedTarget, firstIdx + 1);
      if (secondIdx < 0) {
        const start = Array.from(raw.slice(0, firstIdx)).length;
        const end = start + Array.from(trimmedTarget).length;
        return {
          status: 'unique_text',
          start,
          end,
          matchedClauseKey: findMatchingClauseKey(clauses, evidence, trimmedTarget, { allowTextFallback: true }),
          message: null,
        };
      }
      // Ambiguous multiple occurrences in raw text
      const scopedClauseKey = findMatchingClauseKey(clauses, evidence, trimmedTarget, { allowTextFallback: true, requireScopedUnique: true });
      return {
        status: scopedClauseKey ? 'clause_scoped' : 'ambiguous',
        start: null,
        end: null,
        matchedClauseKey: scopedClauseKey,
        message: scopedClauseKey
          ? 'Exact text occurs multiple times; navigated to the matching page/section clause.'
          : 'Exact character offsets are unavailable and this wording appears multiple times in the document.',
      };
    }
  }

  // 3. Clause-only fallback when extractedText is empty or formatted differently
  const fallbackClauseKey = findMatchingClauseKey(clauses, evidence, trimmedTarget, {
    allowTextFallback: Boolean(trimmedTarget),
    requireScopedUnique: true,
  });
  if (fallbackClauseKey || evidence.page || evidence.section) {
    return {
      status: 'unavailable',
      start: null,
      end: null,
      matchedClauseKey: fallbackClauseKey,
      message: trimmedTarget
        ? 'Exact inline offset could not be matched verbatim; displaying the closest page or section context.'
        : 'Navigated to referenced document location.',
    };
  }

  return {
    status: 'unavailable',
    start: null,
    end: null,
    matchedClauseKey: null,
    message: 'Exact source passage location is unavailable in the extracted text.',
  };
}

function findMatchingClauseKey(clauses = [], evidence, needle, options = {}) {
  if (!Array.isArray(clauses) || !clauses.length) return null;

  // Match by explicit clauseId first
  if (evidence?.clauseId) {
    const byId = clauses.findIndex(
      (c) => String(c?.clauseId || c?._id || '') === String(evidence.clauseId)
    );
    if (byId >= 0) return `clause-${clauses[byId]._id || byId}`;
  }

  if (options.allowTextFallback && needle && needle.length >= 6) {
    const normNeedle = needle.toLowerCase();
    const candidates = clauses
      .map((c, idx) => ({ c, idx, text: (c?.clauseText || c?.text || '') }))
      .filter((entry) => entry.text.toLowerCase().includes(normNeedle));

    const scoped = candidates.filter((entry) => {
      if (evidence?.page && entry.c?.page && Number(entry.c.page) !== Number(evidence.page)) return false;
      if (evidence?.section && entry.c?.section && String(entry.c.section).trim() !== String(evidence.section).trim()) return false;
      return true;
    });

    if (scoped.length === 1) {
      return `clause-${scoped[0].c._id || scoped[0].idx}`;
    }
    if (!options.requireScopedUnique && candidates.length === 1) {
      return `clause-${candidates[0].c._id || candidates[0].idx}`;
    }
  }

  return null;
}

/**
 * Splits text into [prefix, exactMatch, suffix] strictly when target appears once.
 */
export function splitTextAroundUniqueMatch(fullText, targetText) {
  if (typeof fullText !== 'string' || typeof targetText !== 'string') return null;
  const needle = targetText.trim();
  if (needle.length < 6) return null;
  const firstIdx = fullText.indexOf(needle);
  if (firstIdx < 0) return null;
  if (fullText.indexOf(needle, firstIdx + 1) >= 0) return null;
  return [
    fullText.slice(0, firstIdx),
    fullText.slice(firstIdx, firstIdx + needle.length),
    fullText.slice(firstIdx + needle.length),
  ];
}
