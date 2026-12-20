import { ShieldAlert, Check, X } from 'lucide-react'
import type { ConfirmRequest } from '../types'

interface ConfirmCardProps {
  request: ConfirmRequest
  onReply: (confirmId: string, approved: boolean) => void
}

export function ConfirmCard({ request, onReply }: ConfirmCardProps) {
  return (
    <div className="mx-3 mb-2 rounded-xl border border-amber-500/40 bg-amber-950/50 p-3 shadow-lg">
      <div className="flex items-start gap-2.5">
        <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0 text-amber-400" />
        <div className="min-w-0 flex-1">
          <div className="flex items-center justify-between gap-2">
            <span className="text-xs font-semibold tracking-wide text-amber-200 uppercase">
              Permission Required
            </span>
            <span className="truncate rounded bg-amber-500/20 px-1.5 py-0.5 text-[10px] font-medium text-amber-200">
              {request.target_app}
            </span>
          </div>
          <p className="mt-1 text-xs leading-relaxed text-zinc-100">{request.reason}</p>
          <div className="mt-2.5 flex items-center gap-2">
            <button
              type="button"
              onClick={() => onReply(request.confirm_id, true)}
              className="inline-flex items-center gap-1 rounded-lg bg-emerald-500 px-3 py-1 text-xs font-semibold text-zinc-950 transition hover:bg-emerald-400"
            >
              <Check className="h-3.5 w-3.5" />
              Approve
            </button>
            <button
              type="button"
              onClick={() => onReply(request.confirm_id, false)}
              className="inline-flex items-center gap-1 rounded-lg border border-white/15 bg-white/5 px-3 py-1 text-xs font-medium text-zinc-200 transition hover:bg-white/10"
            >
              <X className="h-3.5 w-3.5" />
              Deny
            </button>
          </div>
        </div>
      </div>
    </div>
  )
}
