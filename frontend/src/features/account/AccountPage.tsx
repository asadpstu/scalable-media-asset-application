import { useState, type FormEvent } from "react";
import { KeyRound, LogOut, MonitorSmartphone, ShieldCheck, UserRound } from "lucide-react";
import type { AuthSessionInfo, PageProps } from "@/entities";
import { useSessionActions } from "@/entities/session/SessionActions";
import { authApi } from "@/entities/session/api";
import { errorMessage } from "@/shared/api/client";
import { formatDateTime, humanize, relativeTime } from "@/shared/lib/format";
import { useAsync } from "@/shared/lib/useAsync";
import { Alert, Badge, Button, Card, ConfirmDialog, EmptyState, Field, Input, KeyValue, PageHeader, SkeletonRows, useToast } from "@/shared/ui";
import { describeDevice, passwordErrors, type PasswordForm } from "./device";

const EMPTY: PasswordForm = { current: "", next: "", confirm: "" };

export function AccountPage({ token, user }: PageProps) {
  const toast = useToast();
  const actions = useSessionActions();
  const sessions = useAsync(() => authApi.sessions(token), [token]);
  const [form, setForm] = useState<PasswordForm>(EMPTY);
  const [touched, setTouched] = useState(false);
  const [saving, setSaving] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);
  const [revoking, setRevoking] = useState<AuthSessionInfo | null>(null);
  const [everywhere, setEverywhere] = useState(false);

  const errors = touched ? passwordErrors(form) : {};

  const changePassword = async (event: FormEvent) => {
    event.preventDefault();
    setTouched(true);
    if (Object.keys(passwordErrors(form)).length) return;
    setSaving(true);
    setFormError(null);
    try {
      const issued = await authApi.changePassword(token, form.current, form.next);
      actions.adoptToken(issued.access_token, issued.expires_in_seconds);
      setForm(EMPTY);
      setTouched(false);
      toast.show({ tone: "success", title: "Password changed", description: "Every other session was signed out." });
      void sessions.reload();
    } catch (caught) {
      setFormError(errorMessage(caught, "Could not change the password."));
    } finally {
      setSaving(false);
    }
  };

  const revoke = async (session: AuthSessionInfo) => {
    try {
      await authApi.revokeSession(token, session.id);
      sessions.setData((current) => (current ?? []).filter((item) => item.id !== session.id));
      toast.show({ tone: "success", title: "Signed out", description: `${describeDevice(session.user_agent)} can no longer use this account.` });
    } catch (caught) {
      toast.show({ tone: "danger", title: "Could not sign that session out", description: errorMessage(caught, "Try again.") });
    } finally {
      setRevoking(null);
    }
  };

  const list = [...(sessions.data ?? [])].sort((a, b) => Number(b.current) - Number(a.current) || b.last_used_at.localeCompare(a.last_used_at));
  const others = list.filter((session) => !session.current).length;

  return (
    <>
      <PageHeader title="Account & security" description="Your sign-in details and every device signed in to this account." />

      <div className="account-grid">
        <Card title="Profile" icon={UserRound}>
          <KeyValue
            items={[
              { label: "Email", value: user?.email ?? "…" },
              { label: "Role", value: user ? humanize(user.role) : "…" },
              { label: "Workspace", value: user?.tenant_name ?? "…" },
            ]}
          />
        </Card>

        <Card title="Change password" icon={KeyRound} subtitle="Other sessions are signed out when the password changes.">
          <form className="stack" onSubmit={changePassword} noValidate>
            {formError && <Alert tone="danger">{formError}</Alert>}
            <Field label="Current password" error={errors.current}>
              {({ id, describedBy, invalid }) => (
                <Input id={id} type="password" autoComplete="current-password" value={form.current} invalid={invalid} aria-describedby={describedBy} maxLength={72}
                  onChange={(event) => setForm({ ...form, current: event.target.value })} />
              )}
            </Field>
            <Field label="New password" hint="12 to 72 characters." error={errors.next}>
              {({ id, describedBy, invalid }) => (
                <Input id={id} type="password" autoComplete="new-password" value={form.next} invalid={invalid} aria-describedby={describedBy} maxLength={72}
                  onChange={(event) => setForm({ ...form, next: event.target.value })} />
              )}
            </Field>
            <Field label="Confirm new password" error={errors.confirm}>
              {({ id, describedBy, invalid }) => (
                <Input id={id} type="password" autoComplete="new-password" value={form.confirm} invalid={invalid} aria-describedby={describedBy} maxLength={72}
                  onChange={(event) => setForm({ ...form, confirm: event.target.value })} />
              )}
            </Field>
            <div className="row" style={{ justifyContent: "flex-end" }}>
              <Button type="submit" variant="primary" icon={ShieldCheck} loading={saving}>Change password</Button>
            </div>
          </form>
        </Card>
      </div>

      <Card
        title="Signed-in devices"
        icon={MonitorSmartphone}
        flush
        subtitle={sessions.data ? `${list.length} active ${list.length === 1 ? "session" : "sessions"}` : undefined}
        info="Each browser or API client that signed in has its own session. Sessions renew themselves while in use and end after a period of inactivity."
        actions={<Button size="sm" variant="danger" icon={LogOut} onClick={() => setEverywhere(true)}>Sign out everywhere</Button>}
      >
        {sessions.error && <div className="card__body"><Alert tone="danger" title="Could not load sessions">{sessions.error}</Alert></div>}
        {sessions.loading ? (
          <div className="card__body"><SkeletonRows rows={3} height={56} /></div>
        ) : !list.length ? (
          <EmptyState icon={MonitorSmartphone} title="No active sessions">Sessions appear here after signing in.</EmptyState>
        ) : (
          <ul className="session-list" aria-label="Signed-in devices">
            {list.map((session) => (
              <li key={session.id} className="session-list__item">
                <span className="session-list__icon" aria-hidden><MonitorSmartphone size={18} /></span>
                <span className="session-list__main">
                  <span className="row" style={{ gap: 8 }}>
                    <strong>{describeDevice(session.user_agent)}</strong>
                    {session.current && <Badge tone="primary">This device</Badge>}
                  </span>
                  <span className="muted text-sm num">
                    {session.client_ip ?? "Unknown address"} · active <time dateTime={session.last_used_at} title={formatDateTime(session.last_used_at)}>{relativeTime(session.last_used_at)}</time>
                    {" · "}signed in <time dateTime={session.created_at} title={formatDateTime(session.created_at)}>{relativeTime(session.created_at)}</time>
                  </span>
                </span>
                {session.current ? (
                  <Button size="sm" variant="ghost" icon={LogOut} onClick={() => void actions.signOut()}>Sign out</Button>
                ) : (
                  <Button size="sm" icon={LogOut} onClick={() => setRevoking(session)} aria-label={`Sign out ${describeDevice(session.user_agent)}`}>Sign out</Button>
                )}
              </li>
            ))}
          </ul>
        )}
      </Card>

      <ConfirmDialog
        open={Boolean(revoking)}
        options={revoking ? {
          title: `Sign out ${describeDevice(revoking.user_agent)}?`,
          description: "That session stops working immediately. You stay signed in here.",
          confirmLabel: "Sign out session",
          tone: "danger",
        } : null}
        onCancel={() => setRevoking(null)}
        onConfirm={() => (revoking ? revoke(revoking) : undefined)}
      />
      <ConfirmDialog
        open={everywhere}
        options={{
          title: "Sign out everywhere?",
          description: `This signs out every session of this account${others ? `, including ${others} other ${others === 1 ? "device" : "devices"}` : ""}, and this browser too. Access tokens stop working at once.`,
          confirmLabel: "Sign out everywhere",
          tone: "danger",
        }}
        onCancel={() => setEverywhere(false)}
        onConfirm={async () => {
          setEverywhere(false);
          await actions.signOutEverywhere();
        }}
      />
    </>
  );
}
