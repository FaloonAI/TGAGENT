import { KeyRound, Shield } from "lucide-react";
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

  const handleSubmit = (event: FormEvent) => {
    event.preventDefault();
    if (useCookie) {
      onConnect({ mode: "cookie", csrfToken: csrfToken.trim() });
    } else {
      onConnect({ mode: "bearer", bearerToken: token.trim() });
    }
  };

  return (
    <main id="main-content" className="main-content">
      <section className="panel auth-card" aria-labelledby="auth-heading">
        <div className="panel-header">
          <div className="panel-title-wrap">
            <span className="nav-icon-badge" aria-hidden="true">
              <KeyRound size={15} />
            </span>
            <h2 id="auth-heading" className="panel-title">
              {t.authTitle}
            </h2>
          </div>
          <Shield size={16} className="muted" aria-hidden="true" />
        </div>
        <p className="muted">{t.authDescription}</p>
        {errorText ? (
          <div className="alert alert-danger" role="alert">
            {errorText}
          </div>
        ) : null}
        <form onSubmit={handleSubmit}>
          <div className="field">
            <label>
              <input
                type="checkbox"
                checked={useCookie}
                onChange={(e) => setUseCookie(e.target.checked)}
              />{" "}
              {t.authCookieMode}
            </label>
          </div>
          {useCookie ? (
            <div className="field">
              <label htmlFor="csrf-token-input">{t.authCsrfLabel}</label>
              <input
                id="csrf-token-input"
                className="input"
                type="password"
                autoComplete="off"
                value={csrfToken}
                onChange={(e) => setCsrfToken(e.target.value)}
              />
            </div>
          ) : (
            <div className="field">
              <label htmlFor="bearer-token-input">{t.authTokenLabel}</label>
              <input
                id="bearer-token-input"
                className="input"
                type="password"
                autoComplete="off"
                placeholder={t.authTokenPlaceholder}
                value={token}
                onChange={(e) => setToken(e.target.value)}
                required
              />
            </div>
          )}
          <p className="muted">{t.authNoStorageNotice}</p>
          <button type="submit" className="btn btn-primary">
            {t.authSubmit}
          </button>
        </form>
      </section>
    </main>
  );
}
