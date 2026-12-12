import { useMemo, useState } from "react";
import { Ban, Building2, Gauge, HardDrive, Pencil, Plus, RotateCcw, Server, ShieldAlert, Users } from "lucide-react";
import type { PageProps } from "@/entities";
import type { EnforcementAction, TenantAdmin } from "@/entities";
import { errorMessage } from "@/shared/api/client";
import { formatBytes, formatDateTime, formatNumber, humanize, relativeTime, serviceName } from "@/shared/lib/format";
import { useAsync } from "@/shared/lib/useAsync";
import {
  Alert,
  Button,
  Card,
  Checkbox,
  ConfirmDialog,
  Dialog,
  EmptyState,
  Field,
  Input,
  PageHeader,
  Progress,
  Select,
  SkeletonRows,
  Stat,
  StatusBadge,
  StatusDot,
  useToast,
  type ConfirmOptions,
} from "@/shared/ui";
import { adminApi } from "@/entities/tenancy/api";
import { WorkspaceUsersDrawer } from "./WorkspaceUsersDrawer";
import { DEFAULT_CREATE, fromTenant, QUOTA_FIELDS, quotaErrors, toCreateRequest, toQuotaFields, type CreateForm, type QuotaForm } from "./quotaForm";

export { toCreateRequest } from "./quotaForm";

const THROTTLE_DURATIONS = [
  { value: "900", label: "15 minutes" },
  { value: "3600", label: "1 hour" },
  { value: "21600", label: "6 hours" },
  { value: "86400", label: "24 hours" },
];

interface PendingAction {
  tenant: TenantAdmin;
  action: EnforcementAction;
}

