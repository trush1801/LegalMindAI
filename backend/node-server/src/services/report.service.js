// backend/node-server/src/services/report.service.js

const PDFDocument = require('pdfkit');
const fs = require('fs');
const path = require('path');
const { randomUUID } = require('node:crypto');
const { pipeline } = require('node:stream/promises');
const mongoose = require('mongoose');
const Document = require('../models/Document.model');
const DocumentMetadata = require('../models/DocumentMetadata.model');
const AnalysisResult = require('../models/AnalysisResult.model');
const RiskFinding = require('../models/RiskFinding.model');
const ChatHistory = require('../models/ChatHistory.model');
const { visibleChatMessages } = require('./chatValidation');
const { matchesSourceRevision, messagesForConversation, revisionFor } = require('./chatContext');
const Report = require('../models/Report.model');
const config = require('../config/env');

const REPORTS_DIR = config.REPORTS_DIR;
if (!fs.existsSync(REPORTS_DIR)) fs.mkdirSync(REPORTS_DIR, { recursive: true });

function registerUnicodeFonts(doc) {
  const bundled = path.join(__dirname, '..', '..', 'assets', 'fonts');
  const regularPath = process.env.LEGALMINDAI_UNICODE_FONT_PATH || path.join(bundled, 'NotoSansLegal.ttf');
  const boldPath = process.env.LEGALMINDAI_UNICODE_BOLD_FONT_PATH || path.join(bundled, 'NotoSansLegal-Bold.ttf');
  if (!fs.existsSync(regularPath) || !fs.existsSync(boldPath)) return null;

  // The bundled merged Noto family includes Latin, Devanagari, Gujarati, and
  // ₹ in one cmap. Map PDFKit's existing font names to embedded TTF aliases.
  doc.registerFont('LM-Noto-Legal', regularPath);
  doc.registerFont('LM-Noto-Legal-Bold', boldPath);
  doc.registerFont('LM-Noto-Legal-Oblique', regularPath);
  const originalFont = doc.font.bind(doc);
  doc.font = function fontWithUnicodeFallback(name, ...args) {
    const aliases = {
      Helvetica: 'LM-Noto-Legal',
      'Helvetica-Bold': 'LM-Noto-Legal-Bold',
      'Helvetica-Oblique': 'LM-Noto-Legal-Oblique',
    };
    return originalFont(aliases[name] || name, ...args);
  };

  // PDFKit uses Fontkit's Indic shaper. Preserve logical reading order in a
  // PDF ActualText span for each rendered line, including wrapped paragraphs.
  const fragment = doc._fragment.bind(doc);
  doc._fragment = function fragmentWithLogicalText(value, x, y, options) {
    if (!/[\u0900-\u097f\u0a80-\u0aff]/u.test(value)) return fragment(value, x, y, options);
    doc.markContent('Span', { actual: String(value) });
    try {
      return fragment(value, x, y, options);
    } finally {
      doc.endMarkedContent();
    }
  };
  return { regularPath, boldPath };
}

const reportLabels = {
  'Legal Document Analysis Report': ['कानूनी दस्तावेज़ विश्लेषण रिपोर्ट', 'કાનૂની દસ્તાવેજ વિશ્લેષણ અહેવાલ'],
  'Document Information': ['दस्तावेज़ की जानकारी', 'દસ્તાવેજની માહિતી'],
  'Executive Summary': ['कार्यकारी सारांश', 'કાર્યકારી સારાંશ'],
  'Risk Analysis': ['जोखिम विश्लेषण', 'જોખમ વિશ્લેષણ'],
  'Missing & Incomplete Provisions Analysis': ['अनुपलब्ध और अपूर्ण प्रावधान', 'ગેરહાજર અને અપૂર્ણ જોગવાઈઓ'],
  'Key Clauses & Structural Elements': ['प्रमुख धाराएँ और संरचना', 'મુખ્ય કલમો અને માળખું'],
  'Important Dates & Deadlines': ['महत्वपूर्ण तिथियाँ और समय सीमाएँ', 'મહત્ત્વની તારીખો અને સમયમર્યાદાઓ'],
  'Parties Identified': ['पहचाने गए पक्ष', 'ઓળખાયેલા પક્ષો'],
  'Financial Terms & Payment Schedule': ['वित्तीय शर्तें और भुगतान अनुसूची', 'નાણાકીય શરતો અને ચુકવણી સમયપત્રક'],
  'Key Contractual Obligations': ['प्रमुख संविदात्मक दायित्व', 'મુખ્ય કરારગત ફરજો'],
  'AI Q&A History': ['एआई प्रश्नोत्तर इतिहास', 'એઆઈ પ્રશ્નોત્તર ઇતિહાસ'],
  'Legal Disclaimer': ['कानूनी अस्वीकरण', 'કાનૂની અસ્વીકરણ'],
  'Original source': ['मूल स्रोत', 'મૂળ સ્ત્રોત'],
  'Validated translation': ['सत्यापित अनुवाद', 'ચકાસેલ અનુવાદ'],
};
const localizedDisclaimer = {
  hi: 'यह रिपोर्ट LegalMind AI द्वारा तैयार की गई है। इसके निष्कर्ष, जोखिम आकलन और सिफारिशें कानूनी सलाह नहीं हैं। कार्रवाई करने से पहले किसी योग्य कानूनी पेशेवर से परामर्श लें।',
  gu: 'આ અહેવાલ LegalMind AI દ્વારા તૈયાર કરવામાં આવ્યો છે. તેમાં આપેલાં તારણો, જોખમનું મૂલ્યાંકન અને ભલામણો કાનૂની સલાહ નથી. પગલું લેતાં પહેલાં યોગ્ય કાનૂની નિષ્ણાતની સલાહ લો.',
};
const localizeReportLabel = (text, language) => {
  const suffix = text.match(/ \(\d+(?: messages)?\)$/u)?.[0] || '';
  const label = suffix ? text.slice(0, -suffix.length) : text;
  const translations = reportLabels[label];
  return (translations?.[{ hi: 0, gu: 1 }[language]] || label) + suffix;
};

function truncateAtWord(value, maxLength) {
  const text = String(value || '');
  if (text.length <= maxLength) return text;
  const prefix = text.slice(0, maxLength + 1);
  const boundary = Math.max(prefix.lastIndexOf(' '), prefix.lastIndexOf('\n'));
  return `${text.slice(0, boundary > maxLength * 0.7 ? boundary : maxLength).trimEnd()}...`;
}

// ─── Palette ──────────────────────────────────────────────────────────────
const COLORS = {
  primary: '#1e3a8a',
  secondary: '#3b82f6',
  accent: '#8b5cf6',
  text: '#1f2937',
  muted: '#6b7280',
  success: '#10b981',
  warning: '#f59e0b',
  danger: '#ef4444',
  critical: '#991b1b',
  low: '#10b981',
  medium: '#f59e0b',
  high: '#ef4444',
  bg: '#f3f4f6',
  white: '#ffffff',
};

function riskColor(level) {
  const l = String(level || '').toLowerCase();
  if (l === 'critical') return COLORS.critical;
  if (l === 'high') return COLORS.high;
  if (l === 'medium') return COLORS.medium;
  return COLORS.low;
}

// ─── Reusable Components ──────────────────────────────────────────────────
function drawHeader(doc) {
  doc.rect(0, 0, doc.page.width, 100).fill(COLORS.primary);
  doc
    .fillColor(COLORS.white)
    .fontSize(22)
    .font('Helvetica-Bold')
    .text('LegalMind AI', 50, 30);
  doc
    .fontSize(11)
    .font('Helvetica')
    .fillColor('#cbd5e1')
    .text('Agentic Legal Document Intelligence', 50, 58);
  doc
    .fontSize(10)
    .fillColor('#cbd5e1')
    .text(new Date().toLocaleString(), 50, 75);
  doc.moveDown(4);
  doc.fillColor(COLORS.text);
}

function sectionTitle(doc, title) {
  title = localizeReportLabel(title, doc.reportLanguage);
  doc.moveDown(0.8);
  const y = doc.y;
  doc.rect(50, y, doc.page.width - 100, 26).fill(COLORS.bg);
  doc.rect(50, y, 4, 26).fill(COLORS.primary);
  doc
    .fillColor(COLORS.primary)
    .fontSize(13)
    .font('Helvetica-Bold')
    .text(title, 64, y + 6);
  doc.moveDown(1.4);
  doc.fillColor(COLORS.text).fontSize(10).font('Helvetica');
}

