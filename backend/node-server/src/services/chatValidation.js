// One release contract for live Q&A, saved conversations, and report history.
const DISCLAIMER = 'LegalMind AI provides AI-assisted document analysis. Consult a qualified professional for legal advice.';
const PARTIAL_NOTICE = 'The document could not substantiate an answer to the remaining parts of this question.';
const GAP_TOPICS = {
  amount: ['amount', 'राशि', 'રકમ'],
  date: ['date', 'तारीख', 'તારીખ'],
  duration: ['duration', 'अवधि', 'સમયગાળો'],
  percentage: ['percentage', 'प्रतिशत', 'ટકાવારી'],
  party: ['responsible party', 'ज़िम्मेदार पक्ष', 'જવાબદાર પક્ષ'],
  payment: ['payment', 'भुगतान', 'ચુકવણી'],
  termination: ['termination', 'समाप्ति', 'સમાપ્તિ'],
  penalty: ['penalty', 'दंड', 'દંડ'],
  liability: ['liability', 'दायित्व', 'જવાબદારી'],
  confidentiality: ['confidentiality', 'गोपनीयता', 'ગોપનીયતા'],
  jurisdiction: ['jurisdiction', 'अधिकार-क्षेत्र', 'અધિકારક્ષેત્ર'],
  renewal: ['renewal', 'नवीनीकरण', 'નવીનીકરણ'],
  rights_and_obligations: ['rights and obligations', 'अधिकार और दायित्व', 'અધિકારો અને ફરજો'],
  legal_interpretation: ['legal interpretation', 'कानूनी व्याख्या', 'કાનૂની અર્થઘટન'],
  risk: ['risk', 'जोखिम', 'જોખમ'],
};
const SAFE_REASONS = {
  RESPONSE_LANGUAGE_UNAVAILABLE: 'An answer in the selected language could not be verified.',
  CLARIFICATION_REQUIRED: 'Which provision or earlier answer do you mean? If it depends on your role, choose your contractual role.',
  GENERAL_LEGAL_INFORMATION: 'This chat answers questions about the selected document. Ask about a provision in that document.',
  UNSUPPORTED_QUERY: 'This chat can only answer questions about the selected document.',
  GENERATION_PROVIDER_ERROR: 'The answer generation service is temporarily unavailable.',
  SEMANTIC_VERIFICATION_FAILED: 'The answer verification service is temporarily unavailable.',
  CLAIM_EXTRACTION_PROVIDER_ERROR: 'The answer verification service is temporarily unavailable.',
  RETRIEVAL_UNAVAILABLE: 'Document evidence is temporarily unavailable. Please try again.',
};
const SAFE_ANSWERS = {
  insufficient_evidence: 'The uploaded document does not provide sufficient evidence to answer this question reliably.',
  unable_to_verify: 'I could not reliably verify an answer against the uploaded document.',
};

