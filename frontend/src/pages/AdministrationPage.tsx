import React, { useEffect, useState } from "react";
import { Building2, Gauge, Plus, ShieldCheck, Users } from "lucide-react";
import { api } from "../api";
import { EmptyState } from "../components/Common";
import type { TenantAdmin } from "../types";

interface AdministrationPageProps {
  token: string;
}

const DEFAULTS = {
  name: "",
  admin_email: "",
  admin_password: "",
  max_storage_gib: 5120,
  max_active_uploads: 20,
  max_active_pipelines: 10,
  max_requests_per_minute: 60000,
  max_upload_size_gib: 10,
  max_frames_per_pipeline: 100000,
};

export function AdministrationPage({ token }: AdministrationPageProps) {
  const [tenants, setTenants] = useState<TenantAdmin[]>([]);
  const [form, setForm] = useState(DEFAULTS);
  const [loading, setLoading] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");

  const refresh = () => {
    setLoading(true);
    api<TenantAdmin[]>("/admin/tenants", token)
      .then(setTenants)
      .catch((caught) => setError(caught instanceof Error ? caught.message : "Unable to load workspaces"))
      .finally(() => setLoading(false));
  };

  useEffect(() => refresh(), [token]);

  const create = async (event: React.FormEvent) => {
    event.preventDefault();
    setSubmitting(true);
    setError("");
    try {
      await api<TenantAdmin>("/admin/tenants", token, {
        method: "POST",
        body: JSON.stringify({
          name: form.name,
          admin_email: form.admin_email,
          admin_password: form.admin_password,
          max_storage_bytes: form.max_storage_gib * 1024 ** 3,
          max_active_uploads: form.max_active_uploads,
          max_active_pipelines: form.max_active_pipelines,
          max_requests_per_minute: form.max_requests_per_minute,
          max_upload_size_bytes: form.max_upload_size_gib * 1024 ** 3,
          max_frames_per_pipeline: form.max_frames_per_pipeline,
        }),
      });
      setForm(DEFAULTS);
      refresh();
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Unable to create workspace");
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="page-stack">
      <section className="page-intro">
        <div>
          <span className="eyebrow">PLATFORM ADMINISTRATION</span>
          <h2>Create isolated team workspaces</h2>
          <p>Each workspace receives its own administrator, object-key namespace, request budget, storage limit, upload concurrency, and pipeline capacity.</p>
        </div>
        <div className="security-note"><ShieldCheck size={18} />No shared tenant credentials</div>
      </section>

      <div className="admin-layout">
        <form className="surface admin-form" onSubmit={create}>
          <div className="section-heading"><div><span className="eyebrow">NEW WORKSPACE</span><h3>Team identity and capacity</h3></div><Plus size={20} /></div>
          <div className="admin-form-grid">
            <label>Workspace name<input required minLength={2} value={form.name} onChange={(event) => setForm({ ...form, name: event.target.value })} placeholder="Perception Team" /></label>
            <label>Administrator email<input required type="email" value={form.admin_email} onChange={(event) => setForm({ ...form, admin_email: event.target.value })} placeholder="admin@team.example" /></label>
            <label className="wide">Temporary administrator password<input required minLength={10} type="password" value={form.admin_password} onChange={(event) => setForm({ ...form, admin_password: event.target.value })} /></label>
            <label>Storage limit (GiB)<input required type="number" min={1} value={form.max_storage_gib} onChange={(event) => setForm({ ...form, max_storage_gib: Number(event.target.value) })} /></label>
            <label>Maximum upload size (GiB)<input required type="number" min={1} value={form.max_upload_size_gib} onChange={(event) => setForm({ ...form, max_upload_size_gib: Number(event.target.value) })} /></label>
            <label>Concurrent uploads<input required type="number" min={1} value={form.max_active_uploads} onChange={(event) => setForm({ ...form, max_active_uploads: Number(event.target.value) })} /></label>
            <label>Concurrent pipelines<input required type="number" min={1} value={form.max_active_pipelines} onChange={(event) => setForm({ ...form, max_active_pipelines: Number(event.target.value) })} /></label>
            <label>Maximum frames per pipeline<input required type="number" min={1} max={2000000} value={form.max_frames_per_pipeline} onChange={(event) => setForm({ ...form, max_frames_per_pipeline: Number(event.target.value) })} /><small>Hard guard for every-frame and dense interval extraction.</small></label>
            <label className="wide">Request budget per minute<input required type="number" min={60} value={form.max_requests_per_minute} onChange={(event) => setForm({ ...form, max_requests_per_minute: Number(event.target.value) })} /><small>60,000 equals an average 1,000 requests/second for this tenant.</small></label>
          </div>
          {error && <div className="alert error-alert">{error}</div>}
          <button className="primary-button" disabled={submitting}><Plus size={17} />{submitting ? "Creating…" : "Create workspace"}</button>
        </form>

        <section className="surface tenant-directory">
          <div className="section-heading"><div><span className="eyebrow">TENANT DIRECTORY</span><h3>Configured workspaces</h3></div><Users size={20} /></div>
          {loading ? <div className="loading-panel">Loading workspaces…</div> : tenants.length === 0 ? <EmptyState title="No workspaces" message="Create the first team workspace." /> : (
            <div className="tenant-list">
              {tenants.map((tenant) => (
                <article className="tenant-row" key={tenant.id}>
                  <div className="tenant-row-title"><span><Building2 size={17} /></span><div><strong>{tenant.name}</strong><small>{tenant.admin_email ?? "No administrator"}</small></div></div>
                  <dl>
                    <div><dt>Request budget</dt><dd>{tenant.max_requests_per_minute.toLocaleString()}/min</dd></div>
                    <div><dt>Storage</dt><dd>{formatBytes(tenant.max_storage_bytes)}</dd></div>
                    <div><dt>Upload limit</dt><dd>{formatBytes(tenant.max_upload_size_bytes)}</dd></div>
                    <div><dt>Concurrency</dt><dd>{tenant.max_active_uploads} uploads · {tenant.max_active_pipelines} pipelines</dd></div>
                    <div><dt>Frame guard</dt><dd>{tenant.max_frames_per_pipeline.toLocaleString()} / pipeline</dd></div>
                  </dl>
                  <div className="tenant-isolation-note"><Gauge size={15} />Redis enforces the shared tenant budget across all users and API replicas.</div>
                </article>
              ))}
            </div>
          )}
        </section>
      </div>
    </div>
  );
}

function formatBytes(bytes: number): string {
  const units = ["B", "KiB", "MiB", "GiB", "TiB"];
  const index = Math.min(Math.floor(Math.log(Math.max(bytes, 1)) / Math.log(1024)), units.length - 1);
  return `${(bytes / 1024 ** index).toFixed(index ? 1 : 0)} ${units[index]}`;
}
