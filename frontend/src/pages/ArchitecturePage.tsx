import React, { useState } from "react";
import {
  Activity,
  ArrowRight,
  Boxes,
  CheckCircle2,
  Cloud,
  Database,
  Gauge,
  Globe2,
  HardDrive,
  Layers3,
  Network,
  RefreshCcw,
  Search,
  Server,
  ShieldCheck,
  Workflow,
  Zap,
} from "lucide-react";

type ArchitectureView = "overview" | "flows" | "resilience";
type DeploymentMode = "local" | "production";

export function ArchitecturePage() {
  const [view, setView] = useState<ArchitectureView>("overview");
  const [mode, setMode] = useState<DeploymentMode>("production");

  return (
    <div className="page-stack">
<section className="page-intro architecture-intro">
  <div className="page-intro-copy">
    <span className="eyebrow">SYSTEM ARCHITECTURE</span>

    <h2>Understand how the platform handles media at scale</h2>

    <p>
      Follow how API requests, large media files, background jobs and durable
      records move through the system.
    </p>

    <p className="page-intro-hint">
      Switch between the local development environment and the production
      architecture designed for high availability and traffic spikes.
    </p>
  </div>

  <div
    className="architecture-mode-switch"
    role="group"
    aria-label="Choose deployment architecture"
  >
    <button
      type="button"
      className={mode === "local" ? "selected" : ""}
      aria-pressed={mode === "local"}
      onClick={() => setMode("local")}
    >
      <strong>Local Docker</strong>
      <small>Single-machine development stack</small>
    </button>

    <button
      type="button"
      className={mode === "production" ? "selected" : ""}
      aria-pressed={mode === "production"}
      onClick={() => setMode("production")}
    >
      <strong>Production target</strong>
      <small>Scalable, multi-zone deployment</small>
    </button>
  </div>
</section>

      <section className="surface architecture-view-tabs" role="tablist" aria-label="Architecture views">
        <button className={view === "overview" ? "selected" : ""} onClick={() => setView("overview")}><Network size={17} /><div><strong>Platform map</strong><span>What each layer owns</span></div></button>
        <button className={view === "flows" ? "selected" : ""} onClick={() => setView("flows")}><Workflow size={17} /><div><strong>Request flows</strong><span>Upload, process, browse, deliver</span></div></button>
        <button className={view === "resilience" ? "selected" : ""} onClick={() => setView("resilience")}><ShieldCheck size={17} /><div><strong>Scale & resilience</strong><span>10× spikes and graceful degradation</span></div></button>
      </section>

      {view === "overview" && <PlatformMap mode={mode} />}
      {view === "flows" && <RequestFlows mode={mode} />}
      {view === "resilience" && <ScaleAndResilience mode={mode} />}

      <section className="surface architecture-truth-panel">
        <CheckCircle2 size={20} />
        <div>
          <strong>What this screen claims</strong>
          <p>{mode === "local"
            ? "Docker demonstrates service contracts, health checks, caching, direct object I/O, queues, and lineage. A single host is not a 99.9% deployment."
            : "The production target uses multi-AZ managed dependencies, horizontal autoscaling, CDN delivery, automated failover, and measured load tests. These remain deployment responsibilities—not magic properties of application code."}</p>
        </div>
      </section>
    </div>
  );
}