export function AdministrationPage({ token, user }: PageProps) {
  const toast = useToast();
  const tenants = useAsync(() => adminApi.tenants(token), [token]);
  const system = useAsync(() => adminApi.systemStatus(token), [token]);
  const [creating, setCreating] = useState(false);
  const [editing, setEditing] = useState<TenantAdmin | null>(null);
  const [viewingUsers, setViewingUsers] = useState<TenantAdmin | null>(null);
  const [pending, setPending] = useState<PendingAction | null>(null);
  const [throttleSeconds, setThrottleSeconds] = useState("3600");
  const [terminate, setTerminate] = useState(true);

  const list = useMemo(() => tenants.data ?? [], [tenants.data]);
  const counts = useMemo(
    () => ({
      throttled: list.filter((tenant) => tenant.enforcement.state === "throttled").length,
      suspended: list.filter((tenant) => tenant.enforcement.state === "suspended").length,
      storage: list.reduce((sum, tenant) => sum + tenant.storage_bytes_used, 0),
    }),
    [list],
  );

  const confirmOptions: ConfirmOptions | null = pending && {
    title:
      pending.action === "throttle" ? `Throttle ${pending.tenant.name}?` : pending.action === "suspend" ? `Suspend ${pending.tenant.name}?` : `Restore ${pending.tenant.name}?`,
    description:
      pending.action === "throttle"
        ? "Requests are slowed to a fraction of the normal rate. Other workspaces are unaffected."
        : pending.action === "suspend"
          ? "All API requests from this workspace are refused until you restore it."
          : "Normal limits apply again immediately.",
    confirmLabel: pending.action === "throttle" ? "Throttle workspace" : pending.action === "suspend" ? "Suspend workspace" : "Restore workspace",
    tone: pending.action === "restore" ? "primary" : "danger",
    reason: { label: "Reason", placeholder: pending.action === "restore" ? "e.g. Usage back to normal" : "e.g. Sustained request flood affecting others" },
    children: (
      <div className="stack" style={{ marginBottom: 16 }}>
        {pending.action === "throttle" && (
          <Field label="Duration">
            {({ id }) => <Select id={id} value={throttleSeconds} onChange={setThrottleSeconds} options={THROTTLE_DURATIONS} />}
          </Field>
        )}
        {pending.action === "suspend" && (
          <Checkbox
            checked={terminate}
            onChange={(event) => setTerminate(event.target.checked)}
            label="Also stop this workspace's running processing"
            description="Only this workspace's processes are stopped; outputs already stored are kept."
          />
        )}
      </div>
    ),
  };

  const enforce = async (reason: string) => {
    if (!pending) return;
    try {
      const result = await adminApi.enforce(token, pending.tenant.id, {
        action: pending.action,
        reason,
        duration_seconds: pending.action === "throttle" ? Number(throttleSeconds) : null,
        terminate_workloads: pending.action === "suspend" && terminate,
      });
      const stopped = result.cancelled_executions ? ` ${formatNumber(result.cancelled_executions)} processing run(s) stopped.` : "";
      toast.show({ tone: "success", title: `${pending.tenant.name} is now ${humanize(result.enforcement.state === "normal" ? "active" : result.enforcement.state).toLowerCase()}`, description: `Recorded in the audit log.${stopped}` });
      setPending(null);
      await tenants.reload();
    } catch (caught) {
      toast.show({ tone: "danger", title: "Action failed", description: errorMessage(caught, "Try again in a moment.") });
    }
  };

  return (
    <>
      <PageHeader
        title="Administration"
        description="Workspaces, their limits, and fair-use enforcement."
        info="Each workspace's data, storage keys, quotas and processing queues are isolated. Throttle or suspend a workspace that is degrading service for others; every action is recorded in the audit log."
        actions={<Button variant="primary" icon={Plus} onClick={() => setCreating(true)}>New workspace</Button>}
      />

      <div className="stat-grid">
        <Stat label="Workspaces" icon={Users} value={formatNumber(list.length)} loading={tenants.loading} />
        <Stat label="Storage used" icon={HardDrive} tone="accent" value={formatBytes(counts.storage)} loading={tenants.loading} note="Across all workspaces" />
        <Stat label="Throttled" icon={Gauge} tone="warning" value={formatNumber(counts.throttled)} loading={tenants.loading} />
        <Stat label="Suspended" icon={ShieldAlert} tone="danger" value={formatNumber(counts.suspended)} loading={tenants.loading} />
      </div>

      <Card title="Workspaces" icon={Building2} flush subtitle={tenants.data ? `${formatNumber(list.length)} total` : undefined}>
        {tenants.error && <div className="card__body"><Alert tone="danger">{tenants.error}</Alert></div>}
        {tenants.loading ? (
          <div className="card__body"><SkeletonRows rows={4} height={56} /></div>
        ) : !list.length ? (
          <EmptyState icon={Building2} title="No workspaces" action={<Button variant="primary" icon={Plus} onClick={() => setCreating(true)}>New workspace</Button>}>Create a workspace for each team that needs isolated storage and limits.</EmptyState>
        ) : (
          <div className="table-wrap">
            <table className="table table--stack">
              <thead>
                <tr>
                  <th>Workspace</th>
                  <th>Status</th>
                  <th style={{ minWidth: 200 }}>Storage</th>
                  <th className="num">Rate limit</th>
                  <th className="num">Created</th>
                  <th><span className="sr-only">Actions</span></th>
                </tr>
              </thead>
              <tbody>
                {list.map((tenant) => {
                  const state = tenant.enforcement.state;
                  const percent = (tenant.storage_bytes_used / Math.max(1, tenant.max_storage_bytes)) * 100;
                  return (
                    <tr key={tenant.id}>
                      <td data-label="Workspace">
                        <div style={{ fontWeight: 560 }}>{tenant.name}</div>
                        <div className="muted text-sm">{tenant.admin_email ?? "No administrator"}</div>
                      </td>
                      <td data-label="Status">
                        <StatusBadge status={state} />
                        {state !== "normal" && (
                          <div className="muted text-sm" style={{ marginTop: 4, maxWidth: 220 }}>
                            {tenant.enforcement.reason}
                            {tenant.enforcement.until && ` · until ${formatDateTime(tenant.enforcement.until)}`}
                          </div>
                        )}
                      </td>
                      <td data-label="Storage">
                        <Progress value={percent} size="sm" valueLabel={`${formatBytes(tenant.storage_bytes_used)} of ${formatBytes(tenant.max_storage_bytes)}`} label=" " tone={percent >= 90 ? "danger" : percent >= 75 ? "warning" : undefined} />
                      </td>
                      <td data-label="Rate limit" className="num">{formatNumber(tenant.requests_per_second)} req/s</td>
                      <td data-label="Created" className="num muted" title={formatDateTime(tenant.created_at)}>{relativeTime(tenant.created_at)}</td>
                      <td data-label="Actions">
                        <div className="row" style={{ justifyContent: "flex-end", flexWrap: "nowrap" }}>
                          <Button size="sm" variant="ghost" icon={Users} onClick={() => setViewingUsers(tenant)} aria-label={`Users of ${tenant.name}`}>Users</Button>
                          <Button size="sm" variant="ghost" icon={Pencil} onClick={() => setEditing(tenant)}>Limits</Button>
                          {state === "normal" ? (
                            <>
                              <Button size="sm" icon={Gauge} onClick={() => setPending({ tenant, action: "throttle" })}>Throttle</Button>
                              <Button size="sm" icon={Ban} onClick={() => setPending({ tenant, action: "suspend" })}>Suspend</Button>
                            </>
                          ) : (
                            <Button size="sm" variant="primary" icon={RotateCcw} onClick={() => setPending({ tenant, action: "restore" })}>Restore</Button>
                          )}
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      <Card title="Platform status" icon={Server} info="Live state of shared infrastructure: dependencies, the event outbox that keeps search and caches in sync, and worker queue backlogs." actions={<Button size="sm" variant="ghost" onClick={() => void system.reload()} loading={system.refreshing}>Refresh</Button>}>
        {system.loading ? (
          <SkeletonRows rows={3} height={32} />
        ) : system.error || !system.data ? (
          <Alert tone="danger">{system.error ?? "Status unavailable"}</Alert>
        ) : (
          <div className="grid-3">
            <div className="stack" style={{ gap: 8 }}>
              <div className="section-title">Dependencies</div>
              <ul className="health-list">
                {system.data.dependencies.map((dependency) => (
                  <li key={dependency.name}>
                    <StatusDot tone={dependency.healthy ? "success" : "danger"}>{serviceName(dependency.name)}</StatusDot>
                    <span className="muted num">{dependency.healthy ? (dependency.latency_ms != null ? `${Math.round(dependency.latency_ms)} ms` : "Ready") : dependency.detail ?? "Unavailable"}</span>
                  </li>
                ))}
              </ul>
            </div>
            <div className="stack" style={{ gap: 8 }}>
              <div className="section-title">Worker queues</div>
              <ul className="health-list">
                {Object.entries(system.data.queue_depths).map(([queue, depth]) => (
                  <li key={queue}>
                    <span>{humanize(queue)}</span>
                    <span className="num"><strong>{formatNumber(depth)}</strong> <span className="muted">waiting</span></span>
                  </li>
                ))}
              </ul>
            </div>
            <div className="stack" style={{ gap: 8 }}>
              <div className="section-title">Event outbox</div>
              <ul className="health-list">
                <li><span>Pending events</span><strong className="num">{formatNumber(system.data.outbox_pending)}</strong></li>
                <li><span>Oldest pending</span><strong className="num">{system.data.outbox_pending ? `${Math.round(system.data.outbox_oldest_age_seconds)} s` : "—"}</strong></li>
                <li><span>Version</span><strong>{system.data.version}</strong></li>
              </ul>
            </div>
          </div>
        )}
      </Card>

      <CreateWorkspaceDialog
        open={creating}
        onClose={() => setCreating(false)}
        onCreate={async (form) => {
          const created = await adminApi.createTenant(token, toCreateRequest(form));
          toast.show({ tone: "success", title: "Workspace created", description: `${created.name} · administrator ${form.admin_email.trim()}` });
          setCreating(false);
          await tenants.reload();
        }}
      />
      {editing && (
        <EditLimitsDialog
          tenant={editing}
          onClose={() => setEditing(null)}
          onSave={async (form) => {
            await adminApi.updateQuota(token, editing, toQuotaFields(form));
            toast.show({ tone: "success", title: "Limits updated", description: editing.name });
            setEditing(null);
            await tenants.reload();
          }}
        />
      )}
      {viewingUsers && <WorkspaceUsersDrawer token={token} tenant={viewingUsers} currentUserId={user?.id} onClose={() => setViewingUsers(null)} />}
      <ConfirmDialog open={Boolean(pending)} options={confirmOptions} onCancel={() => setPending(null)} onConfirm={enforce} />
    </>
  );
}

function QuotaFields<T extends QuotaForm>({ form, setForm, errors }: { form: T; setForm: (form: T) => void; errors: Partial<Record<keyof QuotaForm, string>> }) {
  return (
    <div className="form-grid">
      {QUOTA_FIELDS.map((spec) => (
        <Field key={spec.key} label={spec.label} info={spec.info} error={errors[spec.key]}>
          {({ id, describedBy, invalid }) => (
            <Input
              id={id}
              aria-describedby={describedBy}
              invalid={invalid}
              type="number"
              inputMode="numeric"
              min={spec.min}
              max={spec.max}
              step={1}
              suffix={spec.unit}
              value={Number.isFinite(form[spec.key]) ? form[spec.key] : ""}
              onChange={(event) => setForm({ ...form, [spec.key]: event.target.value === "" ? Number.NaN : Number(event.target.value) })}
            />
          )}
        </Field>
      ))}
    </div>
  );
}

function useSubmit<T>(action: (value: T) => Promise<void>) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const submit = async (value: T) => {
    setBusy(true);
    setError(null);
    try {
      await action(value);
    } catch (caught) {
      setError(errorMessage(caught, "Unable to save"));
    } finally {
      setBusy(false);
    }
  };
  return { busy, error, submit, setError };
}

function CreateWorkspaceDialog({ open, onClose, onCreate }: { open: boolean; onClose: () => void; onCreate: (form: CreateForm) => Promise<void> }) {
  const [form, setForm] = useState<CreateForm>(DEFAULT_CREATE);
  const [touched, setTouched] = useState(false);
  const { busy, error, submit } = useSubmit(onCreate);
  const errors = {
    ...quotaErrors(form),
    ...(form.name.trim().length < 2 ? { name: "At least 2 characters." } : {}),
    ...(!/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(form.admin_email.trim()) ? { admin_email: "Enter a valid email address." } : {}),
    ...(form.admin_password.length < 12 ? { admin_password: "At least 12 characters." } : {}),
  } as Record<string, string>;
  const valid = !Object.keys(errors).length;
  const show = (key: string) => (touched ? errors[key] : undefined);

  return (
    <Dialog
      open={open}
      onClose={busy ? () => undefined : onClose}
      size="lg"
      title="New workspace"
      description="Creates an isolated workspace and its first administrator."
      footer={
        <>
          <Button onClick={onClose} disabled={busy}>Cancel</Button>
          <Button
            variant="primary"
            loading={busy}
            onClick={() => {
              setTouched(true);
              if (valid) void submit(form).then(() => setForm(DEFAULT_CREATE));
            }}
          >
            Create workspace
          </Button>
        </>
      }
    >
      <div className="stack stack--lg">
        {error && <Alert tone="danger">{error}</Alert>}
        <div className="form-grid">
          <Field label="Workspace name" error={show("name")}>
            {({ id, describedBy, invalid }) => <Input id={id} aria-describedby={describedBy} invalid={invalid} data-autofocus value={form.name} maxLength={200} onChange={(event) => setForm({ ...form, name: event.target.value })} placeholder="e.g. Perception Team" />}
          </Field>
          <Field label="Administrator email" error={show("admin_email")}>
            {({ id, describedBy, invalid }) => <Input id={id} aria-describedby={describedBy} invalid={invalid} type="email" autoComplete="off" value={form.admin_email} maxLength={320} onChange={(event) => setForm({ ...form, admin_email: event.target.value })} placeholder="admin@team.example" />}
          </Field>
          <Field label="Temporary password" error={show("admin_password")} hint="At least 12 characters. Share it securely.">
            {({ id, describedBy, invalid }) => <Input id={id} aria-describedby={describedBy} invalid={invalid} type="password" autoComplete="new-password" value={form.admin_password} maxLength={72} onChange={(event) => setForm({ ...form, admin_password: event.target.value })} />}
          </Field>
        </div>
        <div>
          <div className="section-title" style={{ marginBottom: 12 }}>Limits</div>
          <QuotaFields form={form} setForm={setForm} errors={touched ? quotaErrors(form) : {}} />
        </div>
      </div>
    </Dialog>
  );
}

function EditLimitsDialog({ tenant, onClose, onSave }: { tenant: TenantAdmin; onClose: () => void; onSave: (form: QuotaForm) => Promise<void> }) {
  const [form, setForm] = useState<QuotaForm>(() => fromTenant(tenant));
  const { busy, error, submit } = useSubmit(onSave);
  const errors = quotaErrors(form);
  return (
    <Dialog
      open
      onClose={busy ? () => undefined : onClose}
      size="lg"
      title={`Limits for ${tenant.name}`}
      description="Changes apply within a few seconds. Work already running is not interrupted."
      footer={
        <>
          <Button onClick={onClose} disabled={busy}>Cancel</Button>
          <Button variant="primary" loading={busy} disabled={Object.keys(errors).length > 0} onClick={() => void submit(form)}>Save limits</Button>
        </>
      }
    >
      <div className="stack">
        {error && <Alert tone="danger">{error}</Alert>}
        <QuotaFields form={form} setForm={setForm} errors={errors} />
      </div>
    </Dialog>
  );
}
