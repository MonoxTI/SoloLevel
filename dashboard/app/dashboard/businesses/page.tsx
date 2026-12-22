"use client";

import { useEffect, useState, type FormEvent } from "react";
import {
  getBusinesses, saveBusiness, deleteBusiness, setBusinessTaskDone,
  type Business,
} from "@/lib/api";

const EMPTY = { name: "", details: "", amount: "", employee: "", tasks: "" };

const INPUT = `w-full bg-bg-3 border border-border rounded px-3 py-2 text-xs text-ink
               placeholder:text-muted focus:border-cyan/50 focus:outline-none`;

const zar = (n: number) => `R${n.toLocaleString("en-ZA", { maximumFractionDigits: 2 })}`;

export default function BusinessesPage() {
  const [businesses, setBusinesses] = useState<Business[]>([]);
  const [loading, setLoading]       = useState(true);
  const [error, setError]           = useState("");
  const [form, setForm]             = useState(EMPTY);
  const [editId, setEditId]         = useState<string | null>(null);
  const [showForm, setShowForm]     = useState(false);
  const [saving, setSaving]         = useState(false);

  useEffect(() => {
    getBusinesses()
      .then(setBusinesses)
      .catch(() => setError("Couldn't load businesses. Is the Python API running?"))
      .finally(() => setLoading(false));
  }, []);

  const replace = (b: Business) =>
    setBusinesses(prev => prev.some(x => x.id === b.id)
      ? prev.map(x => x.id === b.id ? b : x)
      : [...prev, b]);

  const openForm = (b?: Business) => {
    setEditId(b?.id ?? null);
    setForm(b ? {
      name: b.name, details: b.details, amount: String(b.monthly_amount),
      employee: b.employee, tasks: b.tasks.map(t => t.title).join("\n"),
    } : EMPTY);
    setError("");
    setShowForm(true);
  };

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setSaving(true);
    setError("");
    try {
      replace(await saveBusiness({
        name: form.name.trim(),
        details: form.details.trim(),
        monthly_amount: Number(form.amount),
        employee: form.employee.trim(),
        tasks: form.tasks.split("\n").map(t => t.trim()).filter(Boolean),
      }, editId));
      setShowForm(false);
    } catch {
      setError("Couldn't save that business.");
    } finally {
      setSaving(false);
    }
  };

  const toggle = async (businessId: string, taskId: string, done: boolean) => {
    setError("");
    try {
      replace(await setBusinessTaskDone(businessId, taskId, done));
    } catch {
      setError("Couldn't update that task.");
    }
  };

  const remove = async (b: Business) => {
    if (!confirm(`Delete ${b.name} and its monthly tasks?`)) return;
    setError("");
    try {
      await deleteBusiness(b.id);
      setBusinesses(prev => prev.filter(x => x.id !== b.id));
      if (editId === b.id) setShowForm(false);
    } catch {
      setError("Couldn't delete that business.");
    }
  };

  const total = businesses.reduce((sum, b) => sum + b.monthly_amount, 0);
  const tasks = businesses.flatMap(b => b.tasks);
  const done  = tasks.filter(t => t.done).length;
  const employees = Array.from(new Set(businesses.map(b => b.employee).filter(Boolean)));
  const month = new Date().toLocaleDateString("en-ZA", { month: "long", year: "numeric" });

  return (
    <div className="p-6 max-w-5xl">
      <div className="flex items-center justify-between mb-5">
        <div>
          <h1 className="font-display text-2xl tracking-widest text-ink">BUSINESSES</h1>
          <p className="text-[11px] text-ink-2 mt-0.5">Monthly work for {month}</p>
        </div>
        <button
          onClick={() => openForm()}
          className="px-4 py-1.5 rounded border border-cyan/30 text-cyan text-[11px] hover:bg-cyan/10 transition-colors"
        >+ Add business</button>
      </div>

      <div className="grid grid-cols-3 gap-3 mb-5">
        {[
          ["Businesses", String(businesses.length)],
          ["Monthly total", zar(total)],
          ["Tasks done", `${done}/${tasks.length}`],
        ].map(([label, value]) => (
          <div key={label} className="bg-bg-2 border border-border rounded-lg p-4">
            <div className="text-[10px] uppercase tracking-widest text-ink-2">{label}</div>
            <div className="font-display text-2xl tracking-wide text-cyan mt-1">{value}</div>
          </div>
        ))}
      </div>

      {error && <p className="text-red text-xs mb-3">{error}</p>}

      {showForm && (
        <form onSubmit={submit} className="bg-bg-2 border border-border rounded-lg p-4 mb-5 space-y-3">
          <h2 className="text-[10px] uppercase tracking-widest text-ink-2">
            {editId ? "Edit business" : "New business"}
          </h2>
          <input
            required maxLength={120} autoFocus placeholder="Business name" aria-label="Business name"
            value={form.name} onChange={e => setForm({ ...form, name: e.target.value })}
            className={INPUT}
          />
          <textarea
            rows={2} maxLength={2000} placeholder="What you're doing for them" aria-label="Details"
            value={form.details} onChange={e => setForm({ ...form, details: e.target.value })}
            className={`${INPUT} resize-y`}
          />
          <div className="grid grid-cols-2 gap-3">
            <input
              required type="number" min="0" max="999999999" step="0.01"
              placeholder="Monthly payment (R)" aria-label="Monthly payment in rand"
              value={form.amount} onChange={e => setForm({ ...form, amount: e.target.value })}
              className={INPUT}
            />
            <input
              maxLength={120} list="employees" placeholder="Assigned employee" aria-label="Assigned employee"
              value={form.employee} onChange={e => setForm({ ...form, employee: e.target.value })}
              className={INPUT}
            />
            <datalist id="employees">
              {employees.map(name => <option key={name} value={name} />)}
            </datalist>
          </div>
          <textarea
            rows={4} placeholder="What must be done monthly (one task per line)" aria-label="Monthly tasks"
            value={form.tasks} onChange={e => setForm({ ...form, tasks: e.target.value })}
            className={`${INPUT} resize-y`}
          />
          <div className="flex justify-end gap-2">
            <button type="button" onClick={() => setShowForm(false)}
              className="px-4 py-1.5 rounded border border-border text-ink-2 text-[11px] hover:text-ink transition-colors">
              Cancel
            </button>
            <button type="submit" disabled={saving || !form.name.trim()}
              className="px-4 py-1.5 rounded border border-cyan/30 text-cyan text-[11px] hover:bg-cyan/10 transition-colors disabled:opacity-40">
              {saving ? "Saving..." : "Save"}
            </button>
          </div>
        </form>
      )}

      {loading ? (
        <div className="h-32 bg-bg-2 border border-border rounded-lg animate-pulse" />
      ) : businesses.length === 0 ? (
        !error && <p className="text-ink-2 text-sm text-center py-12">No businesses yet. Add your first one.</p>
      ) : (
        <div className="grid gap-3 lg:grid-cols-2 items-start">
          {businesses.map(b => (
            <div key={b.id} className="bg-bg-2 border border-border rounded-lg p-4">
              <div className="flex items-start justify-between gap-3">
                <div className="min-w-0">
                  <h2 className="text-sm text-ink font-semibold break-words">{b.name}</h2>
                  <p className="text-[11px] text-ink-2 mt-0.5">{b.employee || "Unassigned"}</p>
                </div>
                <div className="text-cyan text-sm whitespace-nowrap">{zar(b.monthly_amount)}/mo</div>
              </div>

              {b.details && (
                <p className="text-xs text-ink-2 mt-3 whitespace-pre-wrap break-words">{b.details}</p>
              )}

              {b.tasks.length > 0 && (
                <div className="mt-3 space-y-1.5">
                  {b.tasks.map(t => (
                    <label key={t.id} className="flex items-start gap-2.5 bg-bg-3 rounded px-3 py-2 cursor-pointer">
                      <input type="checkbox" checked={t.done}
                        onChange={e => toggle(b.id, t.id, e.target.checked)}
                        className="mt-0.5 accent-cyan" />
                      <span className={`text-xs break-words min-w-0 ${t.done ? "text-muted line-through" : "text-ink"}`}>
                        {t.title}
                      </span>
                    </label>
                  ))}
                </div>
              )}

              <div className="flex justify-end gap-1.5 mt-3">
                <button onClick={() => openForm(b)}
                  className="text-[10px] px-2 py-1 rounded border border-border text-ink-2 hover:text-cyan hover:border-cyan/30 transition-colors">
                  Edit
                </button>
                <button onClick={() => remove(b)}
                  className="text-[10px] px-2 py-1 rounded border border-red/30 text-red hover:bg-red-muted transition-colors">
                  Delete
                </button>
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