function PlatformMap({ mode }: { mode: DeploymentMode }) {
  const production = mode === "production";
  return (
    <section className="surface architecture-map-v2">
      <div className="architecture-map-legend">
        <span><i className="implemented" />{production ? "Application responsibility" : "Running locally"}</span>
        <span><i className="external" />{production ? "Managed/edge infrastructure" : "Production replacement"}</span>
        <span className="architecture-principle"><Zap size={15} />Media bytes bypass API servers</span>
      </div>

      <ArchitectureLane title="Clients" note="Who sends control requests or consumes media">
        <ArchitectureNode icon={<Globe2 />} title="Web console" note="Upload, search, lineage, operations" tone="implemented" />
        <ArchitectureNode icon={<Boxes />} title="Robot pipelines" note="Register generated assets and transformations" tone="implemented" />
        <ArchitectureNode icon={<Gauge />} title="Training workers" note="Burst reads for datasets and previews" tone="implemented" />
      </ArchitectureLane>

      <ArchitectureConnector label="HTTPS · JWT · REST · SSE" />

      <ArchitectureLane title="Edge & entry" note="Protect, route, and absorb repeated traffic">
        <ArchitectureNode icon={<Cloud />} title={production ? "CDN + WAF" : "CDN-ready contract"} note={production ? "Caches immutable hot assets and filters abuse" : "Configured URL policy; no local CDN node"} tone={production ? "external" : "implemented"} />
        <ArchitectureNode icon={<Network />} title={production ? "Managed load balancer" : "Nginx API gateway"} note="Health-aware routing and SSE-friendly proxying" tone={production ? "external" : "implemented"} />
      </ArchitectureLane>

      <ArchitectureConnector label="Small control payloads" />

      <ArchitectureLane title="Application" note="Stateless control plane and isolated background work">
        <ArchitectureNode icon={<Server />} title={production ? "Autoscaled API replicas" : "3 FastAPI replicas"} note="Auth, metadata, lineage, delivery decisions" tone="implemented" />
        <ArchitectureNode icon={<Workflow />} title="Normal media workers" note="Metadata, previews, moderate frame jobs" tone="implemented" />
        <ArchitectureNode icon={<Activity />} title="Large-media workers" note="Full transcodes and dense extraction" tone="implemented" />
        <ArchitectureNode icon={<RefreshCcw />} title="Outbox dispatcher" note="Publishes committed jobs safely" tone="implemented" />
      </ArchitectureLane>

      <ArchitectureConnector label="Bounded pools · durable jobs · direct object I/O" />

      <ArchitectureLane title="Data services" note="Each store has one clear job">
        <ArchitectureNode icon={<Database />} title={production ? "PostgreSQL Multi-AZ" : "PostgreSQL"} note="Source of truth: assets, lineage, jobs, quotas" tone={production ? "external" : "implemented"} />
        <ArchitectureNode icon={<Layers3 />} title={production ? "Replicated Redis" : "Redis"} note="Cache, rate limits, Celery broker" tone={production ? "external" : "implemented"} />
        <ArchitectureNode icon={<Search />} title={production ? "OpenSearch cluster" : "OpenSearch node"} note="Full-text search, filters, facets" tone={production ? "external" : "implemented"} />
        <ArchitectureNode icon={<HardDrive />} title={production ? "Amazon S3" : "MinIO"} note="Immutable objects from 1 KB to 10 GB" tone={production ? "external" : "implemented"} />
      </ArchitectureLane>
    </section>
  );
}

function RequestFlows({ mode }: { mode: DeploymentMode }) {
  return (
    <div className="architecture-flow-grid-v2">
      <FlowCard
        number="01"
        title="Large upload"
        outcome="API never carries the file bytes"
        steps={[
          "API authorizes and creates a durable multipart session",
          "Browser uploads adaptive parts directly to S3/MinIO",
          "Part ETags are persisted for pause, resume, and reconciliation",
          "Completion commits the asset and a pipeline outbox event",
        ]}
      />
      <FlowCard
        number="02"
        title="Media processing"
        outcome="Every derivative becomes a traceable UUID asset"
        steps={[
          "Dispatcher publishes only committed pipeline work",
          "Normal or large worker claims the execution",
          "FFprobe/FFmpeg/Pillow create real outputs",
          "PostgreSQL records assets and transformation edges before search indexing",
        ]}
      />
      <FlowCard
        number="03"
        title="Browse and lineage"
        outcome="Search stays fast; lineage stays strongly consistent"
        steps={[
          "OpenSearch answers text/filter queries",
          "PostgreSQL hydrates authoritative asset records",
          "Redis caches hot metadata and delivery decisions",
          "Recursive PostgreSQL queries traverse ancestors and descendants",
        ]}
      />
      <FlowCard
        number="04"
        title="Media delivery"
        outcome="The serving path matches asset size and sensitivity"
        steps={[
          mode === "production" ? "CDN serves immutable thumbnails, frames, and previews" : "Local MinIO demonstrates direct object delivery",
          "Large/raw objects use short-lived presigned URLs",
          "Restricted small assets can use the authenticated proxy",
          "S3/CDN/proxy paths support HTTP Range requests",
        ]}
      />
    </div>
  );
}

