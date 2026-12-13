import { useState } from 'react';
import {
  ArrowUpRight, Check, CheckCircle2, FileText, Layers3, ListChecks, MessageSquareText, ScanText, ShieldAlert,
} from 'lucide-react';

const findings = [
  { id: 'liability', section: '12.3', title: 'Uncapped supplier liability', type: 'Liability', level: 'High',
    source: 'The Supplier’s liability under this Agreement shall be unlimited.',
    insight: 'This clause leaves the supplier’s exposure without an express monetary cap.' },
  { id: 'payment', section: '4.2', title: 'Extended payment window', type: 'Financial', level: 'Medium',
    source: 'Undisputed invoices are payable within sixty days of receipt.',
    insight: 'The sixty-day payment window may affect cash flow. It begins when an undisputed invoice is received.' },
  { id: 'confidentiality', section: '7.1', title: 'One-way confidentiality', type: 'Confidentiality', level: 'Medium',
    source: 'Only the Supplier is required to protect the other party’s Confidential Information.',
    insight: 'This provision assigns the confidentiality duty to the supplier alone.' },
  { id: 'termination', section: '10.2', title: 'Early termination right', type: 'Termination', level: 'High',
    source: 'The Customer may terminate for convenience on ten days’ written notice.',
    insight: 'The customer can exit for convenience with ten days’ written notice.' },
];

const views = [
  { id: 'risk', name: 'Risks', Icon: ShieldAlert },
  { id: 'clauses', name: 'Clauses', Icon: Layers3 },
  { id: 'summary', name: 'Summary', Icon: FileText },
  { id: 'chat', name: 'Evidence chat', Icon: MessageSquareText },
];

function RiskScore() {
  return (
    <div className="lm-preview-score">
      <div className="lm-score-dial" aria-label="Illustrative risk score 74 out of 100"><strong>74</strong></div>
      <div><span>Illustrative risk score</span><strong>High risk</strong></div>
    </div>
  );
}

export function LandingProductPreview() {
  const [view, setView] = useState('risk');
  const source = view === 'chat' ? findings[1] : findings[0];

  return (
    <div className="lm-preview-wrap">
      <figure className="lm-preview" aria-labelledby="lm-preview-caption">
        <figcaption className="lm-preview-bar" id="lm-preview-caption">
          <span><FileText size={15} aria-hidden="true" /> Agreement review</span>
          <span className="lm-sample-tag">Illustrative preview</span>
        </figcaption>
        <div className="lm-preview-tabs" role="group" aria-label="Preview views">
          {views.map(({ id, name, Icon }) => (
            <button key={id} type="button" aria-pressed={view === id} aria-controls="lm-preview-view" onClick={() => setView(id)}>
              <Icon size={15} aria-hidden="true" /> {name}
            </button>
          ))}
        </div>
        <div className="lm-preview-body" id="lm-preview-view" aria-live="polite">
          <div className="lm-preview-document">
            <div className="lm-file-label"><ScanText size={14} aria-hidden="true" /> Original document</div>
            <div className="lm-document-page">
              <span className="lm-paper-heading">Sample agreement</span>
              <div className="lm-paper-lines" aria-hidden="true"><i /><i /><i /></div>
              <small>Section {source.section}</small>
              <p>{source.source}</p>
              <div className="lm-paper-lines lm-paper-lines-short" aria-hidden="true"><i /><i /></div>
            </div>
          </div>
          <div className="lm-preview-analysis">
            {view === 'risk' && (
              <>
                <RiskScore />
                <ul className="lm-preview-list">
                  {[findings[0], findings[3]].map((finding) => (
                    <li key={finding.id}><span className="lm-risk-dot" /><span><strong>{finding.title}</strong><small>Section {finding.section}</small></span></li>
                  ))}
                </ul>
              </>
            )}
            {view === 'clauses' && (
              <>
                <div className="lm-preview-view-title"><ListChecks size={15} aria-hidden="true" /> Detected clauses</div>
                <ul className="lm-preview-list">
                  {[findings[0], findings[1], findings[2]].map((finding) => (
                    <li key={finding.id}><Layers3 size={14} aria-hidden="true" /><span><strong>{finding.type}</strong><small>Section {finding.section}</small></span></li>
                  ))}
                </ul>
              </>
            )}
            {view === 'summary' && (
              <>
                <div className="lm-preview-view-title"><FileText size={15} aria-hidden="true" /> Sample summary</div>
                <p className="lm-chat-answer">{source.insight}</p>
              </>
            )}
            {view === 'chat' && (
              <>
                <div className="lm-preview-view-title"><MessageSquareText size={15} aria-hidden="true" /> Sample answer</div>
                <p className="lm-chat-question">When is payment due?</p>
                <p className="lm-chat-answer">{source.insight}</p>
              </>
            )}
            <div className="lm-preview-citation"><Check size={13} aria-hidden="true" /> Source · Section {source.section}</div>
          </div>
        </div>
        <div className="lm-preview-status">
          <span><CheckCircle2 size={14} aria-hidden="true" /> Processing complete</span>
          <span>Sample document</span>
        </div>
      </figure>
    </div>
  );
}

export function LandingRiskPreview() {
  const [selected, setSelected] = useState(findings[0].id);
  const current = findings.find((finding) => finding.id === selected);
  const high = findings.filter((finding) => finding.level === 'High').length;
  const medium = findings.length - high;

  return (
    <div className="lm-risk-console">
      <div className="lm-console-bar">
        <span><ShieldAlert size={17} aria-hidden="true" /> Review findings</span>
        <span className="lm-sample-tag">Illustrative data</span>
      </div>
      <div className="lm-risk-grid">
        <div className="lm-risk-list">
          <div className="lm-risk-breakdown">
            <span>Sample risk breakdown</span>
            <div className="lm-risk-meter" role="img" aria-label={`${high} high-risk findings and ${medium} medium-risk findings`}>
              <span style={{ flex: high }} /><span style={{ flex: medium }} />
            </div>
            <div className="lm-risk-legend"><span><i />{high} high</span><span><i />{medium} medium</span></div>
          </div>
          <div className="lm-risk-options" role="group" aria-label="Sample findings">
            {findings.map((finding) => (
              <button key={finding.id} type="button" aria-pressed={selected === finding.id}
                aria-controls="lm-risk-evidence" onClick={() => setSelected(finding.id)}>
                <span><strong>{finding.title}</strong><small>{finding.type} · Section {finding.section}</small></span>
                <span className={`lm-severity lm-severity-${finding.level.toLowerCase()}`}>{finding.level}</span>
              </button>
            ))}
          </div>
        </div>
        <div className="lm-risk-evidence" id="lm-risk-evidence" aria-live="polite">
          <p className="lm-kicker"><span /> Source evidence</p>
          <h3>{current.title}</h3>
          <blockquote>“{current.source}”</blockquote>
          <p className="lm-source-reference"><ArrowUpRight size={15} aria-hidden="true" /> Sample agreement · Section {current.section}</p>
          <div className="lm-risk-interpretation"><strong>Sample insight</strong><p>{current.insight}</p></div>
        </div>
      </div>
    </div>
  );
}