const formatDocumentAnswer = (response, documentId) => {
  const items = response?.answer_items;
  const citations = response?.citations;
  const status = response?.validation_status;
  const validation = response?.validation;
  const kinds = new Set(['document_fact', 'interpretation', 'risk']);
  const claimIds = new Set(Array.isArray(items) ? items.map((item) => item?.claim_id) : []);
  const verified = response?.document_id === String(documentId)
    && response.citations_valid === true && validation?.validation_passed === true
    && validation.validation_status === status
    && ['verified', 'partially_supported'].includes(status)
    && Array.isArray(items) && items.length > 0 && claimIds.size === items.length
    && validation.total_claims === items.length && validation.supported_claims === items.length
    && validation.contradicted_claims === 0 && validation.unsupported_claims === 0
    && validation.citation_coverage === 1
    && items.every((item) => item?.claim_id && typeof item.text === 'string' && item.text.trim() && kinds.has(item.kind))
    && Array.isArray(citations) && citations.every((citation) =>
      citation?.validation_status === 'SUPPORTED' && citation.document_id === String(documentId)
      && claimIds.has(citation.claim_id) && citation.chunk_id
      && typeof citation.source_excerpt === 'string' && citation.source_excerpt.trim())
    && items.every((item) => citations.some((citation) => citation.claim_id === item.claim_id));

  if (!verified) {
    const safeStatus = status === 'insufficient_evidence' ? status : 'unable_to_verify';
    const safeReason = Object.keys(SAFE_REASONS)
      .includes(response?.citation_validation_reason) ? response.citation_validation_reason : null;
    return {
      content: (safeReason && SAFE_REASONS[safeReason]) || SAFE_ANSWERS[safeStatus],
      safeReason,
      validationStatus: safeStatus,
      answerItems: [],
      citations: [],
      citationValidated: false,
      isSafeResponse: true,
      disclaimer: DISCLAIMER,
    };
  }

  const language = ['hi', 'gu'].includes(response.response_language) ? response.response_language : 'en';
  const translations = {
    en: { disclaimer: DISCLAIMER, partial: PARTIAL_NOTICE },
    hi: { disclaimer: 'LegalMind AI एआई की सहायता से दस्तावेज़ का विश्लेषण करता है। कानूनी सलाह के लिए किसी योग्य पेशेवर से परामर्श लें।',
      partial: 'दस्तावेज़ से प्रश्न के शेष भागों के उत्तर की पुष्टि नहीं हो सकी।' },
    gu: { disclaimer: 'LegalMind AI કૃત્રિમ બુદ્ધિની મદદથી દસ્તાવેજનું વિશ્લેષણ કરે છે. કાનૂની સલાહ માટે યોગ્ય નિષ્ણાતની સલાહ લો.',
      partial: 'દસ્તાવેજ પરથી પ્રશ્નના બાકીના ભાગોના જવાબની પુષ્ટિ થઈ શકી નથી.' },
  }[language];
  const withheld = response.unresolved_claim_count;
  const unresolvedClaimCount = status === 'partially_supported'
    && Number.isSafeInteger(withheld) && withheld > 0 && withheld <= 12 ? withheld : 0;
  const withheldNotice = {
    en: (n) => `Unverified draft items withheld: ${n}.`,
    hi: (n) => `असत्यापित मसौदा बिंदु रोके गए: ${n}।`,
    gu: (n) => `ચકાસણી ન થયેલા મુસદ્દાના મુદ્દા રોક્યા: ${n}.`,
  }[language];
  const unresolvedClaimTypes = unresolvedClaimCount && Array.isArray(response.unresolved_claim_types)
    ? [...new Set(response.unresolved_claim_types.filter((type) =>
        typeof type === 'string' && Object.hasOwn(GAP_TOPICS, type)))].slice(0, unresolvedClaimCount)
    : [];
  const topics = unresolvedClaimTypes.map((type) => GAP_TOPICS[type][['en', 'hi', 'gu'].indexOf(language)]);
  const topicNotice = topics.length ? {
    en: `Unresolved topics: ${topics.join(', ')}.`,
    hi: `अनसुलझे विषय: ${topics.join(', ')}।`,
    gu: `વણઉકેલાયેલા વિષયો: ${topics.join(', ')}.`,
  }[language] : null;
  const partialNotice = status === 'partially_supported'
    ? [translations.partial, unresolvedClaimCount && withheldNotice(unresolvedClaimCount), topicNotice].filter(Boolean).join(' ')
    : null;
  const prefixes = { document_fact: '', interpretation: 'Interpretation: ', risk: 'Document-based risk: ' };
  return {
    content: [...items.map((item) => (language === 'en' ? prefixes[item.kind] : '') + item.text), partialNotice, translations.disclaimer]
      .filter(Boolean).join('\n\n'),
    validationStatus: status,
    answerItems: items,
    citations,
    citationValidated: true,
    isSafeResponse: false,
    partialNotice,
    unresolvedClaimCount,
    unresolvedClaimTypes,
    responseLanguage: language,
    disclaimer: translations.disclaimer,
  };
};

const visibleChatMessages = (messages, documentId) => (messages || []).flatMap((record) => {
  const message = typeof record.toObject === 'function' ? record.toObject() : record;
  if (message.role === 'user') return [message];
  if (message.role !== 'assistant') return [];

  const count = message.answerItems?.length || 0;
  const answer = formatDocumentAnswer({
    document_id: String(documentId),
    validation_status: message.validationStatus,
    citation_validation_reason: message.safeReason,
    response_language: message.responseLanguage,
    citations_valid: message.citationValidated,
    citations: message.citations,
    answer_items: message.answerItems,
    unresolved_claim_count: message.unresolvedClaimCount,
    unresolved_claim_types: message.unresolvedClaimTypes,
    validation: {
      validation_passed: message.citationValidated,
      validation_status: message.validationStatus,
      total_claims: count,
      supported_claims: count,
      contradicted_claims: 0,
      unsupported_claims: 0,
      citation_coverage: 1,
    },
  }, documentId);
  return [{
    _id: message._id,
    role: 'assistant',
    timestamp: message.timestamp,
    queryType: message.queryType,
    routedPath: message.routedPath,
    agentsUsed: message.agentsUsed,
    executionStatus: message.executionStatus,
    limitations: message.limitations,
    ...answer,
  }];
});

module.exports = { formatDocumentAnswer, visibleChatMessages };
