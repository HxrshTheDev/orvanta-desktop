import { useState } from 'react'
import { AlertTriangle, CheckCircle2, FolderPlus, Play, Shield, Trash2 } from 'lucide-react'
import type { SkillHistoryEntry, SkillInfo, UserWorkflowEntry } from '../types'

interface SkillsPanelProps {
  skills: SkillInfo[]
  history: SkillHistoryEntry[]
  workflows: UserWorkflowEntry[]
  onToggleSkill: (skillId: string, enabled: boolean) => Promise<void>
  onInstallSkill: (sourcePath: string, trustApproved: boolean) => Promise<{ ok: boolean; error?: string }>
  onRemoveSkill: (skillId: string) => Promise<void>
  onRunCommand: (command: string) => void
  onDeleteWorkflow: (workflowId: string) => Promise<void>
}

export function SkillsPanel({
  skills,
  history,
  workflows,
  onToggleSkill,
  onInstallSkill,
  onRemoveSkill,
  onRunCommand,
  onDeleteWorkflow,
}: SkillsPanelProps) {
  const [selectedId, setSelectedId] = useState<string>(skills[0]?.skill_id || 'windows')
  const [pkgPath, setPkgPath] = useState('')
  const [trustApproved, setTrustApproved] = useState(false)
  const [installMsg, setInstallMsg] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  const selected = skills.find((s) => s.skill_id === selectedId) || skills[0] || null

  const handleInstall = async () => {
    if (!pkgPath.trim()) return
    setBusy(true)
    setInstallMsg(null)
    try {
      const res = await onInstallSkill(pkgPath.trim(), trustApproved)
      if (res.ok) {
        setPkgPath('')
        setTrustApproved(false)
        setInstallMsg('Declarative skill installed cleanly.')
      } else {
        setInstallMsg(res.error || 'Installation rejected.')
      }
    } catch (err) {
      setInstallMsg(err instanceof Error ? err.message : String(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="flex h-full flex-col gap-3 overflow-y-auto p-3 text-xs">
      {/* Installed Skills List */}
      <div className="space-y-1.5">
        <div className="flex items-center justify-between text-[11px] font-medium text-zinc-300">
          <span>Installed Skills ({skills.length})</span>
          <span className="text-[10px] text-zinc-500">Declarative • SafetyGate Enforced</span>
        </div>
        <div className="grid grid-cols-1 gap-1.5">
          {skills.map((sk) => (
            <div
              key={sk.skill_id}
              onClick={() => setSelectedId(sk.skill_id)}
              className={`cursor-pointer rounded-xl border p-2.5 transition ${
                selected?.skill_id === sk.skill_id
                  ? 'border-sky-500/40 bg-sky-950/20'
                  : 'border-white/10 bg-white/[0.03] hover:bg-white/[0.05]'
              }`}
            >
              <div className="flex items-center justify-between gap-2">
                <div className="min-w-0">
                  <div className="flex items-center gap-1.5 font-medium text-zinc-100">
                    <span className="truncate">{sk.name}</span>
                    <span className="rounded bg-white/10 px-1.5 py-0.5 text-[9px] text-zinc-300">
                      v{sk.version}
                    </span>
                    <span className="rounded bg-white/5 px-1.5 py-0.5 text-[9px] text-zinc-400">
                      {sk.builtin ? 'built-in' : 'custom'}
                    </span>
                    {sk.offline_available && (
                      <span className="rounded bg-emerald-500/15 px-1.5 py-0.5 text-[9px] text-emerald-300">
                        offline
                      </span>
                    )}
                  </div>
                  <p className="mt-0.5 line-clamp-2 text-[11px] text-zinc-400">{sk.description}</p>
                </div>

                <div className="flex shrink-0 items-center gap-1.5" onClick={(e) => e.stopPropagation()}>
                  <button
                    type="button"
                    onClick={() => onToggleSkill(sk.skill_id, !sk.enabled)}
                    className={`rounded-lg px-2 py-1 text-[10px] font-medium transition ${
                      sk.enabled
                        ? 'bg-emerald-500/20 text-emerald-200 hover:bg-emerald-500/30'
                        : 'bg-white/10 text-zinc-400 hover:bg-white/20'
                    }`}
                  >
                    {sk.enabled ? 'Enabled' : 'Disabled'}
                  </button>
                  {!sk.builtin && (
                    <button
                      type="button"
                      onClick={() => onRemoveSkill(sk.skill_id)}
                      title="Remove custom skill"
                      className="rounded-lg bg-rose-500/15 p-1 text-rose-300 hover:bg-rose-500/25"
                    >
                      <Trash2 className="h-3.5 w-3.5" />
                    </button>
                  )}
                </div>
              </div>
              {sk.missing_dependencies.length > 0 && (
                <div className="mt-1.5 flex items-center gap-1 text-[10px] text-amber-300">
                  <AlertTriangle className="h-3 w-3 shrink-0" />
                  Missing: {sk.missing_dependencies.join(', ')}
                </div>
              )}
            </div>
          ))}
        </div>
      </div>

      {/* Selected Skill Inspector */}
      {selected && (
        <div className="space-y-2 rounded-xl border border-white/10 bg-white/[0.02] p-2.5">
          <div className="flex items-center justify-between">
            <span className="font-medium text-zinc-100">{selected.name} Details</span>
            <span className="inline-flex items-center gap-1 text-[10px] text-zinc-400">
              <Shield className="h-3 w-3 text-sky-400" />
              {selected.permissions.join(', ')}
            </span>
          </div>
          {selected.commands.length > 0 && (
            <div className="space-y-1">
              <div className="text-[10px] font-medium uppercase tracking-wide text-zinc-500">
                Supported Commands (click to run)
              </div>
              <div className="flex flex-wrap gap-1">
                {selected.commands.map((cmd) => (
                  <button
                    key={cmd.phrase}
                    type="button"
                    onClick={() => onRunCommand(cmd.examples[0] || cmd.phrase)}
                    title={cmd.description}
                    className="inline-flex items-center gap-1 rounded-md border border-white/10 bg-white/5 px-2 py-0.5 text-[10px] text-zinc-200 hover:border-sky-500/40 hover:bg-sky-500/10"
                  >
                    <Play className="h-2.5 w-2.5 text-sky-400" />
                    {cmd.examples[0] || cmd.phrase}
                  </button>
                ))}
              </div>
            </div>
          )}
          {selected.workflows.length > 0 && (
            <div className="space-y-1">
              <div className="text-[10px] font-medium uppercase tracking-wide text-zinc-500">
                Skill Workflows
              </div>
              {selected.workflows.map((wf) => (
                <div
                  key={wf.workflow_id}
                  className="flex items-center justify-between rounded-lg bg-white/[0.03] px-2 py-1"
                >
                  <div className="min-w-0">
                    <div className="font-medium text-zinc-200">{wf.name}</div>
                    <div className="truncate text-[10px] text-zinc-400">{wf.description}</div>
                  </div>
                  {wf.activation_phrases[0] && (
                    <button
                      type="button"
                      onClick={() => onRunCommand(wf.activation_phrases[0])}
                      className="rounded bg-sky-500/20 px-2 py-0.5 text-[10px] text-sky-200 hover:bg-sky-500/30"
                    >
                      Run
                    </button>
                  )}
                </div>
              ))}
            </div>
          )}
        </div>
      )}

      {/* Install Custom Declarative Skill */}
      <div className="space-y-2 rounded-xl border border-white/10 bg-white/[0.02] p-2.5">
        <div className="flex items-center gap-1.5 font-medium text-zinc-200">
          <FolderPlus className="h-3.5 w-3.5 text-sky-400" />
          Install Local Declarative Skill Package (.zip or folder)
        </div>
        <div className="flex gap-1.5">
          <input
            value={pkgPath}
            onChange={(e) => setPkgPath(e.target.value)}
            placeholder="C:\path\to\skill_folder_or_zip"
            className="h-8 min-w-0 flex-1 rounded-lg border border-white/10 bg-white/5 px-2.5 text-[11px] text-zinc-100 placeholder:text-zinc-500 focus:border-sky-500/50 focus:outline-none"
          />
          <button
            type="button"
            disabled={busy || !pkgPath.trim() || !trustApproved}
            onClick={handleInstall}
            className="rounded-lg bg-sky-500/80 px-3 text-[11px] font-medium text-white disabled:opacity-40"
          >
            {busy ? 'Installing...' : 'Install'}
          </button>
        </div>
        <label className="flex cursor-pointer items-center gap-1.5 text-[10px] text-zinc-400">
          <input
            type="checkbox"
            checked={trustApproved}
            onChange={(e) => setTrustApproved(e.target.checked)}
            className="rounded border-white/20 bg-white/5"
          />
          I approve declared permissions for this declarative JSON skill (no arbitrary executable scripts allowed).
        </label>
        {installMsg && (
          <div className="flex items-center gap-1 text-[10px] text-zinc-300">
            <CheckCircle2 className="h-3 w-3 shrink-0 text-sky-400" />
            {installMsg}
          </div>
        )}
      </div>

      {/* Saved User Routines */}
      {workflows.length > 0 && (
        <div className="space-y-1.5 rounded-xl border border-white/10 bg-white/[0.02] p-2.5">
          <div className="font-medium text-zinc-200">Saved User Routines</div>
          {workflows.map((wf) => (
            <div key={wf.workflow_id} className="flex items-center justify-between gap-2 rounded-lg bg-white/[0.03] px-2 py-1.5">
              <div className="min-w-0">
                <div className="truncate font-medium text-zinc-100">{wf.name}</div>
                <div className="truncate text-[10px] text-zinc-400">{wf.description}</div>
              </div>
              <div className="flex items-center gap-1">
                <button
                  type="button"
                  onClick={() => onRunCommand(`run routine ${wf.name}`)}
                  className="rounded bg-sky-500/20 px-2 py-0.5 text-[10px] text-sky-200 hover:bg-sky-500/30"
                >
                  Run
                </button>
                <button
                  type="button"
                  onClick={() => onDeleteWorkflow(wf.workflow_id)}
                  className="rounded bg-white/10 p-1 text-zinc-400 hover:text-rose-300"
                >
                  <Trash2 className="h-3 w-3" />
                </button>
              </div>
            </div>
          ))}
        </div>
      )}

      {/* Recent Skill Execution History */}
      {history.length > 0 && (
        <div className="space-y-1 rounded-xl border border-white/10 bg-white/[0.02] p-2.5">
          <div className="font-medium text-zinc-300">Recent Skill Executions</div>
          {history.slice(0, 6).map((h, i) => (
            <div key={`${h.timestamp}-${i}`} className="flex items-center justify-between text-[10px] text-zinc-400">
              <span className="truncate font-mono">
                [{h.skill_id}] {h.command}
              </span>
              <span className={h.ok ? 'text-emerald-300' : 'text-rose-300'}>{h.status}</span>
            </div>
          ))}
        </div>
      )}
    </div>
  )
}