function infoRow(doc, label, value) {
  const displayed = value == null || value === '' ? 'N/A' : String(value);
  const labelHeight = doc.font('Helvetica-Bold').fontSize(10).heightOfString(label, { width: 150 });
  const valueHeight = doc.font('Helvetica').fontSize(10).heightOfString(displayed, { width: 320 });
  const height = Math.max(labelHeight, valueHeight);
  ensureSpace(doc, height + 8);
  const y = doc.y;
  doc.font('Helvetica-Bold').fontSize(10).fillColor(COLORS.muted).text(label, 60, y, { width: 150 });
  doc.font('Helvetica').fontSize(10).fillColor(COLORS.text).text(displayed, 220, y, { width: 320 });
  doc.y = Math.max(doc.y, y + height);
  doc.moveDown(0.6);
}

function riskGauge(doc, score, level) {
  const x = 60;
  const y = doc.y + 10;
  const w = 300;
  const h = 24;
  const filled = Math.max(0, Math.min(100, Number(score) || 0));

  doc.rect(x, y, w, h).fill(COLORS.bg);
  doc.rect(x, y, (w * filled) / 100, h).fill(riskColor(level));

  doc
    .fillColor(COLORS.text)
    .fontSize(13)
    .font('Helvetica-Bold')
    .text(`${filled}/100`, x + w + 20, y + 4);
  doc
    .fontSize(10)
    .fillColor(riskColor(level))
    .text(String(level || 'LOW').toUpperCase(), x + w + 80, y + 6);

  doc.y = y + h + 20;
  doc.fillColor(COLORS.text);
}

function ensureSpace(doc, needed = 80) {
  if (doc.y + needed > doc.page.height - 80) {
    doc.addPage();
    // Re-draw a minimal header on continuation pages
    doc.rect(0, 0, doc.page.width, 50).fill(COLORS.primary);
    doc.fillColor(COLORS.white).fontSize(10).font('Helvetica')
      .text('LegalMind AI — Legal Document Analysis Report (continued)', 50, 18);
    doc.y = 70;
    doc.fillColor(COLORS.text);
  }
}

// Smart section break: only add a new page if content won't fit AND there's already content on the current page
function smartPageBreak(doc, neededHeight = 150) {
  // If we're near the top of a page (fresh page), don't add another one
  const isNearTop = doc.y < 200;
  if (!isNearTop && doc.y + neededHeight > doc.page.height - 80) {
    doc.addPage();
    doc.rect(0, 0, doc.page.width, 50).fill(COLORS.primary);
    doc.fillColor(COLORS.white).fontSize(10).font('Helvetica')
      .text('LegalMind AI — Legal Document Analysis Report (continued)', 50, 18);
    doc.y = 70;
    doc.fillColor(COLORS.text);
  }
}

// ─── Category-Aware Legal Section Taxonomy ────────────────────────────────
const CATEGORY_SECTION_MAPS = {
  software_development_agreement: {
    'deliverables': ['3'],
    'intellectual property': ['10'],
    'data protection': ['11'],
    'warranties': ['12'],
    'confidentiality': ['9'],
    'dispute resolution': ['16'],
    'acceptance': ['7'],
    'client responsibilities': ['6'],
    'fees and payment': ['5'],
    'term and termination': ['14'],
  },
  employment_nda: {
    'confidentiality': ['4', '5'],
    'security': ['7'],
    'personal data': ['8'],
    'company property': ['9'],
    'intellectual property': ['9'],
    'return of materials': ['10'],
    'term and termination': ['11'],
    'notices': ['14'],
    'governing law': ['15'],
    'dispute resolution': ['15', '16'],
  },
  employment_agreement: {
    'duties': ['1'],
    'compensation': ['2'],
    'term and termination': ['3'],
    'confidentiality': ['4'],
    'restrictive covenants': ['5'],
    'governing law': ['5', '6'],
  },
  commercial_lease: {
    'premises': ['1', '2'],
    'lease term': ['2'],
    'rent': ['3'],
    'deposit': ['4'],
    'maintenance': ['5'],
    'subletting': ['6'],
    'termination': ['7'],
    'governing law': ['8'],
  },
  loan_agreement: {
    'facility': ['1'],
    'interest': ['2'],
    'repayment': ['3'],
    'prepayment': ['4'],
    'default': ['5'],
    'governing law': ['6'],
  },
  shareholders_agreement: {
    'shares': ['2', '3'],
    'governance': ['4'],
    'transfer': ['5'],
    'preemption': ['6'],
    'dispute': ['7'],
  },
  privacy_policy: {
    'data collection': ['1', '2'],
    'usage': ['2', '3'],
    'cookies': ['3', '4'],
    'rights': ['4', '5'],
    'security': ['5', '6'],
  },
  generic_contract: {},
};

function detectDocumentCategory(metadata, analysis, risk, document) {
  const candidates = [
    document?.documentSubtype,
    document?.documentType,
    analysis?.classification?.subtype,
    analysis?.classification?.predicted_type,
    analysis?.classification?.primary_category,
    analysis?.documentType,
    metadata?.documentType,
    document?.originalName,
    document?.title,
  ].filter(Boolean).map((s) => String(s).toLowerCase());

  const fullStr = candidates.join(' ');

  if (
    fullStr.includes('employment nda') ||
    fullStr.includes('non-disclosure') ||
    fullStr.includes('confidentiality agreement') ||
    (fullStr.includes('nda') && fullStr.includes('employment'))
  ) {
    return 'employment_nda';
  }
  if (
    fullStr.includes('software development') ||
    fullStr.includes('sdsa') ||
    fullStr.includes('services agreement') ||
    fullStr.includes('master services agreement') ||
    fullStr.includes('software services')
  ) {
    return 'software_development_agreement';
  }
  if (
    fullStr.includes('employment agreement') ||
    fullStr.includes('employment contract') ||
    fullStr.includes('offer letter')
  ) {
    return 'employment_agreement';
  }
  if (
    fullStr.includes('commercial lease') ||
    fullStr.includes('lease agreement') ||
    fullStr.includes('tenancy')
  ) {
    return 'commercial_lease';
  }
  if (
    fullStr.includes('loan agreement') ||
    fullStr.includes('credit agreement') ||
    fullStr.includes('promissory note') ||
    fullStr.includes('facility agreement')
  ) {
    return 'loan_agreement';
  }
  if (
    fullStr.includes('shareholder') ||
    fullStr.includes('stockholders') ||
    fullStr.includes('equity holders')
  ) {
    return 'shareholders_agreement';
  }
  if (
    fullStr.includes('privacy policy') ||
    fullStr.includes('data privacy') ||
    fullStr.includes('gdpr policy')
  ) {
    return 'privacy_policy';
  }
  return 'generic_contract';
}

