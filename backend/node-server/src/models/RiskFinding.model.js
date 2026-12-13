// ============================================================
// RiskFinding Model
// ============================================================
const mongoose = require('mongoose');

const SourceEvidenceSchema = new mongoose.Schema({
  document_id: String,
  chunk_id: String,
  vector_chunk_id: String,
  clause_id: String,
  clause_number: String,
  sentence_id: String,
  page_number: Number,
  section_title: String,
  source_excerpt: String,
  source_language: String,
  char_start: Number,
  char_end: Number,
  surrounding_context: [String],
}, { _id: false });

const FlaggedClauseSchema = new mongoose.Schema(
  {
    clauseType:         { type: String, required: true },
    clauseText:         { type: String, default: "" },
    riskLevel: {
      type:     String,
      enum:     ['informational', 'low', 'medium', 'high', 'critical'],
      required: true,
    },
    riskScore:          { type: Number, required: true },
    scoreContribution:  { type: Number, default: 0 },
    riskTitle:          { type: String, default: null },
    reason:             { type: String, required: true },
    contractualConcern: { type: String, default: null },
    commercialImpact:   { type: String, default: null },
    severityRationale:  { type: String, default: null },
    suggestion:         { type: String, default: null },
    originalWording:    { type: String, default: null },
    identifiedConcern:  { type: String, default: null },
    potentialImpact:    { type: String, default: null },
    suggestedImprovement: { type: String, default: null },
    evidence:           { type: String, default: null },
    riskId:              String,
    riskType:            String,
    riskCategory:        String,
    category:            String,
    clauseLabels:        [String],
    sourceEvidence:      [SourceEvidenceSchema],
    affectedParty:       String,
    affectedPartyRole:   String,
    evidenceValidation: mongoose.Schema.Types.Mixed,
    contradictionStatus: String,
    scoreReason: String,
    confidenceLevel:     String,
    validationStatus:    String,
    ruleIds:             [String],
    ruleVersions:        Object,
    conditions:          [String],
    exceptions:          [String],
    assumptions:         [String],
    detectionMethods:    [String],
    severityFactors:     Object,
    absenceAssessment:   Object,
    suggestedRevision:   String,
    clarificationQuestions: [String],
    requiresLegalReview: Boolean,
    analysisVersion:     String,
    createdAt:           Date,
    ruleId:             { type: String, default: null },
    confidence:         { type: Number, default: null },
    partyPerspective:   { type: String, default: null },
    legalNote:          { type: String, default: null },
    statutoryBasis:     { type: String, default: null },
    page:               { type: Number, default: null },
    section:            { type: String, default: null },
  },
  { _id: false }
);

const RiskCategorySchema = new mongoose.Schema(
  {
    category: {
      type: String,
      enum: [
        'financial', 'payment', 'termination', 'liability', 'indemnity', 'indemnification',
        'confidentiality', 'data_privacy', 'cybersecurity', 'intellectual_property',
        'employment', 'compliance', 'regulatory', 'contractual', 'operational',
        'dispute_resolution', 'dispute_litigation', 'jurisdiction', 'performance',
        'penalty', 'property', 'governance', 'fraud_misrepresentation', 'procedural',
        'statutory', 'non_compete', 'other',
      ],
      required: true,
    },
    score:       { type: Number, required: true },
    weight:      { type: Number, required: true },
    description: { type: String, default: null  },
  },
  { _id: false }
);

const RiskFindingSchema = new mongoose.Schema(
  {
    documentId: {
      type:     mongoose.Schema.Types.ObjectId,
      ref:      'Document',
      required: true,
      unique:   true, // ← auto-creates index
    },

    userId: {
      type:     mongoose.Schema.Types.ObjectId,
      ref:      'User',
      required: true,
    },

    overallRiskScore: {
      type:     Number,
      default:  null,
      min:      0,
      max:      100,
    },

    overallRiskLevel: {
      type:     String,
      enum:     ['informational', 'low', 'medium', 'high', 'critical'],
      required: true,
    },
    sourceRevision: String,
    analysisStatus:     String,
    analysisVersion:    String,
    analysisStages:     Object,
    limitations:        [String],
    extractionCoverage: Object,
    categoryCounts:     Object,
    providerCalls:      Number,
    overallSubScores: { type: Object, default: {} },
    overallPerspective: { type: String, default: null },

    riskCategories: { type: [RiskCategorySchema],  default: [] },
    flaggedClauses: { type: [FlaggedClauseSchema], default: [] },

    riskSummary:   { type: String, default: null },
    totalFlagged:  { type: Number, default: 0    },
    criticalCount: { type: Number, default: 0    },
    highCount:     { type: Number, default: 0    },
    mediumCount:   { type: Number, default: 0    },
    lowCount:      { type: Number, default: 0    },
  },
  {
    timestamps: true,
    toJSON:     { virtuals: true },
    toObject:   { virtuals: true },
  }
);

// ── Indexes ───────────────────────────────────────────────
// documentId index auto-created by unique:true — do NOT repeat it
RiskFindingSchema.index({ userId: 1 });
RiskFindingSchema.index({ overallRiskLevel: 1 });
RiskFindingSchema.index({ overallRiskScore: -1 });

module.exports = mongoose.model('RiskFinding', RiskFindingSchema);
