import React, { useEffect, useState } from 'react';
import {
  ResponsiveContainer, LineChart, Line, XAxis, YAxis, CartesianGrid, Tooltip, Legend,
} from 'recharts';
import { Activity, AlertTriangle, CheckCircle2, HelpCircle, RefreshCw } from 'lucide-react';
import { api, DriftReport, DriftMetric } from '../services/api';
import { Spinner } from '../components/ui/Spinner';

const STATUS_STYLES: Record<string, { label: string; badge: string; dot: string }> = {
  ok: { label: 'OK', badge: 'bg-emerald-100 text-emerald-700 dark:bg-emerald-500/15 dark:text-emerald-300', dot: 'bg-emerald-500' },
  warning: { label: 'Warning', badge: 'bg-amber-100 text-amber-700 dark:bg-amber-500/15 dark:text-amber-300', dot: 'bg-amber-500' },
  drift: { label: 'Drift', badge: 'bg-red-100 text-red-700 dark:bg-red-500/15 dark:text-red-300', dot: 'bg-red-500' },
  insufficient_data: { label: 'Not enough data', badge: 'bg-slate-100 text-slate-600 dark:bg-slate-500/15 dark:text-slate-300', dot: 'bg-slate-400' },
};

const tooltipStyle = {
  backgroundColor: 'rgba(15,23,42,0.92)',
  border: 'none',
  borderRadius: '0.75rem',
  color: '#e2e8f0',
  fontSize: '12px',
};

