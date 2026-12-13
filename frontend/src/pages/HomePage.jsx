import { useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import {
  ArrowRight, BadgeCheck, Braces, CalendarClock, Check, Cpu, Database, FileSearch, FileText, Fingerprint,
  GitBranch, Landmark, Languages, Layers3, LockKeyhole, Menu, MessageSquareText, ScanText, Server,
  ShieldCheck, ShieldAlert, Sparkles, X,
} from 'lucide-react';
import { useAuth } from '../context/AuthContext';
import ThemeToggle from '../components/ThemeToggle';
import { LandingProductPreview, LandingRiskPreview } from '../components/LandingProductPreview';

const navigation = [
  ['home', 'Home'], ['features', 'Features'], ['how-it-works', 'How It Works'],
  ['technology', 'Technology'], ['security', 'Security'], ['about', 'About'],
];

const trust = [
  [BadgeCheck, 'Evidence-Based AI Analysis'],
  [Landmark, 'Indian Legal Intelligence'],
  [LockKeyhole, 'Secure Document Processing'],
];

const capabilities = [
  [Landmark, 'Indian Legal NLP'], [ShieldAlert, 'AI Risk Intelligence'], [BadgeCheck, 'Evidence Verification'],
  [Languages, 'Multilingual Processing'], [LockKeyhole, 'Secure Document Management'],
];

const features = [
  [FileSearch, 'Intelligent Document Analysis', 'Turn PDFs, DOCX files and text into a structured view of key terms, parties and dates.'],
  [ShieldAlert, 'AI-Powered Risk Detection', 'Surface financial, contractual, legal and operational risks with the relevant source passages.'],
  [Layers3, 'Advanced Clause Intelligence', 'Identify clause types and see where several topics overlap in the same provision.'],
  [MessageSquareText, 'Evidence-Based AI Chat', 'Ask questions about a document and trace the answers back to the original text.'],
  [CalendarClock, 'Obligation Intelligence', 'Find responsibilities, payment dates, notice periods and other commitments.'],
  [BadgeCheck, 'Citation Verification', 'Check material claims against original passages and see where support is insufficient.'],
];

const workflow = [
  ['Upload a document', 'Start with a PDF, DOCX or TXT file.'],
  ['Extract text and run OCR', 'Read digital text and use OCR for eligible scanned pages.'],
  ['Detect language and classify', 'Identify the language and document category.'],
  ['Analyze with InLegalBERT', 'Add context to eligible English passages when enabled.'],
  ['Identify entities and clauses', 'Locate parties, terms and provisions in their source context.'],
  ['Evaluate legal risks', 'Surface potential risks and the text behind them.'],
  ['Index passages for search', 'Generate Gemini embeddings and store them in Qdrant.'],
  ['Run document AI agents', 'LangGraph routes questions to the relevant analysis agents.'],
  ['Verify evidence and citations', 'Check material claims against their original passages.'],
  ['Review insights and reports', 'Review the findings and export a PDF analysis report.'],
];

const technologies = [
  [Cpu, 'InLegalBERT', 'Adds contextual representations for eligible original English passages.'],
  [GitBranch, 'LangGraph', 'Routes document questions and coordinates evidence and validation steps.'],
  [Sparkles, 'Gemini', 'Generates structured answers and the embeddings used for retrieval.'],
  [ScanText, 'Qdrant', 'Retrieves relevant passages within the authorized document index.'],
  [Server, 'FastAPI', 'Runs text extraction, analysis, indexing and the document assistant.'],
  [Database, 'MongoDB', 'Stores application records including analysis, chat history and report metadata.'],
];

const security = [
  [Fingerprint, 'Authentication and role checks', 'Protected routes require an authenticated session. Admin actions have separate role checks.'],
  [LockKeyhole, 'Document ownership and revision scope', 'The application checks document access and applies the authorized document and index scope to retrieval.'],
  [ShieldCheck, 'Evidence checks before release', 'Answers require supported claims and original source references. Unsupported claims are withheld.'],
  [Braces, 'Bounded processing', 'The document assistant applies retrieval, retry and time limits. Internal processing requests require an API key.'],
];

function Brand({ onClick }) {
  return (
    <a className="lm-brand" href="#home" onClick={onClick}>
      <img className="lm-brand-symbol" src={`${import.meta.env.BASE_URL}favicon.svg`} width="34" height="34" alt="" />
      <span>LegalMind <em>AI</em></span>
    </a>
  );
}

function PrimaryAction({ to, loading, children, compact = false, onClick }) {
  const className = `lm-button lm-button-primary${compact ? ' lm-button-compact' : ''}`;
  if (loading) return <span className={className} role="status">Checking session…</span>;
  return <Link className={className} to={to} onClick={onClick}>{children}<ArrowRight size={16} aria-hidden="true" /></Link>;
}

function LandingNav({ authenticated, loading, destination }) {
  const [open, setOpen] = useState(false);
  const toggle = useRef(null);
  const close = () => setOpen(false);

  function handleKeyDown(event) {
    if (event.key === 'Escape' && open) {
      close();
      toggle.current?.focus();
    }
  }

  return (
    <nav className="lm-nav" aria-label="Main navigation" onKeyDown={handleKeyDown}>
      <div className="lm-container lm-nav-inner">
        <Brand onClick={close} />
        <div className="lm-nav-links">
          {navigation.map(([id, label]) => <a href={`#${id}`} key={id}>{label}</a>)}
        </div>
        <div className="lm-nav-actions">
          <ThemeToggle className="lm-theme-toggle" />
          <div className="lm-desktop-auth">
            {!authenticated && !loading && <Link className="lm-login" to="/login">Login</Link>}
            <PrimaryAction to={destination} loading={loading} compact>{authenticated ? 'Open workspace' : 'Get Started'}</PrimaryAction>
          </div>
          <button type="button" className="lm-nav-toggle" ref={toggle} aria-expanded={open}
            aria-controls="lm-mobile-menu" aria-label={open ? 'Close navigation' : 'Open navigation'} onClick={() => setOpen(!open)}>
            {open ? <X size={22} aria-hidden="true" /> : <Menu size={22} aria-hidden="true" />}
          </button>
        </div>
      </div>
      <div className="lm-mobile-menu" id="lm-mobile-menu" hidden={!open}>
        <div className="lm-container">
          {navigation.map(([id, label]) => <a href={`#${id}`} key={id} onClick={close}>{label}</a>)}
          <div className="lm-mobile-auth">
            {!authenticated && !loading && <Link className="lm-button lm-button-secondary" to="/login" onClick={close}>Login</Link>}
            <PrimaryAction to={destination} loading={loading} compact onClick={close}>{authenticated ? 'Open workspace' : 'Get Started'}</PrimaryAction>
          </div>
        </div>
      </div>
    </nav>
  );
}

function SectionHeading({ id, kicker, title, children }) {
  return (
    <div className="lm-section-heading">
      <p className="lm-kicker"><span />{kicker}</p>
      <h2 id={id}>{title}</h2>
      {children && <p className="lm-section-copy">{children}</p>}
    </div>
  );
}

function LandingFooter({ destination, authenticated }) {
  return (
    <footer className="lm-footer">
      <div className="lm-container">
        <div className="lm-footer-grid">
          <div className="lm-footer-brand">
            <Brand />
            <p>Agentic legal document intelligence and risk analysis for professionals, teams and researchers.</p>
          </div>
          <div><h3>Platform</h3><a href="#features">Features</a><a href="#how-it-works">How It Works</a><a href="#document-types">Document types</a></div>
          <div><h3>Explore</h3><a href="#technology">Technology</a><a href="#security">Security</a><Link to={destination}>{authenticated ? 'Workspace' : 'Get Started'}</Link></div>
          <div><h3>Legal</h3>
            <details><summary>Privacy Policy</summary><p>A published policy is unavailable here. See <a href="#security">Security</a> for an overview of product controls.</p></details>
            <details><summary>Terms and Conditions</summary><p>Published terms are unavailable here.</p></details>
          </div>
        </div>
        <div className="lm-footer-bottom"><span>© {new Date().getFullYear()} LegalMind AI</span><a href="#home">Back to top ↑</a></div>
      </div>
    </footer>
  );
}

export default function HomePage() {
  const { isAuthenticated, loading } = useAuth();
  const destination = isAuthenticated ? '/dashboard' : '/register';

  return (
    <div className="landing-page" id="home" tabIndex={-1}>
      <a className="lm-skip" href="#landing-main">Skip to content</a>
      <LandingNav authenticated={isAuthenticated} loading={loading} destination={destination} />
      <main id="landing-main" tabIndex={-1}>
        <header className="lm-hero">
          <div className="lm-container lm-hero-grid">
            <div className="lm-hero-content">
              <p className="lm-kicker"><span /> Legal document intelligence</p>
              <h1>Understand Legal Documents. <em>Discover Every Critical Detail.</em></h1>
              <p className="lm-hero-copy">Transform complex legal documents into actionable intelligence with AI-powered clause extraction, risk analysis, obligation tracking and evidence-backed answers.</p>
              <div className="lm-hero-actions">
                <PrimaryAction to={destination} loading={loading}>Start Analyzing Documents</PrimaryAction>
                <a className="lm-button lm-button-secondary" href="#features">Explore Platform</a>
              </div>
              <ul className="lm-trust">{trust.map(([Icon, label]) => <li key={label}><Icon size={16} aria-hidden="true" />{label}</li>)}</ul>
            </div>
            <LandingProductPreview />
          </div>
        </header>

        <aside className="lm-capabilities" aria-label="Platform capabilities">
          <ul className="lm-container">{capabilities.map(([Icon, label]) => <li key={label}><Icon size={19} aria-hidden="true" />{label}</li>)}</ul>
        </aside>

        <section className="lm-section lm-features" id="features" tabIndex={-1} aria-labelledby="lm-features-title">
          <div className="lm-container">
            <SectionHeading id="lm-features-title" kicker="Platform features" title="A clearer view of every agreement." />
            <div className="lm-feature-grid">{features.map(([Icon, name, description]) => (
              <article key={name}><span className="lm-icon-tile"><Icon size={22} aria-hidden="true" /></span><h3>{name}</h3><p>{description}</p></article>
            ))}</div>
          </div>
        </section>

        <section className="lm-section lm-workflow" id="how-it-works" tabIndex={-1} aria-labelledby="lm-workflow-title">
          <div className="lm-container lm-workflow-grid">
            <SectionHeading id="lm-workflow-title" kicker="How it works" title="From upload to evidence-backed insight.">
              Follow the original document through extraction, analysis and review. Each stage plays a defined role.
            </SectionHeading>
            <ol className="lm-step-list">{workflow.map(([title, detail], index) => (
              <li key={title}><span aria-hidden="true">{String(index + 1).padStart(2, '0')}</span><div><h3>{title}</h3><p>{detail}</p></div></li>
            ))}</ol>
          </div>
        </section>

        <section className="lm-section lm-technology" id="technology" tabIndex={-1} aria-labelledby="lm-tech-title">
          <div className="lm-container">
            <SectionHeading id="lm-tech-title" kicker="Technology" title="A defined role for each technology.">
              The platform separates document processing, retrieval, generation and evidence verification.
            </SectionHeading>
            <div className="lm-tech-grid">{technologies.map(([Icon, name, description]) => (
              <article key={name}><Icon size={22} aria-hidden="true" /><div><h3>{name}</h3><p>{description}</p></div></article>
            ))}</div>
          </div>
        </section>

        <section className="lm-section lm-risk-section" id="risk-preview" aria-labelledby="lm-risk-title">
          <div className="lm-container">
            <SectionHeading id="lm-risk-title" kicker="Risk intelligence" title="See the clause behind the finding.">
              Select a sample finding to compare the original wording with the analysis it supports.
            </SectionHeading>
            <LandingRiskPreview />
          </div>
        </section>

        <section className="lm-section lm-security" id="security" tabIndex={-1} aria-labelledby="lm-security-title">
          <div className="lm-container lm-security-grid">
            <SectionHeading id="lm-security-title" kicker="Security and reliability" title="Clear boundaries for data and answers." />
            <div className="lm-security-list">{security.map(([Icon, name, description]) => (
              <article key={name}><span className="lm-icon-tile"><Icon size={20} aria-hidden="true" /></span><div><h3>{name}</h3><p>{description}</p></div></article>
            ))}</div>
          </div>
        </section>

        <section className="lm-section lm-about" id="about" tabIndex={-1} aria-labelledby="lm-about-title">
          <div className="lm-container lm-about-grid">
            <SectionHeading id="lm-about-title" kicker="About LegalMind AI" title="Built for legal document review.">
              LegalMind AI helps lawyers, corporate legal teams, contract managers, businesses and researchers review documents. It supports English, Hindi and Gujarati workflows.
            </SectionHeading>
            <div className="lm-about-types" id="document-types">
              <div><FileText size={20} aria-hidden="true" /><h3>Documents you can review</h3></div>
              <ul>{['Business and employment agreements', 'Confidentiality and lease agreements', 'Corporate, loan and privacy documents', 'Judicial and statutory documents'].map((label) => (
                <li key={label}><Check size={15} aria-hidden="true" />{label}</li>
              ))}</ul>
            </div>
          </div>
        </section>

        <section className="lm-section lm-final" aria-labelledby="lm-final-title">
          <div className="lm-container lm-final-panel">
            <div>
              <h2 id="lm-final-title">Make Every Legal Document More Understandable.</h2>
              <p>Move beyond manual document review with intelligent legal analysis and evidence-backed insights.</p>
            </div>
            <div className="lm-final-actions">
              <PrimaryAction to={destination} loading={loading}>{isAuthenticated ? 'Open workspace' : 'Get Started with LegalMind AI'}</PrimaryAction>
              {!isAuthenticated && !loading && <Link className="lm-login" to="/login">Login</Link>}
            </div>
          </div>
        </section>
      </main>
      <LandingFooter destination={destination} authenticated={isAuthenticated} />
    </div>
  );
}