// ─── Cross-Report Consistency Validator ───────────────────────────────────
function validateCrossReportConsistency(metadata, analysis, risk, document = null) {
  const issues = [];
  const warnings = [];

  const category = detectDocumentCategory(metadata, analysis, risk, document);
  const expectedSectionMap = CATEGORY_SECTION_MAPS[category] || {};

  const missingProvs = analysis?.missingProvisions || [];
  const riskFindings = risk?.flaggedClauses || risk?.findings || [];
  const clauses = analysis?.clauses || [];
  const obligations = analysis?.structuredObligations || [];
  const structuredDates = analysis?.structuredDates || [];

  // 1. Warranty consistency: only enforce SDSA warranty rules on software_development_agreement
  if (category === 'software_development_agreement') {
    missingProvs.forEach((p) => {
      const pName = (p.provision_name || p.name || '').toLowerCase();
      const pStr = JSON.stringify(p).toLowerCase();
      if (pName.includes('warranty')) {
        if (pStr.includes('30-day warranty') || String(p.actual_section_number) === '10') {
          issues.push({
            rule: 'WARRANTY_CONTRADICTION',
            finding: p.provision_name || p.name,
            sourceSection: p.actual_section_number,
            message: 'Contradiction: Provision incorrectly cites a 30-day warranty in Section 10. Section 10 is IP; Section 12 governs Warranties.',
          });
        }
        if (p.actual_section_number && !['12', 12, '12 & 7'].includes(p.actual_section_number)) {
          issues.push({
            rule: 'WARRANTY_SECTION_MISMATCH',
            finding: p.provision_name || p.name,
            sourceSection: p.actual_section_number,
            message: `Warranty provision cites Section ${p.actual_section_number} instead of Section 12 (Warranties and Disclaimers).`,
          });
        }
      }
    });

    riskFindings.forEach((f) => {
      const fStr = JSON.stringify(f).toLowerCase();
      if (fStr.includes('30-day warranty')) {
        issues.push({
          rule: 'WARRANTY_CONTRADICTION',
          finding: f.riskTitle || f.title || f.clauseType,
          sourceSection: f.section,
          message: 'Contradiction: Risk finding refers to fabricated 30-day warranty.',
        });
      }
    });

    // SDSA Confidentiality Survival consistency (Section 9)
    missingProvs.forEach((p) => {
      const pName = (p.provision_name || p.name || '').toLowerCase();
      if (pName.includes('confidentiality')) {
        if (p.actual_section_number && !['9', 9].includes(p.actual_section_number)) {
          issues.push({
            rule: 'CONFIDENTIALITY_SECTION_MISMATCH',
            finding: p.provision_name || p.name,
            sourceSection: p.actual_section_number,
            message: `Confidentiality cites Section ${p.actual_section_number} instead of Section 9.`,
          });
        }
      }
    });

    obligations.forEach((o) => {
      if ((o.obligation || '').toLowerCase().includes('confidential')) {
        if (o.deadline && o.deadline.toLowerCase().includes('following termination')) {
          warnings.push({
            rule: 'CONFIDENTIALITY_SURVIVAL_UNSUPPORTED',
            finding: o.obligation,
            sourceSection: o.section_reference,
            message: 'Section 9 contains no post-termination survival language; deadline should specify not stated in agreement.',
          });
        }
      }
    });
  } else if (category === 'employment_nda') {
    // Employment NDA specific section checks
    missingProvs.forEach((p) => {
      const pName = (p.provision_name || p.name || '').toLowerCase();
      if (pName.includes('confidentiality')) {
        if (p.actual_section_number && !['4', '5', 4, 5].includes(p.actual_section_number)) {
          issues.push({
            rule: 'CONFIDENTIALITY_SECTION_MISMATCH',
            finding: p.provision_name || p.name,
            sourceSection: p.actual_section_number,
            message: `Confidentiality cites Section ${p.actual_section_number} instead of Section 4 or 5.`,
          });
        }
      }
    });
  }

  // 3. Section References consistency mapping (Category-Aware)
  if (Object.keys(expectedSectionMap).length > 0) {
    missingProvs.forEach((p) => {
      const pName = (p.provision_name || p.name || '').toLowerCase();
      for (const [key, expectedSecs] of Object.entries(expectedSectionMap)) {
        if (key === 'term' && (pName.includes('payment') || pName.includes('rent') || pName.includes('price'))) {
          continue;
        }
        if (pName.includes(key) && p.actual_section_number && p.actual_section_number !== 'None') {
          const secStr = String(p.actual_section_number);
          if (!expectedSecs.some((s) => secStr.includes(s))) {
            issues.push({
              rule: 'SECTION_REFERENCE_MISMATCH',
              finding: p.provision_name || p.name,
              sourceSection: p.actual_section_number,
              message: `Expected Section ${expectedSecs.join('/')} for ${key}, but found Section ${p.actual_section_number}.`,
            });
          }
        }
      }
    });
  }

  // 4. Dates & Durations semantics
  structuredDates.forEach((d) => {
    if ((d.duration === 30 || d.duration === '30') && String(d.unit || '').toLowerCase().includes('day')) {
      if ((d.date_type || '').toUpperCase() === 'CURE_PERIOD' && (d.event || '').toLowerCase().includes('convenience')) {
        issues.push({
          rule: 'DATE_SEMANTICS_MISMATCH',
          finding: d.original_text || d.value,
          sourceSection: d.section,
          message: '30-day convenience termination period incorrectly classified as a cure period.',
        });
      }
    }
  });

  // 5. Obligations evidence validation
  obligations.forEach((o, i) => {
    if (!o.supporting_evidence && !o.evidence && !o.text) {
      warnings.push({
        rule: 'OBLIGATION_MISSING_EVIDENCE',
        finding: o.obligation || `Obligation ${i + 1}`,
        sourceSection: o.section_reference,
        message: 'Obligation lacks supporting contractual evidence excerpt.',
      });
    }
  });

  // 6. Executive summary structural elements
  const summaryText = analysis?.summary?.fullSummary || '';
  if (summaryText.includes('21 distinct legal clauses')) {
    warnings.push({
      rule: 'SUMMARY_TAXONOMY_MISMATCH',
      finding: 'Executive Summary',
      sourceSection: 'N/A',
      message: 'Summary mentions "21 distinct legal clauses" instead of distinguishing numbered sections, schedules, preamble, and execution information.',
    });
  }

  // 7. Section taxonomy (Preamble & Schedules)
  clauses.forEach((c) => {
    const sec = String(c.section || '').toUpperCase();
    const sType = c.sectionType || c.section_type;
    if (sec === 'PREAMBLE' && sType !== 'STRUCTURAL') {
      warnings.push({
        rule: 'PREAMBLE_TAXONOMY',
        finding: 'Preamble',
        sourceSection: 'PREAMBLE',
        message: `Preamble should have sectionType STRUCTURAL, got ${sType}`,
      });
    }
    if (sec.startsWith('SCHEDULE') && sType !== 'SCHEDULE') {
      warnings.push({
        rule: 'SCHEDULE_TAXONOMY',
        finding: c.section,
        sourceSection: c.section,
        message: `Schedule should have sectionType SCHEDULE, got ${sType}`,
      });
    }
  });

  return {
    passed: issues.length === 0,
    category,
    issues,
    warnings,
  };
}

// ─── Main Generator ───────────────────────────────────────────────────────
async function generateDocumentReport(documentId, userId, language, userRole = 'normal_user') {
  if (!documentId || !mongoose.Types.ObjectId.isValid(documentId)) {
    throw { status: 400, message: 'Invalid document ID format.' };
  }
  const document = await Document.findById(documentId);
  if (!document || document.isDeleted || document.deletionPending) throw { status: 404, message: 'Document not found.' };

  if (userRole !== 'admin' && String(document.userId) !== String(userId)) {
    throw { status: 403, message: 'Access denied.' };
  }

  const sourceScope = { documentId, userId: document.userId };
  const [metadata, analysis, storedRisk, chatHistory] = await Promise.all([
    DocumentMetadata.findOne(sourceScope),
    AnalysisResult.findOne(sourceScope),
    RiskFinding.findOne(sourceScope),
    ChatHistory.findOne({ documentId, userId: document.userId }),
  ]);

  if (!analysis || !matchesSourceRevision(metadata, analysis)
    || !['completed', 'partially_processed'].includes(document.processingStatus)) {
    throw { status: 409, message: 'Document analysis must be available before exporting a report.' };
  }

  const risk = matchesSourceRevision(metadata, storedRisk) ? storedRisk : null;
  const revision = revisionFor(document, metadata);
  const chat = { messages: messagesForConversation(chatHistory?.messages).filter(
    (message) => !metadata?.sourceRevision || message.documentRevision === revision,
  ) };
  const consistencyReport = validateCrossReportConsistency(metadata, analysis, risk, document);
  if (!consistencyReport.passed || consistencyReport.warnings.length > 0) {
    console.warn('Report consistency check', {
      issues: consistencyReport.issues.length,
      warnings: consistencyReport.warnings.length,
    });
  }

  const fileName = `report_${documentId}_${randomUUID()}.pdf`;
  const filePath = path.join(REPORTS_DIR, fileName);

  await renderReportPdf({
    document,
    metadata,
    analysis,
    risk,
    chat,
    filePath,
    documentId,
    language: language || metadata?.detectedLanguage,
  });

  const stat = fs.statSync(filePath);

  // Persist report record
  const report = await Report.create({
    documentId,
    userId,
    reportType: 'full_analysis',
    filePath,
    fileSize: stat.size,
    status: 'completed',
    downloadCount: 0,
    includesChatHistory: Boolean(messagesForConversation(chat?.messages).length),
    claimValidationApplied: true,
  });

  return {
    reportId: report._id,
    filePath,
    fileName,
    fileSize: stat.size,
  };
}

