/** Architecture page content: data, not markup, so it stays easy to keep accurate. */
import { Activity, Boxes, Cloud, Database, Gauge, Globe2, HardDrive, Layers3, Network, RefreshCcw, Search, Server, Workflow, type LucideIcon } from "lucide-react";

export interface ArchNode {
  icon: LucideIcon;
  title: string;
  local: string;
  production: string;
  note: string;
}

export interface ArchLayer {
  title: string;
  note: string;
  link?: string;
  nodes: ArchNode[];
}

export const LAYERS: ArchLayer[] = [
  {
    title: "Clients",
    note: "Who sends requests",
    link: "HTTPS · JWT · REST + server-sent events",
    nodes: [
      { icon: Globe2, title: "Web console", local: "Web console", production: "Web console", note: "Upload, search, lineage, operations" },
      { icon: Boxes, title: "Robot pipelines", local: "Robot pipelines", production: "Robot pipelines", note: "Register assets and transformations" },
      { icon: Gauge, title: "Training jobs", local: "Training jobs", production: "Training jobs", note: "Bursty reads of datasets and previews" },
    ],
  },
  {
    title: "Edge",
    note: "Protect and route",
    link: "Small control requests only; media bytes go direct to storage",
    nodes: [
      { icon: Cloud, title: "CDN", local: "CDN-ready URLs", production: "CDN + WAF", note: "Caches immutable previews and frames" },
      { icon: Network, title: "Gateway", local: "Nginx gateway", production: "Managed load balancer", note: "Health-aware routing, retries on connection errors only" },
    ],
  },
  {
    title: "Application",
    note: "Stateless, horizontally scaled",
    link: "Bounded connection pools · durable jobs",
    nodes: [
      { icon: Server, title: "API", local: "3 API replicas", production: "Autoscaled API replicas", note: "Auth, metadata, lineage, delivery decisions" },
      { icon: Workflow, title: "Media workers", local: "Media workers", production: "Media workers", note: "Previews, thumbnails, moderate frame jobs" },
      { icon: Activity, title: "Large-media workers", local: "Large-media workers", production: "Large-media workers", note: "Full transcodes on a separate queue" },
      { icon: RefreshCcw, title: "Outbox dispatcher", local: "Outbox dispatcher", production: "Outbox dispatcher", note: "Publishes only committed work" },
    ],
  },
  {
    title: "Data",
    note: "One job per store",
    nodes: [
      { icon: Database, title: "PostgreSQL", local: "PostgreSQL", production: "PostgreSQL (multi-AZ)", note: "Source of truth: assets, lineage, jobs, quotas" },
      { icon: Layers3, title: "Redis", local: "Redis (cache + broker)", production: "Replicated Redis", note: "Cache, rate limits, job broker" },
      { icon: Search, title: "OpenSearch", local: "OpenSearch", production: "OpenSearch cluster", note: "Full-text search, filters, facets" },
      { icon: HardDrive, title: "Object storage", local: "MinIO", production: "Amazon S3", note: "Immutable objects, 1 KB to 10 GiB" },
    ],
  },
];

export interface Flow {
  title: string;
  outcome: string;
  steps: string[];
}

export const FLOWS: Flow[] = [
  {
    title: "Large upload",
    outcome: "The API never carries file bytes",
    steps: [
      "API checks quota and creates a durable multipart session",
      "Browser uploads parts in parallel straight to storage",
      "Each part's checksum tag is saved, so uploads pause and resume",
      "Completion registers the asset and queues processing in one transaction",
    ],
  },
  {
    title: "Processing",
    outcome: "Every output is a traceable asset",
    steps: [
      "Dispatcher publishes only committed work",
      "A worker on the right queue (normal or large) claims the run",
      "FFmpeg and Pillow create real outputs",
      "Assets and lineage links are written before search indexing",
    ],
  },
  {
    title: "Browse and lineage",
    outcome: "Fast search, consistent lineage",
    steps: [
      "OpenSearch answers text and filter queries",
      "PostgreSQL returns the authoritative records",
      "Redis caches hot metadata",
      "A closure table answers ancestor and descendant queries with one indexed lookup",
    ],
  },
  {
    title: "Delivery",
    outcome: "The path fits the asset",
    steps: [
      "Small immutable files: CDN-cacheable URLs",
      "Large or raw files: short-lived signed URLs to storage",
      "Restricted small files: authenticated proxy",
      "All paths support byte-range requests for video seeking",
    ],
  },
];

export interface Measurement {
  label: string;
  value: string;
  note: string;
}

/** Measured on one laptop (Apple M4, Docker: 10 CPUs, 12 GB). See docs/evidence. */
export const MEASUREMENTS: Measurement[] = [
  { label: "Sustained load, 0 errors", value: "300 req/s", note: "Mixed catalogue traffic for the full hold period" },
  { label: "Asset read latency (p95)", value: "11 ms", note: "At 300 req/s, through the gateway" },
  { label: "Lineage query speed-up", value: "30–50×", note: "Closure table vs recursive query, same data" },
  { label: "Rolling restart", value: "789 / 789", note: "Requests succeeded while every API replica restarted" },
];

export interface Safeguard {
  title: string;
  body: string;
}

export const SAFEGUARDS: Safeguard[] = [
  { title: "Overload protection", body: "Each API replica caps concurrent work and answers 503 with Retry-After instead of queueing until it falls over." },
  { title: "Noisy workspaces", body: "Per-workspace rate limits, in-flight caps and job slots. An administrator can throttle or suspend a workspace and stop only its processes." },
  { title: "Search outage", body: "Search falls back to PostgreSQL automatically. Results stay correct; text matching is simpler." },
  { title: "Cache outage", body: "Reads bypass the cache and rate limiting falls back to a conservative local limit." },
  { title: "Storage outage", body: "Metadata, lineage and history stay readable. Upload and download return a clear 503 until storage returns." },
  { title: "Worker crash", body: "Jobs are acknowledged late and stages are idempotent, so a crashed run is retried without duplicate outputs." },
];