function ScaleAndResilience({ mode }: { mode: DeploymentMode }) {
  const production = mode === "production";
  return (
    <>
      <section className="surface burst-path-panel">
        <div className="burst-copy"><span className="eyebrow">10× TRAINING SPIKE</span><h3>Keep repeated bytes at the edge and protect durable systems</h3><p>A 10,000-RPS event should not become 10,000 PostgreSQL queries. Requests are absorbed by CDN/S3, Redis, OpenSearch, and horizontally scaled APIs in that order.</p></div>
        <div className="burst-funnel">
          <BurstStep label="Incoming demand" value="10,000 RPS" emphasis />
          <ArrowRight />
          <BurstStep label="CDN / direct S3" value="Media bytes" />
          <ArrowRight />
          <BurstStep label="Redis / OpenSearch" value="Hot reads" />
          <ArrowRight />
          <BurstStep label="PostgreSQL" value="Writes + lineage" />
        </div>
      </section>

      <div className="resilience-card-grid">
        <ResilienceCard title="Horizontal scale" status={production ? "Production target" : "Demonstrated contract"} icon={<Server />} body={production ? "Minimum three API replicas with HPA; normal and large workers scale independently." : "Three API replicas and separate worker queues run in Compose; Kubernetes manifests define production scaling."} />
        <ResilienceCard title="Connection protection" status="Implemented" icon={<Database />} body="Bounded SQLAlchemy pools prevent replicas and workers from exhausting PostgreSQL connections." />
        <ResilienceCard title="Search degradation" status="Implemented" icon={<Search />} body="When OpenSearch is unavailable, catalog queries fall back to PostgreSQL with reduced features." />
        <ResilienceCard title="Cache degradation" status="Implemented" icon={<Layers3 />} body="Redis failures bypass metadata cache and use conservative local request limiting instead of taking down reads." />
        <ResilienceCard title="Object-store outage" status="Partial availability" icon={<HardDrive />} body="Metadata, lineage, audit, and pipeline history remain readable; upload/download byte operations return explicit 503 responses." />
        <ResilienceCard title="Availability proof" status="Must be measured" icon={<ShieldCheck />} body={production ? "99.9% requires multi-AZ managed services, failover tests, distributed load generation, and SLO reporting." : "One Docker host cannot prove 99.9% availability or 10K sustained RPS."} />
      </div>
    </>
  );
}

function ArchitectureLane({ title, note, children }: { title: string; note: string; children: React.ReactNode }) {
  return <div className="architecture-lane"><div className="architecture-lane-label"><strong>{title}</strong><span>{note}</span></div><div className="architecture-lane-nodes">{children}</div></div>;
}

function ArchitectureNode({ icon, title, note, tone }: { icon: React.ReactNode; title: string; note: string; tone: "implemented" | "external" }) {
  return <div className={`architecture-node-v2 ${tone}`}><div>{icon}</div><strong>{title}</strong><span>{note}</span></div>;
}

function ArchitectureConnector({ label }: { label: string }) {
  return <div className="architecture-connector-v2"><i /><span>{label}</span><i /></div>;
}

function FlowCard({ number, title, outcome, steps }: { number: string; title: string; outcome: string; steps: string[] }) {
  return (
    <section className="surface architecture-flow-card">
      <div className="flow-card-title"><span>{number}</span><div><h3>{title}</h3><p>{outcome}</p></div></div>
      <ol>{steps.map((step) => <li key={step}><span /><p>{step}</p></li>)}</ol>
    </section>
  );
}

function BurstStep({ label, value, emphasis = false }: { label: string; value: string; emphasis?: boolean }) {
  return <div className={`burst-step ${emphasis ? "emphasis" : ""}`}><strong>{value}</strong><span>{label}</span></div>;
}

function ResilienceCard({ title, status, icon, body }: { title: string; status: string; icon: React.ReactNode; body: string }) {
  return <section className="surface resilience-card"><div className="resilience-icon">{icon}</div><div><span>{status}</span><h3>{title}</h3><p>{body}</p></div></section>;
}
