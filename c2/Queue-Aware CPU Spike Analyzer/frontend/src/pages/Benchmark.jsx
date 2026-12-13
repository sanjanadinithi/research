import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../api.js";

export default function Benchmark() {
  const [status, setStatus] = useState("Loading cached results…");
  const [results, setResults] = useState([]);
  const [busy, setBusy] = useState(false);
  const [running, setRunning] = useState(false);
  const [elapsed, setElapsed] = useState(0);
  const wasRunning = useRef(false);

  const best = results.reduce(
    (acc, m) => {
      const f1 = parseFloat(m.f1 ?? m.f1_score ?? NaN);
      const lead = parseFloat(m.mean_lead_s ?? m.lead_time ?? NaN);
      return {
        f1: !isNaN(f1) && (acc.f1 === null || f1 > acc.f1) ? f1 : acc.f1,
        lead: !isNaN(lead) && (acc.lead === null || lead > acc.lead) ? lead : acc.lead,
      };
    },
    { f1: null, lead: null }
  );
  const fmt4 = (v) => (typeof v === "number" && !isNaN(v) ? v.toFixed(4) : v ?? "");

  const renderBenchmark = (r) => {
    setResults(r.results || []);
  };

  const runBenchmark = async () => {
    setStatus("Running live benchmark (empirical + feature-set models)… this can take a few minutes.");
    setBusy(true);
    try {
      const r = await api("/api/benchmark/run", { method: "POST", body: JSON.stringify({}) });
      renderBenchmark(r);
      setStatus(`Done at ${new Date((r.timestamp || Date.now() / 1000) * 1000).toLocaleTimeString()}.`);
    } catch (e) {
      setStatus(
        /already in progress/i.test(e.message)
          ? "A benchmark run is already in progress — results will load automatically when it finishes."
          : `Benchmark failed: ${e.message}`
      );
    } finally {
      setBusy(false);
    }
  };

  const loadCache = useCallback(async () => {
    try {
      const r = await api("/api/benchmark/results");
      renderBenchmark(r);
      setStatus("Showing cached results.");
    } catch (e) {
      setStatus(e.message);
    }
  }, []);

  // auto-load cache on open + track live runs across navigation
  useEffect(() => {
    const pollStatus = async () => {
      try {
        const s = await api("/api/benchmark/status");
        if (wasRunning.current && !s.running) loadCache();
        wasRunning.current = s.running;
        setRunning(s.running);
        setElapsed(s.elapsed || 0);
      } catch {
        /* backend unreachable — leave last state */
      }
    };
    loadCache();
    pollStatus();
    const t = setInterval(pollStatus, 5000);
    return () => clearInterval(t);
  }, [loadCache]);

  return (
    <section className="page active" id="page-benchmark">
      <div className="page-head">
        <h2>Benchmark</h2>
        <div className="spacer" />
        <button className="btn small" onClick={loadCache}>
          Load cached results
        </button>
        <button className="btn primary small" disabled={busy || running} onClick={runBenchmark}>
          Run live benchmark
        </button>
      </div>
      <p className="muted">
        {running
          ? `Live benchmark running (${elapsed}s elapsed)… you can browse other tabs; results load automatically when it finishes.`
          : status}
      </p>
      <div className="stat-tiles">
        <div className="kpi k1 g-blue">
          <span className="chip">▨</span>
          <div>
            <small>Models evaluated</small>
            <b>{results.length || "—"}</b>
          </div>
        </div>
        <div className="kpi k2">
          <span className="chip">◉</span>
          <div>
            <small>Best F1</small>
            <b>{best.f1 !== null ? best.f1.toFixed(3) : "—"}</b>
          </div>
        </div>
        <div className="kpi k3 g-teal">
          <span className="chip">≋</span>
          <div>
            <small>Best mean lead (s)</small>
            <b>{best.lead !== null ? best.lead.toFixed(1) : "—"}</b>
          </div>
        </div>
      </div>
      <div className="card chart-card">
        <div className="chart-head">
          <h3>Model comparison (A–E feature representations)</h3>
          <span className="live-dot" />
        </div>
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Model</th>
                <th>Precision</th>
                <th>Recall</th>
                <th>F1-Score</th>
                <th>Threshold</th>
              </tr>
            </thead>
            <tbody>
              {results.length ? (
                results.map((m, i) => (
                  <tr key={i}>
                    <td>{m.model || m.model_name || ""}</td>
                    <td>{fmt4(m.precision)}</td>
                    <td>{fmt4(m.recall)}</td>
                    <td>{fmt4(m.f1_score ?? m.f1)}</td>
                    <td>{fmt4(m.threshold)}</td>
                  </tr>
                ))
              ) : (
                <tr>
                  <td colSpan="5" className="muted">
                    Run the benchmark to populate.
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </div>
    </section>
  );
}
