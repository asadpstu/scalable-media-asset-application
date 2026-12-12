import { useEffect, useState, type FormEvent } from "react";
import { Box, GitBranch, Lock, Mail, Moon, ShieldCheck, Sun, UploadCloud, Building2, Zap } from "lucide-react";
import { errorMessage } from "@/shared/api/client";
import { Alert, Button, Field, IconButton, Input, Skeleton } from "@/shared/ui";
import { authApi } from "@/entities/session/api";

const FEATURES = [
  { icon: UploadCloud, title: "Resumable uploads", text: "Multipart, straight to storage, up to 10 GiB." },
  { icon: GitBranch, title: "Full lineage", text: "Trace ancestors and descendants in both directions." },
  { icon: Zap, title: "Live processing", text: "Watch every stage as it runs." },
  { icon: ShieldCheck, title: "Workspace isolation", text: "Quotas and fair-use limits per workspace." },
];

/** First-run workspace setup or sign-in. */
export function AccessScreen({
  onAuthenticated,
  theme,
  onToggleTheme,
}: {
  onAuthenticated: (token: string, expiresInSeconds: number) => void;
  theme: "light" | "dark";
  onToggleTheme: () => void;
}) {
  const [setupRequired, setSetupRequired] = useState<boolean | null>(null);
  const [tenantName, setTenantName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    document.title = "Sign in · Media Asset Console";
    authApi
      .setupStatus()
      .then((result) => setSetupRequired(result.setup_required))
      .catch((caught) => setError(errorMessage(caught, "The service can't be reached. Check that the API is running, then reload.")));
  }, []);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (setupRequired === null) return;
    setLoading(true);
    setError("");
    try {
      const response = setupRequired ? await authApi.setup(tenantName.trim(), email.trim(), password) : await authApi.login(email.trim(), password);
      onAuthenticated(response.access_token, response.expires_in_seconds);
    } catch (caught) {
      setError(errorMessage(caught, "Unable to sign in"));
    } finally {
      setLoading(false);
    }
  };

  const passwordShort = setupRequired && password.length > 0 && password.length < 12;

  return (
    <div className="auth">
      <section className="auth__story" aria-hidden="false">
        <div className="auth__brand">
          <div className="brand-mark"><Box size={18} aria-hidden /></div>
          Media Asset Console
        </div>
        <div>
          <h2 className="auth__headline">
            Store once.
            <br />
            Trace every derivative.
          </h2>
          <p className="auth__lead">Upload large media, process it automatically, and follow its full lineage from any asset.</p>
        </div>
        <div className="auth__features">
          {FEATURES.map(({ icon: Icon, title, text }) => (
            <div className="auth__feature" key={title}>
              <Icon size={18} aria-hidden />
              <div>
                <strong>{title}</strong>
                {text}
              </div>
            </div>
          ))}
        </div>
      </section>

      <section className="auth__panel" style={{ position: "relative" }}>
        <div className="auth__theme">
          <IconButton icon={theme === "dark" ? Sun : Moon} label={theme === "dark" ? "Switch to light theme" : "Switch to dark theme"} onClick={onToggleTheme} />
        </div>
        <form className="auth__form" onSubmit={submit} noValidate={false}>
          <div className="stack" style={{ gap: 6 }}>
            {setupRequired === null && !error ? (
              <>
                <Skeleton width="60%" height={32} />
                <Skeleton width="85%" />
              </>
            ) : (
              <>
                <h1>{setupRequired ? "Create your workspace" : "Welcome back"}</h1>
                <p>{setupRequired ? "This installation is empty. The account you create here administers the first workspace." : "Sign in to your workspace to continue."}</p>
              </>
            )}
          </div>

          {error && <Alert tone="danger">{error}</Alert>}

          {setupRequired && (
            <Field label="Workspace name" info="Shown across the console. Each workspace has its own assets, quotas and limits.">
              {({ id, describedBy }) => (
                <Input id={id} aria-describedby={describedBy} icon={Building2} value={tenantName} onChange={(event) => setTenantName(event.target.value)} required minLength={2} maxLength={120} placeholder="e.g. Robotics Platform" autoFocus />
              )}
            </Field>
          )}
          <Field label="Email">
            {({ id, describedBy }) => (
              <Input id={id} aria-describedby={describedBy} icon={Mail} type="email" value={email} onChange={(event) => setEmail(event.target.value)} required autoComplete="username" placeholder="you@company.com" autoFocus={setupRequired === false} />
            )}
          </Field>
          <Field
            label="Password"
            hint={setupRequired ? "At least 12 characters." : undefined}
            error={passwordShort ? `${12 - password.length} more character(s) needed.` : null}
          >
            {({ id, describedBy, invalid }) => (
              <Input
                id={id}
                aria-describedby={describedBy}
                invalid={invalid}
                icon={Lock}
                type="password"
                value={password}
                onChange={(event) => setPassword(event.target.value)}
                required
                minLength={setupRequired ? 12 : undefined}
                maxLength={72}
                autoComplete={setupRequired ? "new-password" : "current-password"}
                placeholder={setupRequired ? "Choose a strong password" : "Your password"}
              />
            )}
          </Field>
          <Button type="submit" variant="primary" size="lg" block loading={loading} disabled={setupRequired === null || Boolean(passwordShort)}>
            {setupRequired ? "Create workspace" : "Sign in"}
          </Button>
        </form>
      </section>
    </div>
  );
}
