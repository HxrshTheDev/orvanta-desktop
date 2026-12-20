import { useState } from 'react'
import { Eye, Lock, RefreshCw, Search } from 'lucide-react'
import type { ScreenObservation } from '../types'

interface ObservationPanelProps {
  observation: ScreenObservation | null
  loading: boolean
  onRefresh: () => void
}

export function ObservationPanel({ observation, loading, onRefresh }: ObservationPanelProps) {
  const [filter, setFilter] = useState('')
  const [showImage, setShowImage] = useState(true)

  const elements = (observation?.elements || []).filter((el) => {
    const q = filter.trim().toLowerCase()
    if (!q) return true
    return (
      el.name.toLowerCase().includes(q) ||
      el.control_type.toLowerCase().includes(q) ||
      el.automation_id.toLowerCase().includes(q)
    )
  })

  return (
    <div className="flex h-full flex-col gap-2.5 overflow-hidden p-3">
      <div className="flex items-center justify-between gap-2">
        <div className="min-w-0">
          <div className="truncate text-xs font-semibold text-zinc-100">
            {observation?.active_window?.title || observation?.active_window?.process_name || 'Active Window'}
          </div>
          <div className="flex items-center gap-2 text-[11px] text-zinc-400">
            <span>
              {observation ? `${observation.width}×${observation.height}` : 'Not captured yet'}
            </span>
            <span>•</span>
            <span>{observation?.elements.length ?? 0} UI elements</span>
            {observation && observation.redacted_password_count > 0 && (
              <>
                <span>•</span>
                <span className="inline-flex items-center gap-1 text-emerald-400">
                  <Lock className="h-3 w-3" />
                  {observation.redacted_password_count} password redacted
                </span>
              </>
            )}
          </div>
        </div>
        <div className="flex items-center gap-1.5">
          <button
            type="button"
            onClick={() => setShowImage((v) => !v)}
            className="inline-flex items-center gap-1 rounded-lg border border-white/10 bg-white/5 px-2 py-1 text-[11px] text-zinc-300 hover:bg-white/10"
          >
            <Eye className="h-3 w-3" />
            {showImage ? 'Hide Preview' : 'Show Preview'}
          </button>
          <button
            type="button"
            onClick={onRefresh}
            disabled={loading}
            className="inline-flex items-center gap-1 rounded-lg bg-sky-500/20 px-2.5 py-1 text-[11px] font-medium text-sky-300 hover:bg-sky-500/30 disabled:opacity-50"
          >
            <RefreshCw className={`h-3 w-3 ${loading ? 'animate-spin' : ''}`} />
            Capture
          </button>
        </div>
      </div>

      {observation?.excluded && (
        <div className="rounded-lg border border-emerald-500/30 bg-emerald-950/40 px-2.5 py-1.5 text-[11px] text-emerald-300">
          Privacy exclusion active for this application — UI elements and window pixels are redacted.
        </div>
      )}

      {showImage && observation?.frame_b64 && (
        <div className="overflow-hidden rounded-lg border border-white/10 bg-black/50">
          <img
            src={`data:image/jpeg;base64,${observation.frame_b64}`}
            alt="Current screen observation"
            className="max-h-36 w-full object-contain"
          />
        </div>
      )}

      <div className="relative">
        <Search className="pointer-events-none absolute top-2 left-2.5 h-3.5 w-3.5 text-zinc-500" />
        <input
          value={filter}
          onChange={(e) => setFilter(e.target.value)}
          placeholder="Filter UI Automation elements..."
          className="w-full rounded-lg border border-white/10 bg-white/5 py-1.5 pr-3 pl-8 text-xs text-zinc-100 placeholder:text-zinc-500 focus:border-sky-500/50 focus:outline-none"
        />
      </div>

      <div className="flex-1 overflow-y-auto rounded-lg border border-white/10 bg-black/30">
        {elements.length === 0 ? (
          <div className="p-4 text-center text-xs text-zinc-500">
            Click Capture to inspect the foreground Windows UI Automation tree.
          </div>
        ) : (
          <div className="divide-y divide-white/5">
            {elements.map((el) => (
              <div key={el.id} className="flex items-center justify-between gap-2 px-2.5 py-1.5 text-[11px]">
                <div className="min-w-0 flex-1">
                  <span className="mr-1.5 rounded bg-white/10 px-1 py-0.5 font-mono text-[10px] text-sky-300">
                    #{el.id}
                  </span>
                  <span className="mr-1.5 font-medium text-zinc-300">{el.control_type}</span>
                  <span className="truncate text-zinc-100">
                    {el.name || el.automation_id || '(unnamed)'}
                  </span>
                </div>
                <span className="shrink-0 font-mono text-[10px] text-zinc-500">
                  {el.is_password ? '[REDACTED]' : `${el.center[0]},${el.center[1]}`}
                </span>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  )
}