const StatusBadge: React.FC<{ status: string }> = ({ status }) => {
  const style = STATUS_STYLES[status] || STATUS_STYLES.insufficient_data;
  return (
    <span className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-xs font-semibold ${style.badge}`}>
      <span className={`h-1.5 w-1.5 rounded-full ${style.dot}`} />
      {style.label}
    </span>
  );
};

function formatValue(metric: DriftMetric, value?: number | null): string {
  if (value === null || value === undefined) return '—';
  if (metric.unit === 'absolute_change') return `${(value * 100).toFixed(1)} pts`;
  if (metric.unit === 'relative_change') return `${(value * 100).toFixed(1)}%`;
  if (metric.unit === 'psi' || metric.unit === 'cosine_distance') return value.toFixed(3);
  return value.toString();
}

export const ModelHealthPage: React.FC = () => {
  const [report, setReport] = useState<DriftReport | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  const load = () => {
    setError(null);
    api
      .getDrift(7)
      .then(setReport)
      .catch((e) => setError(e.message));
  };

  useEffect(load, []);

  const snapshotBaseline = async () => {
    setSaving(true);
    setNotice(null);
    try {
      const res = await api.snapshotDriftBaseline(7);
      setNotice(`${res.message} (${res.sample_size} requests)`);
      load();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not save the baseline');
    } finally {
      setSaving(false);
    }
  };

  if (error) {
    return (
      <div className="flex h-full items-center justify-center">
        <div className="rounded-2xl bg-red-50 px-6 py-4 text-sm text-red-600 dark:bg-red-500/10 dark:text-red-400">{error}</div>
      </div>
    );
  }
  if (!report) {
    return <div className="flex h-full items-center justify-center"><Spinner size="lg" /></div>;
  }

  const insufficient = report.overall_status === 'insufficient_data';
  const trendData = report.trend.map((p) => ({
    ...p,
    label: new Date(p.date).toLocaleDateString(undefined, { month: 'short', day: 'numeric' }),
  }));

  return (
    <div className="h-full overflow-y-auto">
      <div className="mx-auto max-w-7xl space-y-6 px-6 py-8">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div>
            <h1 className="text-2xl font-bold tracking-tight text-slate-900 dark:text-white">Model Health</h1>
            <p className="mt-1 text-sm text-slate-500 dark:text-slate-400">
              Baseline vs the last {report.window_days} days of chat traffic. Drift is a signal, not proof of a problem.
            </p>
          </div>
          <div className="flex items-center gap-3">
            <StatusBadge status={report.overall_status} />
            <button
              onClick={snapshotBaseline}
              disabled={saving || report.current.sample_size === 0}
              className="inline-flex items-center gap-2 rounded-xl border border-slate-200 bg-white px-3 py-2 text-sm font-medium text-slate-700 shadow-sm hover:bg-slate-50 disabled:opacity-50 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-200"
            >
              <RefreshCw className={`h-4 w-4 ${saving ? 'animate-spin' : ''}`} />
              Set baseline
            </button>
          </div>
        </div>

        {notice && (
          <div className="rounded-xl bg-emerald-50 px-4 py-3 text-sm text-emerald-700 dark:bg-emerald-500/10 dark:text-emerald-300">{notice}</div>
        )}

        {insufficient && (
          <div className="flex items-start gap-3 rounded-2xl border border-slate-200 bg-white p-5 text-sm text-slate-600 dark:border-slate-700/60 dark:bg-slate-800/50 dark:text-slate-300">
            <HelpCircle className="mt-0.5 h-5 w-5 text-slate-400" />
            <div>
              <p className="font-semibold text-slate-800 dark:text-slate-100">Not enough data yet</p>
              <p className="mt-1">
                Each window needs at least {report.min_samples} logged chat requests. Current window: {report.current.sample_size}.
                Baseline: {report.baseline.sample_size}. Use the assistant as usual, or run the simulation script.
              </p>
            </div>
          </div>
        )}

        {/* Window strip */}
        <div className="grid gap-4 sm:grid-cols-3">
          <div className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm dark:border-slate-700/60 dark:bg-slate-800/50">
            <p className="flex items-center gap-2 text-xs font-medium text-slate-400"><Activity className="h-3.5 w-3.5" /> Baseline</p>
            <p className="mt-1 text-xl font-bold text-slate-900 dark:text-white">{report.baseline.sample_size}</p>
            <p className="text-xs text-slate-400">requests · {report.baseline.source === 'snapshot' ? 'admin snapshot' : 'first requests'}</p>
          </div>
          <div className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm dark:border-slate-700/60 dark:bg-slate-800/50">
            <p className="flex items-center gap-2 text-xs font-medium text-slate-400"><Activity className="h-3.5 w-3.5" /> Current window</p>
            <p className="mt-1 text-xl font-bold text-slate-900 dark:text-white">{report.current.sample_size}</p>
            <p className="text-xs text-slate-400">requests · last {report.window_days} days</p>
          </div>
          <div className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm dark:border-slate-700/60 dark:bg-slate-800/50">
            <p className="flex items-center gap-2 text-xs font-medium text-slate-400"><Activity className="h-3.5 w-3.5" /> Minimum sample</p>
            <p className="mt-1 text-xl font-bold text-slate-900 dark:text-white">{report.min_samples}</p>
            <p className="text-xs text-slate-400">requests per window</p>
          </div>
        </div>

        {/* Trend chart */}
        <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm dark:border-slate-700/60 dark:bg-slate-800/50">
          <h3 className="text-sm font-bold text-slate-800 dark:text-slate-100">Retrieval quality over time</h3>
          <p className="mt-0.5 text-xs text-slate-400">Daily average top-1 similarity and no-match rate</p>
          <div className="mt-4 h-64">
            {trendData.length === 0 ? (
              <div className="flex h-full items-center justify-center text-sm text-slate-400">No requests in this window yet.</div>
            ) : (
              <ResponsiveContainer width="100%" height="100%">
                <LineChart data={trendData} margin={{ top: 5, right: 10, left: -20, bottom: 0 }}>
                  <CartesianGrid strokeDasharray="3 3" stroke="rgba(100,116,139,0.15)" />
                  <XAxis dataKey="label" tick={{ fontSize: 10 }} interval="preserveStartEnd" minTickGap={24} />
                  <YAxis domain={[0, 1]} tick={{ fontSize: 10 }} />
                  <Tooltip contentStyle={tooltipStyle} />
                  <Legend wrapperStyle={{ fontSize: 11 }} />
                  <Line type="monotone" dataKey="avg_top1_similarity" name="Top-1 similarity" stroke="#3d6def" strokeWidth={2} dot={false} connectNulls />
                  <Line type="monotone" dataKey="no_match_rate" name="No-match rate" stroke="#f59e0b" strokeWidth={2} dot={false} connectNulls />
                </LineChart>
              </ResponsiveContainer>
            )}
          </div>
        </div>

        {/* Metric table */}
        <div className="overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-sm dark:border-slate-700/60 dark:bg-slate-800/50">
          <table className="min-w-full divide-y divide-slate-200 text-sm dark:divide-slate-700">
            <thead className="bg-slate-50 text-left text-xs uppercase tracking-wide text-slate-500 dark:bg-slate-900/40 dark:text-slate-400">
              <tr>
                <th className="px-4 py-3">Metric</th>
                <th className="px-4 py-3">Status</th>
                <th className="px-4 py-3">Baseline</th>
                <th className="px-4 py-3">Current</th>
                <th className="px-4 py-3">Score</th>
                <th className="px-4 py-3">Warn / drift</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100 dark:divide-slate-700/60">
              {report.metrics.map((m) => (
                <tr key={m.name}>
                  <td className="px-4 py-3">
                    <p className="font-medium text-slate-800 dark:text-slate-100">{m.name.replace(/_/g, ' ')}</p>
                    <p className="text-xs text-slate-400">{m.message}</p>
                  </td>
                  <td className="px-4 py-3"><StatusBadge status={m.status} /></td>
                  <td className="px-4 py-3 text-slate-600 dark:text-slate-300">{formatValue(m, m.baseline_value)}</td>
                  <td className="px-4 py-3 text-slate-600 dark:text-slate-300">{formatValue(m, m.current_value)}</td>
                  <td className="px-4 py-3 font-mono text-xs text-slate-600 dark:text-slate-300">{formatValue(m, m.score)}</td>
                  <td className="px-4 py-3 text-xs text-slate-500 dark:text-slate-400">
                    {formatValue(m, m.threshold_warning)} / {formatValue(m, m.threshold_drift)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>

        <div className="flex items-start gap-2 text-xs text-slate-400">
          {report.overall_status === 'ok' ? (
            <CheckCircle2 className="mt-0.5 h-4 w-4 text-emerald-500" />
          ) : (
            <AlertTriangle className="mt-0.5 h-4 w-4 text-amber-500" />
          )}
          <p>
            Thresholds: PSI 0.10 warns, 0.25 means drift. Query embeddings come from the retrieval call and no message text is stored.
          </p>
        </div>
      </div>
    </div>
  );
};