async function renderReportPdf({ document, metadata, analysis, risk, chat, filePath, documentId = 'DOC_REPORT', language = 'en' }) {
  const doc = new PDFDocument({ size: 'A4', margin: 50, bufferPages: true, lang: language });
  doc.reportLanguage = language;
  if (!registerUnicodeFonts(doc)) {
    console.warn('Unicode report fonts are unavailable. Set LEGALMINDAI_UNICODE_FONT_PATH and LEGALMINDAI_UNICODE_BOLD_FONT_PATH to merged Noto Sans TTF files.');
  }

  // ─── Cover Header
  drawHeader(doc);

  doc
    .fillColor(COLORS.primary)
    .fontSize(20)
    .font('Helvetica-Bold')
    .text(localizeReportLabel('Legal Document Analysis Report', language), 50, 130);
  doc
    .fontSize(11)
    .fillColor(COLORS.muted)
    .font('Helvetica')
    .text(`Report ID: ${documentId}`, 50, 160);

  doc.moveDown(2);

  // ─── 1. Document Information
  sectionTitle(doc, 'Document Information');
  infoRow(doc, 'Document Name', document.originalName);
  const profile = analysis?.classification?.profile_analysis;
  const primaryCat = profile?.category || document.classification?.primaryCategory
    || (document.documentType === 'business' ? 'Business Agreement' : document.documentType);
  const subType = profile?.subtype || document.classification?.subtype || document.documentSubtype;
  infoRow(doc, 'Category', [primaryCat, subType].filter(Boolean).join(' / '));
  infoRow(doc, 'Format', String(document.fileFormat || '').toUpperCase());
  infoRow(doc, 'File Size', Number.isFinite(document.fileSize) ? `${(document.fileSize / 1024).toFixed(2)} KB` : null);
  infoRow(doc, 'Uploaded', document.createdAt ? new Date(document.createdAt).toLocaleString() : null);
  infoRow(doc, 'Processing Status', document.processingStatus);
  if (metadata) {
    const sourcePages = metadata.pageCountIsEstimated ? metadata.estimatedPageCount || metadata.pageCount : metadata.pageCount;
    if (sourcePages > 0) {
      infoRow(doc, 'Source pages', metadata.pageCountIsEstimated ? `${sourcePages} (estimated)` : String(sourcePages));
    }
    if (Number.isFinite(metadata.wordCount)) {
      const analyzedWords = metadata.wordCount;
      const rawWords = metadata.rawWordCount ? `${analyzedWords} (Analyzed) / ${metadata.rawWordCount} (Raw Document)` : `${analyzedWords} words`;
      infoRow(doc, 'Word Count', rawWords);
    }
    if (metadata.extractedWordCount != null) {
      infoRow(doc, 'Extraction and translation', `${metadata.extractedWordCount} extracted / ${metadata.translatedWordCount ?? 0} validated translated words`);
    }
    infoRow(doc, 'Detected Language', metadata.detectedLanguage);
    if (typeof metadata.ocrUsed === 'boolean') infoRow(doc, 'OCR Used', metadata.ocrUsed ? 'Yes' : 'No');
    infoRow(doc, 'Extraction Method', metadata.extractionMethod);
  }

  // ─── 2. Executive Summary
  const summaryText = analysis?.summary?.fullSummary;
  const keyPoints = analysis?.summary?.keyPoints || [];
  if (summaryText || keyPoints.length) {
    ensureSpace(doc, 125);
    sectionTitle(doc, 'Executive Summary');
    if (summaryText) {
      doc.font('Helvetica').fontSize(10).fillColor(COLORS.text)
        .text(summaryText, 60, doc.y, { width: doc.page.width - 120, align: 'justify', lineGap: 3 });
    }
    if (keyPoints.length) {
      doc.moveDown(0.8);
      doc.font('Helvetica-Bold').fontSize(11).fillColor(COLORS.primary).text('Key Points');
      doc.moveDown(0.4);
      for (const point of keyPoints) {
        doc.font('Helvetica').fontSize(9.5).fillColor(COLORS.text).text(`• ${point}`, 70, doc.y, { width: doc.page.width - 130 });
        doc.moveDown(0.3);
      }
    }
  }

  if (profile) {
    ensureSpace(doc, 175);
    const profileHeading = { judicial: 'Judicial Profile', legislative: 'Legislative Profile', litigation: 'Litigation & Notice Profile' };
    sectionTitle(doc, profileHeading[profile.family] || 'Document Profile');
    infoRow(doc, 'Family', profile.family);
    if (metadata?.sourceRevision) infoRow(doc, 'Source revision', metadata.sourceRevision);
    if (profile.structure?.length) infoRow(doc, 'Numbered units', profile.structure.length);
    for (const limitation of profile.limitations || []) {
      doc.font('Helvetica').fontSize(9).fillColor(COLORS.muted).text(limitation, 60, doc.y, { width: doc.page.width - 120 });
    }
    for (const [field, entries] of Object.entries({ ...profile.court_record, ...profile.statutory_record, ...profile.litigation_record, ...profile.contract_record })) {
      if (!entries.length) continue;
      ensureSpace(doc, 72);
      doc.font('Helvetica-Bold').fontSize(10).text(field.replaceAll('_', ' '), 60, doc.y);
      for (const entry of entries) {
        ensureSpace(doc, 45);
        const locator = entry.page ? `Original page ${entry.page}` : 'Extracted passage';
        doc.font('Helvetica-Bold').fontSize(8).fillColor(COLORS.muted).text(locator, 60, doc.y);
        doc.font('Helvetica').fontSize(9.5).fillColor(COLORS.text)
          .text(truncateAtWord(entry.original_text.trim(), 280), 60, doc.y, { width: doc.page.width - 120 });
        doc.moveDown(0.3);
      }
    }
    for (const entry of profile.structure || []) {
      ensureSpace(doc, 34);
      const preview = truncateAtWord(entry.original_text.replace(/\s+/g, ' ').trim(), 120);
      doc.font('Helvetica').fontSize(8.5)
        .text(`${entry.number} · original page ${entry.page ?? 'unavailable'} · ${preview}`, 60, doc.y, { width: doc.page.width - 120 });
    }
  }

  // ─── 3. Risk Analysis
  if (profile?.contract_analysis !== false) {
  ensureSpace(doc, 200);
  sectionTitle(doc, 'Risk Analysis');

  if (risk) {
    const overallScore = risk.overallRiskScore ?? risk.overall_risk_score ?? null;
    const overallLevel = risk.overallRiskLevel || risk.overall_risk_level || 'LOW';
    doc.font('Helvetica-Bold').fontSize(11).fillColor(COLORS.text).text('Overall Risk Score', 60, doc.y);
    if (Number.isFinite(overallScore)) {
      riskGauge(doc, overallScore, overallLevel);
    } else {
      infoRow(doc, 'Score status', 'Evidence-supported risk score unavailable');
    }
    const analysisStatus = risk.analysisStatus || risk.analysis_status || 'legacy';
    infoRow(doc, 'Analysis status', analysisStatus.replaceAll('_', ' '));
    if (Number.isFinite(overallScore) && analysisStatus !== 'legacy') {
      ensureSpace(doc, 38);
      doc.font('Helvetica').fontSize(8.5).fillColor(COLORS.muted)
        .text('The strongest supported finding sets the base score, weighted by evidence confidence. Distinct exposures add a capped contribution. Findings awaiting review and possible omissions contribute zero.', 60, doc.y, { width: doc.page.width - 120 });
    }
    const limitations = risk.limitations || [];
    limitations.forEach((limitation) => {
      ensureSpace(doc, 40);
      doc.font('Helvetica').fontSize(8.5).fillColor(COLORS.muted)
        .text(limitation, 60, doc.y, { width: doc.page.width - 120 });
    });

    const findings = (risk.flaggedClauses && risk.flaggedClauses.length > 0)
      ? risk.flaggedClauses
      : (risk.findings || []);

    const totalRisks = risk.totalFlagged !== undefined
      ? risk.totalFlagged
      : (risk.totalRisksFound !== undefined
        ? risk.totalRisksFound
        : (risk.total_risks_found !== undefined ? risk.total_risks_found : findings.length));
    const supportedFindings = findings.filter((item) => (item.validationStatus || item.validation_status) === 'SUPPORTED');
    const reviewFindings = findings.filter((item) => (item.validationStatus || item.validation_status) !== 'SUPPORTED');
    infoRow(doc, 'Total Risks Found', totalRisks);
    infoRow(doc, 'Supported findings', supportedFindings.length);
    if (reviewFindings.length > 0) {
      infoRow(doc, 'Pending review / omission', reviewFindings.length);
    }
    const partyCounts = new Map();
    for (const item of supportedFindings) {
      const party = item.affectedParty || item.affected_party;
      if (!party || party === 'Unknown') continue;
      partyCounts.set(party, (partyCounts.get(party) || 0) + 1);
    }
    for (const [party, count] of partyCounts) infoRow(doc, party, `${count} supported findings`);
    if (Number.isFinite(overallScore)) infoRow(doc, 'Risk Level', String(overallLevel).toUpperCase());
    const breakdownPool = supportedFindings.length > 0 ? supportedFindings : findings;
    for (const severity of ['critical', 'high', 'medium', 'low', 'informational']) {
      const count = breakdownPool.filter((finding) => (finding.riskLevel || finding.risk_level) === severity).length;
      if (severity !== 'informational' || count > 0) {
        infoRow(doc, `${severity[0].toUpperCase()}${severity.slice(1)} findings`, count);
      }
    }

    const catBreakdown = risk.overallSubScores || risk.categoryBreakdown || risk.category_counts || risk.risk_breakdown;
    if (catBreakdown) {
      doc.moveDown(0.5);
      doc.font('Helvetica-Bold').fontSize(11).fillColor(COLORS.primary).text('Category Breakdown:');
      doc.moveDown(0.3);
      Object.entries(catBreakdown).forEach(([cat, score]) => {
        if (score && score > 0) {
          infoRow(doc, cat, `${score}/100`);
        }
      });
    }

    if (findings.length > 0) {
      ensureSpace(doc, 165);
      doc.moveDown(0.8);
      doc.font('Helvetica-Bold').fontSize(12).fillColor(COLORS.primary).text(`Risk findings (${findings.length})`, 60, doc.y);
      doc.moveDown(0.5);

      findings.forEach((f, i) => {
        ensureSpace(doc, 130);
        const y = doc.y;
        const rLevel = f.riskLevel || f.risk_level || 'low';
        doc.rect(60, y, doc.page.width - 120, 3).fill(riskColor(rLevel));
        doc.moveDown(0.5);

        const rTitle = f.riskTitle || f.risk_title || f.title || ((f.clauseType || f.clause_type) ? (f.clauseType || f.clause_type).replace(/_/g, ' ').replace(/\b\w/g, (l) => l.toUpperCase()) : `Risk Finding ${i + 1}`);
        const scoreContrib = (f.scoreContribution !== undefined && f.scoreContribution !== null)
          ? f.scoreContribution
          : (f.score_contribution !== undefined ? f.score_contribution : null);
        const scoreImpact = (scoreContrib !== null && scoreContrib !== undefined) ? ` | Score Impact: +${scoreContrib} pts` : '';
        const fPage = f.page || f.page_number;
        const fSec = f.section;
        const perspective = f.affectedParty || f.affected_party || f.partyPerspective || f.party_perspective;
        const confidence = f.confidenceLevel || f.confidence_level;
        const validation = f.validationStatus || f.validation_status || 'LEGACY';
        const ruleId = f.ruleId || f.rule_id;

        doc
          .font('Helvetica-Bold')
          .fontSize(10.5)
          .fillColor(COLORS.text)
          .text(`${i + 1}. ${rTitle}`, 60, doc.y);
        doc
          .font('Helvetica')
          .fontSize(8.5)
          .fillColor(riskColor(rLevel))
          .text(`Severity: ${String(rLevel).toUpperCase()}${scoreImpact}${confidence ? ` | Evidence quality: ${confidence}` : ''} | ${validation.replaceAll('_', ' ')}${fPage ? ` | Page ${fPage}` : ''}${fSec ? ` | Section ${fSec}` : ''}${ruleId ? ` | Rule: ${ruleId}` : ''}`, 60, doc.y);
        if (perspective) {
          doc.font('Helvetica').fontSize(8.5).fillColor(COLORS.muted).text(`Affected party: ${perspective}`, 60, doc.y);
        }
        doc.moveDown(0.3);

        const clauseText = f.clauseText || f.clause_text || f.text;
        if (clauseText && validation === 'LEGACY') {
          doc.font('Helvetica-Oblique').fontSize(8.5).fillColor(COLORS.muted).text(`Legacy excerpt: "${truncateAtWord(clauseText, 260)}"`, 60, doc.y, { width: doc.page.width - 120 });
          doc.moveDown(0.25);
        }
        const concern = f.contractualConcern || f.contractual_concern;
        if (concern) {
          doc.font('Helvetica-Bold').fontSize(8.5).fillColor(COLORS.danger).text(`Contractual Concern: `, 60, doc.y, { continued: true });
          doc.font('Helvetica').fontSize(8.5).fillColor(COLORS.text).text(concern, { width: doc.page.width - 120 });
          doc.moveDown(0.2);
        }
        const impact = f.commercialImpact || f.commercial_impact;
        if (impact) {
          doc.font('Helvetica-Bold').fontSize(8.5).fillColor(COLORS.warning).text(`Commercial Impact: `, 60, doc.y, { continued: true });
          doc.font('Helvetica').fontSize(8.5).fillColor(COLORS.text).text(impact, { width: doc.page.width - 120 });
          doc.moveDown(0.2);
        }
        const explanation = f.reason || f.explanation;
        if (explanation && !concern) {
          doc.font('Helvetica').fontSize(8.5).fillColor(COLORS.text).text(`Explanation: ${explanation}`, 60, doc.y, { width: doc.page.width - 120 });
          doc.moveDown(0.2);
        }
        const origWording = f.originalWording || f.original_wording;
        if (origWording) {
          doc.font('Helvetica-Oblique').fontSize(8.5).fillColor(COLORS.muted).text(`Original Contractual Wording: "${truncateAtWord(origWording, 280)}"`, 60, doc.y, { width: doc.page.width - 120 });
          doc.moveDown(0.2);
        }
        const suggestion = f.suggestedImprovement || f.suggested_improvement || f.suggestion || f.recommendation;
        if (suggestion) {
          doc.font('Helvetica-Bold').fontSize(8.5).fillColor(COLORS.success).text(`Suggested Improvement: `, 60, doc.y, { continued: true });
          doc.font('Helvetica').fontSize(8.5).fillColor(COLORS.text).text(suggestion, { width: doc.page.width - 120 });
          doc.moveDown(0.2);
        }
        const legalNote = f.legalNote || f.legal_note || f.statutoryBasis || f.statutory_basis;
        if (legalNote) {
          doc.font('Helvetica-Bold').fontSize(8.5).fillColor(COLORS.secondary).text(`Legal Note: ${legalNote}`, 60, doc.y, { width: doc.page.width - 120 });
          doc.moveDown(0.2);
        }
        for (const source of f.sourceEvidence || f.source_evidence || []) {
          ensureSpace(doc, 75);
          const reference = [source.page_number && `Page ${source.page_number}`,
            source.clause_number && `Clause ${source.clause_number}`, source.section_title]
            .filter(Boolean).join(' / ') || 'Extracted passage';
          doc.font('Helvetica-Oblique').fontSize(8.5).fillColor(COLORS.muted)
            .text(`${localizeReportLabel('Original source', language)} · ${reference}: "${source.source_excerpt}"`, 60, doc.y, { width: doc.page.width - 120 });
          const translation = metadata?.translationSegments?.find((segment) => segment.translation_status === 'validated'
            && Number.isInteger(source.char_start) && Number.isInteger(source.char_end)
            && segment.char_start <= source.char_start && segment.char_end >= source.char_end);
          if (translation) {
            doc.font('Helvetica').fontSize(8.5).text(
              `${localizeReportLabel('Validated translation', language)} (${translation.translated_language}): ${translation.translated_text}`,
              60, doc.y, { width: doc.page.width - 120 });
          }
          if (source.surrounding_context?.length) {
            doc.font('Helvetica').fontSize(8).text(`Related text: ${source.surrounding_context.join(' ')}`, 60, doc.y);
          }
          doc.moveDown(0.25);
        }
        const absence = f.absenceAssessment || f.absence_assessment;
        if (absence) {
          infoRow(doc, 'Search scope', `${absence.passages} original passages. ${absence.reason}`);
        }
        const scoreReason = f.scoreReason || f.score_reason;
        if (scoreReason) infoRow(doc, 'Score contribution', `${f.scoreContribution ?? f.score_contribution ?? 0} points. ${scoreReason}`);
        const conditions = [...(f.conditions || []), ...(f.exceptions || [])];
        if (conditions.length) infoRow(doc, 'Conditions and exceptions', conditions.join(' '));
        const rationale = f.severityRationale || f.severity_rationale;
        if (rationale) infoRow(doc, 'Severity rationale', rationale);
        const revision = f.suggestedRevision || f.suggested_revision;
        if (revision) infoRow(doc, 'Proposed wording', revision);
        if (f.requiresLegalReview || f.requires_legal_review) infoRow(doc, 'Review', 'Professional legal review recommended.');
        doc.moveDown(0.6);
      });
    }
  } else {
    doc.font('Helvetica').fontSize(10).fillColor(COLORS.muted).text('No risk analysis available.');
  }

  }

  const contradictions = (risk?.flaggedClauses || risk?.findings || [])
    .filter((item) => item.contradictionStatus || item.contradiction_status);
  if (contradictions.length) {
    ensureSpace(doc, 90);
    sectionTitle(doc, 'Contractual Contradictions');
    for (const item of contradictions) {
      const status = (item.contradictionStatus || item.contradiction_status).replaceAll('_', ' ').toLowerCase();
      const clauses = [...new Set((item.sourceEvidence || item.source_evidence || []).map((source) => source.clause_number).filter(Boolean))];
      infoRow(doc, status, `${item.riskTitle || item.risk_title}. Clauses ${clauses.join(', ')}.`);
    }
  }

  // ─── 4. Missing & Incomplete Provisions Analysis
  const missingProvisions = (analysis?.missingProvisions && analysis.missingProvisions.length > 0)
    ? analysis.missingProvisions
    : [];

  if (missingProvisions.length > 0) {
    smartPageBreak(doc, 180);
    sectionTitle(doc, `Missing & Incomplete Provisions Analysis (${missingProvisions.length})`);
    doc.font('Helvetica').fontSize(9).fillColor(COLORS.muted)
      .text(`Category-specific checklist for ${document.classification?.primaryCategory || document.documentType || 'this agreement'}.`, 60, doc.y, { width: doc.page.width - 120 });
    doc.moveDown(0.5);

    missingProvisions.forEach((p, idx) => {
      ensureSpace(doc, 90);
      const status = {
        MISSING: 'MISSING', PARTIAL: 'PARTIALLY PRESENT', PARTIALLY_PRESENT: 'PARTIALLY PRESENT',
        'PARTIALLY PRESENT': 'PARTIALLY PRESENT', UNVERIFIABLE: 'UNVERIFIABLE', NEEDS_REVIEW: 'NEEDS REVIEW',
      }[p.status] || (p.status || 'UNVERIFIABLE').replaceAll('_', ' ');
      const statusColor = status === 'PRESENT' ? COLORS.success
        : status === 'NOT APPLICABLE' || status === 'NEEDS REVIEW' || status === 'UNVERIFIABLE' ? COLORS.muted : COLORS.warning;
      const provName = p.provision_name || p.name || `Provision ${idx + 1}`;
      const signif = p.significance;

      doc.font('Helvetica-Bold').fontSize(10).fillColor(COLORS.text)
        .text(`${idx + 1}. ${provName}`, 60, doc.y, { continued: true });
      doc.font('Helvetica-Bold').fontSize(9).fillColor(statusColor)
        .text(`  [${status}]${signif ? ` (Significance: ${signif})` : ''}`);
      doc.moveDown(0.2);

      // Section Reference
      const secNum = p.actual_section_number !== undefined ? p.actual_section_number : (p.clause_reference ? p.clause_reference.replace(/^Section\s*/i, '') : null);
      const secHeading = p.actual_section_heading || '';
      if (p.page) {
        doc.font('Helvetica-Oblique').fontSize(8.5).fillColor(COLORS.muted)
          .text(`Source page: ${p.page}`, 72, doc.y);
        doc.moveDown(0.2);
      }
      if (secNum && secNum !== 'None') {
        doc.font('Helvetica-Oblique').fontSize(8.5).fillColor(COLORS.muted)
          .text(`Reference: Section ${secNum}${secHeading ? ` (${secHeading})` : ''}`, 72, doc.y);
        doc.moveDown(0.2);
      } else if (p.clause_reference && p.clause_reference !== 'None') {
        doc.font('Helvetica-Oblique').fontSize(8.5).fillColor(COLORS.muted)
          .text(`Reference: ${p.clause_reference}`, 72, doc.y);
        doc.moveDown(0.2);
      } else {
        doc.font('Helvetica-Oblique').fontSize(8.5).fillColor(COLORS.muted)
          .text('Source reference unavailable.', 72, doc.y);
        doc.moveDown(0.2);
      }

      // Supporting text / contractual evidence
      const suppText = p.supporting_text || p.details;
      if (suppText) {
        doc.font('Helvetica').fontSize(8.5).fillColor(COLORS.text)
          .text(`Contractual Evidence: "${truncateAtWord(suppText, 280)}"`, 72, doc.y, { width: doc.page.width - 132 });
        doc.moveDown(0.2);
      }

      // Missing elements
      const missingEls = p.missing_elements;
      if (missingEls && (Array.isArray(missingEls) ? missingEls.length > 0 : String(missingEls).trim().length > 0)) {
        const missingStr = Array.isArray(missingEls) ? missingEls.join('; ') : String(missingEls);
        doc.font('Helvetica-Bold').fontSize(8.5).fillColor(COLORS.danger)
          .text(`Missing Elements: `, 72, doc.y, { continued: true });
        doc.font('Helvetica').fontSize(8.5).fillColor(COLORS.text)
          .text(missingStr, { width: doc.page.width - 132 });
        doc.moveDown(0.2);
      }

      // Commercial & Legal Significance
      const commImpact = p.commercial_significance || p.commercial_legal_impact;
      if (commImpact) {
        doc.font('Helvetica-Bold').fontSize(8.5).fillColor(COLORS.primary)
          .text(`Commercial & Legal Significance: `, 72, doc.y, { continued: true });
        doc.font('Helvetica').fontSize(8.5).fillColor(COLORS.text)
          .text(commImpact, { width: doc.page.width - 132 });
        doc.moveDown(0.2);
      }

      if (p.why_it_matters) {
        doc.font('Helvetica').fontSize(8.5).fillColor(COLORS.text)
          .text(`Why it matters: ${p.why_it_matters}`, 72, doc.y, { width: doc.page.width - 132 });
        doc.moveDown(0.2);
      }

      if (p.statutory_note?.note) {
        doc.font('Helvetica').fontSize(8.5).fillColor(COLORS.secondary)
          .text(`Legal note: ${p.statutory_note.note}${p.statutory_note.verify_with_lawyer ? ' (verify with counsel)' : ''}`, 72, doc.y, { width: doc.page.width - 132 });
        doc.moveDown(0.2);
      }

      // Recommendation
      if (p.recommendation) {
        doc.font('Helvetica-Bold').fontSize(8.5).fillColor(COLORS.success)
          .text(`Recommendation: `, 72, doc.y, { continued: true });
        doc.font('Helvetica').fontSize(8.5).fillColor(COLORS.text)
          .text(p.recommendation, { width: doc.page.width - 132 });
        doc.moveDown(0.2);
      }

      doc.moveDown(0.3);
    });
  }

  // ─── 5. Key Clauses
  if (analysis?.clauses?.length > 0) {
    smartPageBreak(doc, 180);
    sectionTitle(doc, `Key Clauses & Structural Elements (${analysis.clauses.length})`);

    analysis.clauses.forEach((c, i) => {
      ensureSpace(doc, 85);
      const rawHeading = String(c.originalHeading || c.original_heading || c.sectionTitle || c.section_title || '').trim();
      const cleanedHeading = rawHeading.replace(/^\s*\d+(?:\.\d+)*[.)]?\s*/, '').replace(/^[—–\-:\s]+/, '').trim();
      const validHeading = cleanedHeading && !rawHeading.toLowerCase().startsWith('document header')
        && cleanedHeading.length <= 85 && !/[.;!?]$/.test(cleanedHeading) && !cleanedHeading.includes('@')
        ? (cleanedHeading === cleanedHeading.toUpperCase()
          ? cleanedHeading.toLowerCase().replace(/\b\w/g, (ch) => ch.toUpperCase())
          : cleanedHeading)
        : null;
      const clauseLabel = validHeading || c.clauseName || c.clause_name ||
        (c.clauseType || c.clause_type || 'Unknown').replace(/_/g, ' ').replace(/\b\w/g, (l) => l.toUpperCase());
      const clauseStatus = c.status || c.classificationStatus || c.classification_status || '';
      const rawSec = String(c.section || '');
      const secUpper = rawSec.toUpperCase();

      let secDisplay = '';
      let secType = c.sectionType || 'SUBSTANTIVE';
      let secSignif = c.significance || c.legalSignificance || c.legal_significance || '';

      if (secUpper === 'PREAMBLE' || (c.clauseType || '').toLowerCase() === 'preamble') {
        secDisplay = 'Preamble';
        secType = 'STRUCTURAL';
        secSignif = secSignif || 'INFORMATIONAL';
      } else if (secUpper.startsWith('SCHEDULE') || (c.clauseType || '').toLowerCase() === 'schedule_doc') {
        secDisplay = rawSec;
        secType = 'SCHEDULE';
        secSignif = secSignif || 'INFORMATIONAL';
      } else if (rawSec) {
        secDisplay = `Section ${rawSec}`;
      }

      const metaParts = c.page ? [`Page ${c.page}`] : [];
      if (secDisplay) metaParts.push(c.parentSectionId ? `${secDisplay} (Parent §${c.parentSectionId})` : secDisplay);
      if (c.labels?.length) metaParts.push(`Labels: ${c.labels.map((label) => label.replaceAll('_', ' ')).join(', ')}`);
      if (typeof c.confidence === 'number') metaParts.push(`Confidence: ${Math.round(c.confidence * 100)}%`);
      if (c.evidenceStatus) metaParts.push(`Evidence: ${c.evidenceStatus.replaceAll('_', ' ')}`);
      if (clauseStatus) metaParts.push(`Status: ${clauseStatus}`);
      if (secSignif) metaParts.push(`Significance: ${secSignif}`);
      if (secType) metaParts.push(`Type: ${secType}`);

      doc.font('Helvetica-Bold').fontSize(10).fillColor(COLORS.secondary)
        .text(`${i + 1}. ${clauseLabel}`, 60, doc.y);
      doc.font('Helvetica').fontSize(8).fillColor(COLORS.muted)
        .text(metaParts.join(' | '), 60, doc.y);
      doc.moveDown(0.25);

      const textToShow = truncateAtWord(c.text || c.clauseText || '', 360);
      if (textToShow) {
        doc.font('Helvetica').fontSize(8.5).fillColor(COLORS.text)
        .text(textToShow, 60, doc.y, { width: doc.page.width - 120, align: 'justify' });
      }
      doc.moveDown(0.6);
    });
  }

  // ─── 6. Important Dates & Deadlines
  const structuredDates = (analysis?.structuredDates && analysis.structuredDates.length > 0)
    ? analysis.structuredDates
    : null;

  if (structuredDates || analysis?.summary?.importantDates?.length > 0) {
    smartPageBreak(doc, 180);
    sectionTitle(doc, 'Important Dates & Deadlines');

    if (structuredDates && structuredDates.length > 0) {
      structuredDates.forEach((d) => {
        ensureSpace(doc, 50);
        const durStr = (d.date_type === 'MILESTONE' || !d.duration || !d.unit)
          ? (d.value || d.date_text || d.original_text)
          : `${d.duration} ${d.unit}`;
        const eventStr = (d.date_type === 'MILESTONE')
          ? 'Project Milestone Target'
          : (d.event || d.date_type || 'Contractual Date / Period');
        const partyStr = d.responsible_party ? ` | Responsible: ${d.responsible_party}` : '';
        const clauseStr = d.clause_reference ? ` | ${d.clause_reference}` : (d.section ? ` | Section ${d.section}` : '');
        const pageStr = d.page ? ` | Page ${d.page}` : '';

        doc.font('Helvetica-Bold').fontSize(9.5).fillColor(COLORS.text)
          .text(`• ${durStr} — ${eventStr}`, 60, doc.y);
        doc.font('Helvetica').fontSize(8).fillColor(COLORS.muted)
          .text(`  ${partyStr}${clauseStr}${pageStr}`.trim().replace(/^\|\s*/, ''), 70, doc.y);
        if (d.original_supporting_text && d.original_supporting_text !== durStr) {
          doc.moveDown(0.1);
          const excerpt = truncateAtWord(d.original_supporting_text, 180);
          doc.font('Helvetica-Oblique').fontSize(8).fillColor(COLORS.muted)
            .text(`  "${excerpt}"`, 70, doc.y, { width: doc.page.width - 130 });
        }
        doc.moveDown(0.3);
      });
    } else {
      analysis.summary.importantDates.forEach((d) => {
        ensureSpace(doc, 40);
        doc.font('Helvetica-Bold').fontSize(9.5).fillColor(COLORS.text).text(`• ${d.date || d.date_text || d}`, 60, doc.y);
        if (d.description || d.citation) {
          doc.font('Helvetica').fontSize(8.5).fillColor(COLORS.muted).text(`  ${d.description || d.citation}`, 60, doc.y);
        }
        doc.moveDown(0.3);
      });
    }
  }

  // ─── 7. Parties Identified
  if (analysis?.parties?.length > 0) {
    ensureSpace(doc, 140);
    sectionTitle(doc, 'Parties Identified');
    analysis.parties.forEach((p, idx) => {
      ensureSpace(doc, 80);
      const roleStr = (p.role || 'PARTY').toUpperCase();
      doc.font('Helvetica-Bold').fontSize(11).fillColor(COLORS.primary)
        .text(`${idx + 1}. ${p.name} — ${roleStr}`, 60, doc.y);
      doc.moveDown(0.2);
      if (p.address) {
        doc.font('Helvetica').fontSize(9).fillColor(COLORS.text)
          .text(`Address: ${p.address}`, 75, doc.y, { width: doc.page.width - 135 });
        doc.moveDown(0.2);
      }
      if (p.email) {
        doc.font('Helvetica').fontSize(9).fillColor(COLORS.text)
          .text(`Notice Email: ${p.email}`, 75, doc.y);
        doc.moveDown(0.2);
      }
      if (p.signatoryName) {
        doc.font('Helvetica').fontSize(9).fillColor(COLORS.muted)
          .text(`Signatory: ${p.signatoryName}${p.signatoryTitle ? ` (${p.signatoryTitle})` : ''}`, 75, doc.y);
        doc.moveDown(0.2);
      }
      doc.moveDown(0.4);
    });
  }

  // ─── 8. Financial Terms & Payment Schedule
  const finances = (analysis?.structuredFinances && analysis.structuredFinances.length > 0)
    ? analysis.structuredFinances
    : [];

  if (finances.length > 0) {
    ensureSpace(doc, 140);
    sectionTitle(doc, 'Financial Terms & Payment Schedule');
    finances.forEach((f) => {
      ensureSpace(doc, 45);
      const termType = f.term_type || f.termType;
      const originalText = f.original_text || f.originalText || '';
      const amountStr = f.currency && f.amount ? `${f.currency} ${f.amount.toLocaleString('en-IN')}` : originalText;
      const pct = f.percentage ? ` (${f.percentage})` : '';
      const trigger = (f.trigger_event || f.triggerEvent) ? ` — ${f.trigger_event || f.triggerEvent}` : '';

      if (termType === 'TOTAL_CONTRACT_VALUE') {
        doc.font('Helvetica-Bold').fontSize(10).fillColor(COLORS.text)
          .text(`• Total Contract Value: ${amountStr}`, 60, doc.y);
      } else if (termType === 'MILESTONE_PAYMENT' || termType === 'INSTALLMENT') {
        doc.font('Helvetica').fontSize(9.5).fillColor(COLORS.text)
          .text(`• Milestone Payment: ${amountStr}${pct}${trigger}`, 60, doc.y, { width: doc.page.width - 120 });
      } else if (['RECURRING_PAYMENT', 'PENALTY', 'LIABILITY_CAP'].includes(termType)) {
        const label = { RECURRING_PAYMENT: 'Recurring payment', PENALTY: 'Penalty', LIABILITY_CAP: 'Liability cap' }[termType];
        const reference = [f.frequency, f.section && `Clause ${f.section}`, f.page && `page ${f.page}`].filter(Boolean).join(', ');
        doc.font('Helvetica').fontSize(9.5).fillColor(COLORS.text)
          .text(`• ${label}: ${amountStr}${reference ? ' (' + reference + ')' : ''}`, 60, doc.y, { width: doc.page.width - 120 });
      } else if (termType === 'PAYMENT_DEADLINE') {
        doc.font('Helvetica').fontSize(9.5).fillColor(COLORS.text)
          .text(`• Payment Deadline: ${originalText || 'Source text unavailable.'}`, 60, doc.y, { width: doc.page.width - 120 });
      } else {
        doc.font('Helvetica').fontSize(9.5).fillColor(COLORS.text)
          .text(`• ${amountStr}${trigger}`, 60, doc.y, { width: doc.page.width - 120 });
      }
      doc.moveDown(0.3);
    });
  }

  // ─── 9. Key Obligations
  const structuredObligations = (analysis?.structuredObligations && analysis.structuredObligations.length > 0)
    ? analysis.structuredObligations
    : null;

  if (structuredObligations || analysis?.summary?.obligations?.length > 0) {
    ensureSpace(doc, 120);
    sectionTitle(doc, 'Key Contractual Obligations');

    if (structuredObligations && structuredObligations.length > 0) {
      structuredObligations.forEach((o) => {
        ensureSpace(doc, 50);
        const party = o.responsible_party || o.party || 'Party unspecified in passage';
        const action = o.action || o.action_required || o.obligation || '';
        const deadline = o.deadline;
        const ref = o.source_clause || (o.section_reference ? `Section ${o.section_reference}` : '');
        const evidence = o.supporting_evidence || o.supporting_text || '';

        doc.font('Helvetica-Bold').fontSize(9.5).fillColor(COLORS.text)
          .text(`• [${party}] ${action}`, 60, doc.y, { width: doc.page.width - 120 });
        const details = [o.modality, deadline, o.frequency, o.triggering_event,
          ref && `Clause ${ref}`, o.source_page && `page ${o.source_page}`].filter(Boolean);
        if (details.length) doc.font('Helvetica').fontSize(8).fillColor(COLORS.muted)
          .text(details.join(' · '), 70, doc.y, { width: doc.page.width - 130 });

        if (evidence) {
          doc.moveDown(0.1);
          const excerpt = o.obligation_id ? evidence : truncateAtWord(evidence, 180);
          doc.font('Helvetica-Oblique').fontSize(8).fillColor(COLORS.muted)
            .text(`  Evidence: "${excerpt}"`, 70, doc.y, { width: doc.page.width - 130 });
        }
        doc.moveDown(0.3);
      });
    } else {
      analysis.summary.obligations.forEach((o) => {
        ensureSpace(doc, 35);
        doc.font('Helvetica').fontSize(9.5).fillColor(COLORS.text).text(`• ${o}`, 60, doc.y, { width: doc.page.width - 120 });
        doc.moveDown(0.3);
      });
    }
  }

  // ─── 10. Chat History & Citations — only add page if there IS chat content
  const chatMessages = visibleChatMessages(messagesForConversation(chat?.messages), documentId);
  if (chatMessages.length > 0) {
    smartPageBreak(doc, 200);
    sectionTitle(doc, `AI Q&A History (${chatMessages.length} messages)`);

    chatMessages.forEach((m, i) => {
      ensureSpace(doc, 100);
      if (m.role === 'user') {
        doc.font('Helvetica-Bold').fontSize(10).fillColor(COLORS.primary).text(`Q${Math.floor(i / 2) + 1}: ${m.content}`, 60, doc.y, { width: doc.page.width - 120 });
        doc.moveDown(0.4);
      } else {
        doc.font('Helvetica').fontSize(10).fillColor(COLORS.text).text(`A: ${m.content}`, 60, doc.y, { width: doc.page.width - 120 });
        if (m.queryType || m.routedPath) {
          doc.moveDown(0.2);
          doc.font('Helvetica-Oblique').fontSize(8).fillColor(COLORS.muted).text(`[Intent: ${m.queryType || 'n/a'} | Path: ${m.routedPath || 'n/a'}]`, 60, doc.y);
        }
        if (m.citations?.length > 0) {
          doc.moveDown(0.3);
          doc.font('Helvetica-Bold').fontSize(8).fillColor(COLORS.secondary).text(`Citations (${m.citations.length}):`, 60, doc.y);
          m.citations.forEach((c) => {
            const reference = [c.page_number ? `Page ${c.page_number}` : null, c.section_title]
              .filter(Boolean).join(' · ') || (c.chunk_index == null ? c.chunk_id : `Passage ${c.chunk_index + 1}`);
            doc.font('Helvetica').fontSize(8).fillColor(COLORS.muted)
              .text(`  • ${reference}: "${truncateAtWord(c.source_excerpt || '', 120)}"`, 60, doc.y, { width: doc.page.width - 120 });
            doc.moveDown(0.2);
          });
        }
        doc.moveDown(0.6);
      }
    });
  }

  // ─── 11. Legal Disclaimer — always present but on same page if space allows
  const disclaimer = localizedDisclaimer[language] || (risk?.disclaimer) ||
    'LegalMind AI generated this report for document review. Consult a qualified legal professional for legal advice before acting on its findings.';
  const disclaimerHeight = doc.font('Helvetica').fontSize(10)
    .heightOfString(disclaimer, { width: doc.page.width - 120, lineGap: 3 });
  ensureSpace(doc, 66 + disclaimerHeight);
  sectionTitle(doc, 'Legal Disclaimer');
  doc.font('Helvetica').fontSize(10).fillColor(COLORS.muted)
    .text(disclaimer, 60, doc.y, { width: doc.page.width - 120, align: 'justify', lineGap: 3 });

  // ─── Footer: page numbers on all buffered pages
  // Note: temporarily set bottom margin to 0 and lineBreak: false so PDFKit does not overflow and add blank pages!
  const range = doc.bufferedPageRange();
  for (let i = 0; i < range.count; i++) {
    doc.switchToPage(i);
    const oldBottomMargin = doc.page.margins.bottom;
    doc.page.margins.bottom = 0;
    doc
      .font('Helvetica')
      .fontSize(8)
      .fillColor(COLORS.muted)
      .text(
        `Page ${i + 1} of ${range.count}  |  LegalMind AI Report  |  Generated ${new Date().toLocaleDateString()}`,
        50,
        doc.page.height - 35,
        { align: 'center', width: doc.page.width - 100, lineBreak: false },
      );
    doc.page.margins.bottom = oldBottomMargin;
  }

  const written = pipeline(doc, fs.createWriteStream(filePath));
  doc.end();
  await written;

  const stat = fs.statSync(filePath);
  return {
    filePath,
    fileSize: stat.size,
  };
}

