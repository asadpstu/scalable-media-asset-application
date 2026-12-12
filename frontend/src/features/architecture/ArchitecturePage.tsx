import { useState } from "react";
import { FlaskConical, Network, ShieldCheck, Workflow } from "lucide-react";
import type { PageProps } from "@/entities";
import { Alert, Card, PageHeader, Segmented, Tabs } from "@/shared/ui";
import { FLOWS, LAYERS, MEASUREMENTS, SAFEGUARDS } from "./content";

type View = "map" | "flows" | "resilience";
type Mode = "local" | "production";

export function ArchitecturePage(_props: PageProps) {
  const [view, setView] = useState<View>("map");
  const [mode, setMode] = useState<Mode>("local");

  return (
    <>
      <PageHeader
        title="Architecture"
        description="How the platform stores, processes and serves media."
        info="Switch between what runs in this local deployment and the production target. Numbers shown are measured, not projected."
        actions={
          <Segmented
            label="Deployment"
            value={mode}
            onChange={setMode}
            options={[
              { value: "local", label: "This deployment" },
              { value: "production", label: "Production target" },
            ]}
          />
        }
      />

      <Card flush>
        <div style={{ padding: "0 12px" }}>
          <Tabs
            label="Architecture views"
            value={view}
            onChange={setView}
            items={[
              { value: "map", label: "Platform map", icon: Network },
              { value: "flows", label: "Request flows", icon: Workflow },
              { value: "resilience", label: "Scale & resilience", icon: ShieldCheck },
            ]}
          />
        </div>
        <div className="card__body">
          {view === "map" && (
            <div className="arch-map">
              {LAYERS.map((layer) => (
                <div key={layer.title}>
                  <div className="arch-layer">
                    <div className="arch-layer__label">
                      <strong>{layer.title}</strong>
                      <span className="muted text-sm">{layer.note}</span>
                    </div>
                    <div className="arch-layer__nodes">
                      {layer.nodes.map((node) => {
                        const Icon = node.icon;
                        return (
                          <div className="arch-node" key={node.title}>
                            <span className="arch-node__icon" aria-hidden><Icon size={18} /></span>
                            <strong>{mode === "local" ? node.local : node.production}</strong>
                            <span className="muted text-sm">{node.note}</span>
                          </div>
                        );
                      })}
                    </div>
                  </div>
                  {layer.link && <div className="arch-link"><span>{layer.link}</span></div>}
                </div>
              ))}
            </div>
          )}

          {view === "flows" && (
            <div className="grid-2">
              {FLOWS.map((flow, index) => (
                <div className="flow" key={flow.title}>
                  <div className="flow__head">
                    <span className="stage__index num">{index + 1}</span>
                    <div>
                      <strong>{flow.title}</strong>
                      <div className="muted text-sm">{flow.outcome}</div>
                    </div>
                  </div>
                  <ol className="flow__steps">
                    {flow.steps.map((step) => <li key={step}>{step}</li>)}
                  </ol>
                </div>
              ))}
            </div>
          )}

          {view === "resilience" && (
            <div className="stack stack--lg">
              <div>
                <div className="section-title" style={{ marginBottom: 12 }}><FlaskConical size={16} aria-hidden />Measured on a single laptop</div>
                <div className="stat-grid">
                  {MEASUREMENTS.map((item) => (
                    <div className="card" key={item.label}>
                      <div className="stat">
                        <div className="stat__head">{item.label}</div>
                        <div className="stat__value">{item.value}</div>
                        <div className="stat__note">{item.note}</div>
                      </div>
                    </div>
                  ))}
                </div>
              </div>
              <Alert tone="info" title="What a laptop can't prove">
                {mode === "local"
                  ? "One Docker host is a single point of failure, so it cannot demonstrate 99.9% availability or 10,000 req/s. Those targets need the production deployment and a distributed load test."
                  : "The production target adds multi-zone managed databases, autoscaling replicas and a CDN. Its availability and throughput still have to be measured there before they can be claimed."}
              </Alert>
              <div className="grid-3">
                {SAFEGUARDS.map((item) => (
                  <div className="flow" key={item.title}>
                    <strong>{item.title}</strong>
                    <p className="muted text-sm" style={{ marginTop: 4 }}>{item.body}</p>
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>
      </Card>
    </>
  );
}
