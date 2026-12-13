import { useState } from "react";
import {
  Layers,
  CheckCircle2,
  Filter,
  Code2,
  BarChart3,
} from "lucide-react";
import InteractiveTrendChart from "./InteractiveTrendChart.jsx";
import { fmtPercent, fmtNumber } from "../utils.js";

function getFailureReason(service) {
  const reason = String(service.mup_reason || "").trim();
  if (reason && !["N/A", "NONE", "NORMAL", "UNKNOWN"].includes(reason.toUpperCase())) return reason;

  const features = service.mup_features || {};
  const failureType = String(features.failure_type || "").trim();
  if (failureType && !["N/A", "NONE", "NORMAL", "UNKNOWN"].includes(failureType.toUpperCase())) {
    return `Detected failure signature: ${failureType}`;
  }

  const heapFill = Number(features.heap_fill_ratio);
  if (Number.isFinite(heapFill) && heapFill >= 0.85) {
    return `Heap is near its configured limit (${fmtNumber(heapFill * 100, 1)}% used).`;
  }
  const memoryDelta = Number(features.memory_change_5min);
  if (Number.isFinite(memoryDelta) && memoryDelta > 0) {
    return `Memory usage is increasing (${fmtNumber(memoryDelta, 1)} MB over 5 minutes).`;
  }
  const gcSpikes = Number(features.gc_spike_count);
  if (Number.isFinite(gcSpikes) && gcSpikes > 0) {
    return `${gcSpikes} abnormal garbage-collection burst${gcSpikes === 1 ? "" : "s"} detected.`;
  }
  return "MUP flagged elevated memory-failure risk; no specific failure cause was provided.";
}