async function listUserReports(userId) {
  return Report.find({ userId }).populate('documentId', 'originalName documentType').sort({ createdAt: -1 });
}

async function downloadReport(reportId, userId) {
  if (!reportId || !mongoose.Types.ObjectId.isValid(reportId)) {
    throw { status: 400, message: 'Invalid report ID format.' };
  }
  const report = await Report.findById(reportId);
  if (!report) throw { status: 404, message: 'Report not found.' };
  if (String(report.userId) !== String(userId)) throw { status: 403, message: 'Access denied.' };
  if (report.claimValidationApplied !== true) {
    throw { status: 409, message: 'Generate a new report to apply the current Q&A validation.' };
  }
  if (!fs.existsSync(report.filePath)) throw { status: 404, message: 'Report file missing.' };

  report.downloadCount += 1;
  await report.save();

  return report;
}

async function deleteReport(reportId, userId) {
  if (!reportId || !mongoose.Types.ObjectId.isValid(reportId)) {
    throw { status: 400, message: 'Invalid report ID format.' };
  }
  const report = await Report.findById(reportId);
  if (!report) throw { status: 404, message: 'Report not found.' };
  if (String(report.userId) !== String(userId)) throw { status: 403, message: 'Access denied.' };

  if (fs.existsSync(report.filePath)) {
    const { isPathInsideDirectory } = require('./document.service');
    if (isPathInsideDirectory(REPORTS_DIR, report.filePath)) {
      fs.unlinkSync(report.filePath);
    }
  }
  await Report.findByIdAndDelete(reportId);
  return { success: true };
}

module.exports = {
  generateDocumentReport,
  renderReportPdf,
  listUserReports,
  downloadReport,
  deleteReport,
  validateCrossReportConsistency,
  detectDocumentCategory,
  CATEGORY_SECTION_MAPS,
};
