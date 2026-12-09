import {
  ArrowRight,
  Cookie,
  Eye,
  EyeOff,
  KeyRound,
  Lock,
  Server,
  ShieldCheck,
  Sparkles,
} from "lucide-react";
import { useState, type FormEvent } from "react";
import type { AuthCredentials } from "../api/client";
import type { Messages } from "../i18n/messages";

interface AuthGateProps {
  t: Messages;
  errorText: string | null;
  onConnect: (creds: AuthCredentials) => void;
}

export function AuthGate({ t, errorText, onConnect }: AuthGateProps) {
  const [useCookie, setUseCookie] = useState(false);
  const [token, setToken] = useState("");
  const [csrfToken, setCsrfToken] = useState("");
  const [showSecret, setShowSecret] = useState(false);

  const handleSubmit = (event: FormEvent) => {
    event.preventDefault();
    if (useCookie) {
      onConnect({ mode: "cookie", csrfToken: csrfToken.trim() });
    } else {
      onConnect({ mode: "bearer", bearerToken: token.trim() });
    }
  };

  return (
    <main id="main-content" className="auth-split">
      <section className="auth-hero" aria-label={t.appTitle}>
        <span className="auth-badge">
          <Sparkles size={13} aria-hidden="true" />
          {t.authBadge}
        </span>

        <h2 className="auth-hero-title">{t.authHeroTitle}</h2>
        <p className="auth-hero-subtitle">{t.authHeroSubtitle}</p>

        <div className="auth-trust-grid">
          <div className="auth-trust-card">
            <div className="auth-trust-title">
              <span className="nav-icon-badge" aria-hidden="true">
                <Lock size={14} />
              </span>
              {t.authFeatureMemoryTitle}
            </div>
            <p className="auth-trust-desc">{t.authFeatureMemoryDesc}</p>
          </div>

          <div className="auth-trust-card">
            <div className="auth-trust-title">
              <span className="nav-icon-badge" aria-hidden="true">
                <ShieldCheck size={14} />
              </span>
              {t.authFeaturePolicyTitle}
            </div>
            <p className="auth-trust-desc">{t.authFeaturePolicyDesc}</p>
          </div>

          <div className="auth-trust-card">
            <div className="auth-trust-title">
              <span className="nav-icon-badge" aria-hidden="true">
                <Server size={14} />
              </span>
              {t.authFeatureLoopbackTitle}
            </div>
            <p className="auth-trust-desc">{t.authFeatureLoopbackDesc}</p>
          </div>
        </div>
      </section>

      <section className="auth-card-modern" aria-labelledby="auth-heading">
        <div className="panel-header">
          <div className="panel-title-wrap">
            <span className="nav-icon-badge" aria-hidden="true">
              <KeyRound size={15} />
            </span>
            <h2 id="auth-heading" className="panel-title">
              {t.authTitle}
            </h2>
          </div>
        </div>

        <p className="muted" style={{ marginTop: 0, marginBottom: 16 }}>
          {t.authDescription}
        </p>

        {errorText ? (
          <div className="alert alert-danger" role="alert">
            {errorText}
          </div>
        ) : null}

        <div className="auth-mode-tabs" role="group" aria-label={t.authCookieMode}>
          <button
            type="button"
            className="auth-mode-tab"
            aria-pressed={!useCookie}
            onClick={() => setUseCookie(false)}
          >
            <KeyRound size={13} aria-hidden="true" />
            {t.authModeBearer}
          </button>
          <button
            type="button"
            className="auth-mode-tab"
            aria-pressed={useCookie}
            onClick={() => setUseCookie(true)}
          >
            <Cookie size={13} aria-hidden="true" />
            {t.authModeCookie}
          </button>
        </div>

        <form onSubmit={handleSubmit}>
          {useCookie ? (
            <div className="field">
              <label htmlFor="csrf-token-input">{t.authCsrfLabel}</label>
              <div className="input-with-action">
                <input
                  id="csrf-token-input"
                  className="input"
                  type={showSecret ? "text" : "password"}
                  autoComplete="off"
                  value={csrfToken}
                  onChange={(e) => setCsrfToken(e.target.value)}
                />
                <button
                  type="button"
                  className="input-icon-btn"
                  aria-label={showSecret ? t.authHideSecret : t.authShowSecret}
                  onClick={() => setShowSecret((prev) => !prev)}
                >
                  {showSecret ? <EyeOff size={15} /> : <Eye size={15} />}
                </button>
              </div>
            </div>
          ) : (
            <div className="field">
              <label htmlFor="bearer-token-input">{t.authTokenLabel}</label>
              <div className="input-with-action">
                <input
                  id="bearer-token-input"
                  className="input"
                  type={showSecret ? "text" : "password"}
                  autoComplete="off"
                  placeholder={t.authTokenPlaceholder}
                  value={token}
                  onChange={(e) => setToken(e.target.value)}
                  required
                />
                <button
                  type="button"
                  className="input-icon-btn"
                  aria-label={showSecret ? t.authHideSecret : t.authShowSecret}
                  onClick={() => setShowSecret((prev) => !prev)}
                >
                  {showSecret ? <EyeOff size={15} /> : <Eye size={15} />}
                </button>
              </div>
            </div>
          )}

          <div className="auth-security-note">
            <ShieldCheck size={15} style={{ flexShrink: 0, marginTop: 1 }} aria-hidden="true" />
            <span>{t.authNoStorageNotice}</span>
          </div>

          <button type="submit" className="btn btn-primary btn-full">
            <span>{t.authSubmit}</span>
            <ArrowRight size={15} aria-hidden="true" />
          </button>
        </form>
      </section>
    </main>
  );
}