function MemoryRiskChart({ services }) {
  const ranked = [...services]
    .sort((a, b) => Number(b.memory_probability || 0) - Number(a.memory_probability || 0))
    .slice(0, 8);

  return (
    <div
      style={{
        background: "var(--bg-surface)",
        border: "1px solid var(--border-subtle)",
        borderRadius: "var(--radius-lg)",
        padding: "16px 18px",
      }}
    >
      <div style={{ display: "flex", alignItems: "center", gap: "8px", marginBottom: "14px" }}>
        <BarChart3 size={16} color="var(--accent)" />
        <h2 style={{ fontSize: "14px", fontWeight: 700, color: "var(--text-primary)" }}>
          Memory failure probability by service
        </h2>
      </div>
      {ranked.length === 0 ? (
        <div style={{ fontSize: "13px", color: "var(--text-muted)" }}>No services match this filter.</div>
      ) : (
        <div role="img" aria-label="Memory failure probability by service">
          {ranked.map((service) => {
            const probability = Math.min(1, Math.max(0, Number(service.memory_probability) || 0));
            const alarm = Boolean(service.memory_alarm);
            const color = alarm ? "var(--critical)" : "var(--warning)";
            return (
              <div key={service.service} style={{ display: "grid", gridTemplateColumns: "minmax(100px, 1fr) 3fr 48px", gap: "10px", alignItems: "center", marginBottom: "10px" }}>
                <span style={{ color: "var(--text-secondary)", fontSize: "12px", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                  {service.service}
                </span>
                <div
                  role="meter"
                  aria-label={`${service.service} memory failure probability`}
                  aria-valuemin={0}
                  aria-valuemax={100}
                  aria-valuenow={Math.round(probability * 100)}
                  style={{ height: "8px", borderRadius: "5px", background: "var(--bg-input)", overflow: "hidden" }}
                >
                  <div style={{ height: "100%", width: `${probability * 100}%`, background: color, borderRadius: "5px" }} />
                </div>
                <span className="font-mono" style={{ textAlign: "right", fontSize: "12px", fontWeight: 700, color }}>
                  {fmtPercent(probability)}
                </span>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}

export default function MupFeaturesTab({ dashboard, onSelectService }) {
  const [selectedSvc, setSelectedSvc] = useState("all");

  if (!dashboard) {
    return (
      <div
        style={{
          background: "var(--bg-surface)",
          border: "1px dashed var(--border-muted)",
          borderRadius: "var(--radius-lg)",
          padding: "40px",
          textAlign: "center",
          color: "var(--text-muted)",
        }}
      >
        No MUP telemetry data is currently available from the gateway.
      </div>
    );
  }

  const mup = dashboard.mup || {};
  // Services with memory alarm or elevated memory risk (> 0.20)
  const services = (dashboard.services || []).filter(
    (s) => s.memory_alarm || (s.memory_probability || 0) > 0.2
  );
  const derivedFeatures = mup.derived_features || [];

  const filteredServices = services.filter(
    (service) => selectedSvc === "all" || service.service === selectedSvc
  );
  const averageRisk = services.length
    ? services.reduce((sum, service) => sum + Number(service.memory_probability || 0), 0) / services.length
    : 0;
  const trendService = filteredServices[0];
  const trendHistory = (trendService?.history || []).filter((sample) => sample.mem != null);

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "24px" }}>
      {/* Tab Header */}
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: "12px" }}>
        <div>
          <h1 style={{ fontSize: "18px", fontWeight: 800, color: "var(--text-primary)", display: "flex", alignItems: "center", gap: "8px" }}>
            <Layers size={20} color="var(--accent)" />
            Memory Leak Telemetry & Heap Engineering Signals (Component 3)
          </h1>
          <p style={{ fontSize: "13px", color: "var(--text-secondary)", marginTop: "2px" }}>
            High-order memory derivatives detecting progressive leak patterns prior to JVM/container OOMKill eviction.
          </p>
        </div>

        {/* Microservice Filter Dropdown */}
        <div style={{ display: "flex", gap: "10px", alignItems: "center" }}>
          <div style={{ display: "flex", alignItems: "center", gap: "6px", fontSize: "13px", color: "var(--text-secondary)" }}>
            <Filter size={14} />
            <span>Target Service:</span>
          </div>
          <select
            value={selectedSvc}
            onChange={(e) => setSelectedSvc(e.target.value)}
            style={{
              padding: "7px 12px",
              borderRadius: "var(--radius-md)",
              border: "1px solid var(--border-subtle)",
              background: "var(--bg-input)",
              color: "var(--text-primary)",
              fontSize: "13px",
              fontWeight: 600,
              cursor: "pointer",
            }}
          >
            <option value="all">All Elevated Services ({services.length})</option>
            {services.map((s) => (
              <option key={s.service} value={s.service}>
                {s.service} ({s.runtime})
              </option>
            ))}
          </select>
        </div>
      </div>

      {/* Memory risk overview */}
      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(220px, 1fr))", gap: "12px" }}>
        {[
          { label: "Elevated services", value: services.length, color: "var(--accent-text)" },
          { label: "Average failure probability", value: fmtPercent(averageRisk), color: "var(--text-primary)" },
        ].map((metric) => (
          <div key={metric.label} style={{ background: "var(--bg-surface)", border: "1px solid var(--border-subtle)", borderRadius: "var(--radius-md)", padding: "12px 14px" }}>
            <div style={{ fontSize: "11px", color: "var(--text-muted)", textTransform: "uppercase", fontWeight: 700 }}>{metric.label}</div>
            <div className="font-mono tabular-nums" style={{ fontSize: "20px", fontWeight: 800, marginTop: "4px", color: metric.color }}>{metric.value}</div>
          </div>
        ))}
      </div>

      {/* Live memory charts use recorded risk and RAM samples only. */}
      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(320px, 1fr))", gap: "16px" }}>
        <MemoryRiskChart services={filteredServices} />
        <div style={{ minWidth: 0 }}>
          {trendService && (
            trendHistory.length >= 2 ? (
              <InteractiveTrendChart
                history={trendHistory}
                threshold={80}
                thresholdLabel="RAM pressure (80%)"
                metricKey="mem"
                color={trendService.memory_alarm ? "var(--critical)" : "var(--accent)"}
                title={`RAM utilization trend · ${trendService.service}`}
                subtitle="Recorded RAM samples"
                valueLabel="RAM"
                formatValue={(value) => `${fmtNumber(value, 1)}%`}
                showAuxiliaryMetrics={false}
              />
            ) : (
              <div style={{ minHeight: "110px", display: "grid", placeItems: "center", background: "var(--bg-surface)", border: "1px solid var(--border-subtle)", borderRadius: "var(--radius-lg)", padding: "16px", color: "var(--text-muted)", fontSize: "13px" }}>
                RAM trend for {trendService.service} will appear after 2 recorded samples.
              </div>
            )
          )}
          {!trendService && (
            <div style={{ height: "100%", minHeight: "110px", display: "grid", placeItems: "center", background: "var(--bg-surface)", border: "1px solid var(--border-subtle)", borderRadius: "var(--radius-lg)", padding: "16px", color: "var(--text-muted)", fontSize: "13px" }}>
              Select a matching service to see its RAM trend.
            </div>
          )}
        </div>
      </div>

      {/* Live Service Cards Grid */}
      {services.length === 0 ? (
        <div
          style={{
            background: "var(--bg-surface)",
            border: "1px dashed var(--border-muted)",
            borderRadius: "var(--radius-lg)",
            padding: "36px",
            textAlign: "center",
            color: "var(--healthy)",
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
            gap: "10px",
          }}
        >
          <CheckCircle2 size={18} />
          <span>All monitored services report nominal heap saturation and stable garbage collection profiles.</span>
        </div>
      ) : (
        <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(360px, 1fr))", gap: "16px" }}>
          {filteredServices.map((s) => {
            const m = s.mup_features || {};
            const memProb = Number(s.memory_probability || 0);
            const isAlarm = Boolean(s.memory_alarm);
            const heapFill =
              m.heap_fill_ratio != null
                ? m.heap_fill_ratio
                : m.heap_max
                ? m.heap_mb_used / m.heap_max
                : 0;

            const heapColor =
              heapFill > 0.85 ? "var(--critical)" : heapFill > 0.65 ? "var(--warning)" : "var(--healthy)";

            return (
              <div
                key={s.service}
                style={{
                  background: "var(--bg-surface)",
                  border: "1px solid var(--border-subtle)",
                  borderLeft: `4px solid ${isAlarm ? "var(--critical)" : "var(--warning)"}`,
                  borderRadius: "var(--radius-lg)",
                  padding: "16px 18px",
                  display: "flex",
                  flexDirection: "column",
                  gap: "12px",
                  cursor: "pointer",
                  transition: "transform var(--transition-fast), border-color var(--transition-fast)",
                }}
                onClick={() => onSelectService?.(s)}
              >
                {/* Card Header */}
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start" }}>
                  <div>
                    <div style={{ display: "flex", alignItems: "center", gap: "8px" }}>
                      <span style={{ fontWeight: 800, fontSize: "14px", color: "var(--text-primary)" }}>
                        {s.service}
                      </span>
                      <span
                        style={{
                          fontSize: "13px",
                          fontFamily: "var(--font-mono)",
                          background: "var(--bg-surface-elevated)",
                          padding: "2px 6px",
                          borderRadius: "4px",
                          border: "1px solid var(--border-subtle)",
                          color: "var(--text-secondary)",
                        }}
                      >
                        {s.runtime}
                      </span>
                    </div>
                    <div style={{ fontSize: "13px", color: "var(--text-muted)", marginTop: "2px" }}>
                      Project: {s.project}
                    </div>
                  </div>

                  <div style={{ textAlign: "right" }}>
                    <div
                      className="font-mono tabular-nums"
                      style={{ fontSize: "18px", fontWeight: 800, color: isAlarm ? "var(--critical)" : "var(--text-primary)" }}
                    >
                      {fmtPercent(memProb)}
                    </div>
                    <div style={{ fontSize: "13px", textTransform: "uppercase", color: "var(--text-muted)" }}>
                      Failure Prob
                    </div>
                  </div>
                </div>

                {/* Heap Saturation Bar */}
                <div>
                  <div style={{ display: "flex", justifyContent: "space-between", fontSize: "13px", marginBottom: "4px" }}>
                    <span style={{ color: "var(--text-secondary)", fontWeight: 600 }}>Heap Allocation Headroom</span>
                    <span className="font-mono" style={{ fontWeight: 700, color: heapColor }}>
                      {(heapFill * 100).toFixed(1)}% ({m.heap_mb_used != null ? Math.round(m.heap_mb_used) : "—"} /{" "}
                      {m.heap_max != null ? Math.round(m.heap_max) : "—"} MB)
                    </span>
                  </div>
                  <div
                    style={{
                      width: "100%",
                      height: "6px",
                      background: "var(--bg-input)",
                      borderRadius: "3px",
                      overflow: "hidden",
                    }}
                  >
                    <div
                      style={{
                        width: `${Math.min(100, Math.max(0, heapFill * 100))}%`,
                        height: "100%",
                        background: heapColor,
                        borderRadius: "3px",
                        transition: "width 0.3s ease",
                      }}
                    />
                  </div>
                </div>

                {/* 4-Metric Primary Grid */}
                <div
                  style={{
                    display: "grid",
                    gridTemplateColumns: "1fr 1fr",
                    gap: "8px",
                    background: "var(--bg-surface-elevated)",
                    padding: "10px 12px",
                    borderRadius: "var(--radius-md)",
                    border: "1px solid var(--border-subtle)",
                  }}
                >
                  <div>
                    <div style={{ fontSize: "13px", color: "var(--text-muted)", textTransform: "uppercase", fontWeight: 600 }}>
                      RAM Utilization
                    </div>
                    <div className="font-mono tabular-nums" style={{ fontSize: "13px", fontWeight: 700 }}>
                      {m.ram_percent != null ? `${fmtNumber(m.ram_percent, 1)}%` : "—"}
                    </div>
                  </div>
                  <div>
                    <div style={{ fontSize: "13px", color: "var(--text-muted)", textTransform: "uppercase", fontWeight: 600 }}>
                      5m Memory Delta
                    </div>
                    <div
                      className="font-mono tabular-nums"
                      style={{
                        fontSize: "13px",
                        fontWeight: 700,
                        color: (m.memory_change_5min || 0) > 0 ? "var(--warning)" : "inherit",
                      }}
                    >
                      {m.memory_change_5min != null ? `${m.memory_change_5min > 0 ? "+" : ""}${fmtNumber(m.memory_change_5min, 1)} MB` : "—"}
                    </div>
                  </div>
                  <div>
                    <div style={{ fontSize: "13px", color: "var(--text-muted)", textTransform: "uppercase", fontWeight: 600 }}>
                      GC Bursts / Total
                    </div>
                    <div className="font-mono tabular-nums" style={{ fontSize: "13px", fontWeight: 700 }}>
                      {m.gc_spike_count != null ? m.gc_spike_count : "—"} / {m.gc_count != null ? m.gc_count : "—"}
                    </div>
                  </div>
                  <div>
                    <div style={{ fontSize: "13px", color: "var(--text-muted)", textTransform: "uppercase", fontWeight: 600 }}>
                      Time-to-OOM Slope
                    </div>
                    <div
                      className="font-mono tabular-nums"
                      style={{
                        fontSize: "13px",
                        fontWeight: 700,
                        color: (m.time_to_oom_slope || 0) > 0.05 ? "var(--critical)" : "inherit",
                      }}
                    >
                      {m.time_to_oom_slope != null ? fmtNumber(m.time_to_oom_slope, 4) : "—"}
                    </div>
                  </div>
                </div>

                {/* Engineered Feature Signals */}
                <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: "4px 12px", fontSize: "13px" }}>
                  <div style={{ display: "flex", justifyContent: "space-between" }}>
                    <span style={{ color: "var(--text-muted)" }}>Acceleration:</span>
                    <span className="font-mono" style={{ fontWeight: 600 }}>
                      {m.memory_acceleration != null ? fmtNumber(m.memory_acceleration, 2) : "—"}
                    </span>
                  </div>
                  <div style={{ display: "flex", justifyContent: "space-between" }}>
                    <span style={{ color: "var(--text-muted)" }}>GC Pressure:</span>
                    <span className="font-mono" style={{ fontWeight: 600 }}>
                      {m.gc_pressure_index != null ? fmtNumber(m.gc_pressure_index, 3) : "—"}
                    </span>
                  </div>
                  <div style={{ display: "flex", justifyContent: "space-between" }}>
                    <span style={{ color: "var(--text-muted)" }}>Growth Velocity:</span>
                    <span className="font-mono" style={{ fontWeight: 600 }}>
                      {m.memory_growth_velocity != null ? fmtNumber(m.memory_growth_velocity, 4) : "—"}
                    </span>
                  </div>
                  <div style={{ display: "flex", justifyContent: "space-between" }}>
                    <span style={{ color: "var(--text-muted)" }}>Leak Momentum:</span>
                    <span className="font-mono" style={{ fontWeight: 600 }}>
                      {m.ram_leak_momentum != null ? fmtNumber(m.ram_leak_momentum, 3) : "—"}
                    </span>
                  </div>
                </div>

                <div
                  style={{
                    padding: "8px 10px",
                    background: isAlarm ? "var(--critical-bg)" : "var(--warning-bg)",
                    border: `1px solid ${isAlarm ? "var(--critical-border)" : "var(--warning-border)"}`,
                    borderRadius: "var(--radius-sm)",
                    fontSize: "12px",
                    color: isAlarm ? "var(--critical-text)" : "var(--warning-text)",
                  }}
                >
                  <strong>Failure reason:</strong> {getFailureReason(s)}
                </div>
                <button
                  type="button"
                  onClick={(event) => {
                    event.stopPropagation();
                    onSelectService?.(s);
                  }}
                  style={{ alignSelf: "flex-start", border: "1px solid var(--border-subtle)", borderRadius: "var(--radius-md)", background: "var(--bg-surface-elevated)", color: "var(--text-primary)", padding: "7px 10px", fontSize: "12px", fontWeight: 700, cursor: "pointer" }}
                >
                  View service details
                </button>
              </div>
            );
          })}
        </div>
      )}

      {/* Feature Engineering Architecture & Formulas */}
      <div
        style={{
          background: "var(--bg-surface)",
          border: "1px solid var(--border-subtle)",
          borderRadius: "var(--radius-lg)",
          padding: "18px 20px",
        }}
      >
        <div style={{ display: "flex", alignItems: "center", gap: "8px", marginBottom: "14px" }}>
          <Code2 size={16} color="var(--accent)" />
          <h2 style={{ fontSize: "14px", fontWeight: 700, color: "var(--text-primary)" }}>
            Engineered Memory Derivatives & Mathematical Formulas
          </h2>
        </div>

        <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(320px, 1fr))", gap: "12px" }}>
          {derivedFeatures.map((feat) => (
            <div
              key={feat.name}
              style={{
                background: "var(--bg-surface-elevated)",
                border: "1px solid var(--border-subtle)",
                borderRadius: "var(--radius-md)",
                padding: "12px 14px",
              }}
            >
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: "6px" }}>
                <span style={{ fontWeight: 700, fontSize: "13px", color: "var(--text-primary)" }}>{feat.label}</span>
                <span
                  style={{
                    fontSize: "13px",
                    fontFamily: "var(--font-mono)",
                    background: "var(--accent-bg)",
                    color: "var(--accent-text)",
                    padding: "1px 6px",
                    borderRadius: "4px",
                  }}
                >
                  Derivative
                </span>
              </div>
              <div
                className="font-mono"
                style={{
                  fontSize: "13px",
                  padding: "6px 8px",
                  background: "var(--bg-input)",
                  borderRadius: "4px",
                  marginBottom: "6px",
                  color: "var(--accent-text)",
                  border: "1px solid var(--border-subtle)",
                  overflowX: "auto",
                }}
              >
                {feat.formula}
              </div>
              <div style={{ fontSize: "13px", color: "var(--text-secondary)", lineHeight: 1.4 }}>
                {feat.desc}
              </div>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}
