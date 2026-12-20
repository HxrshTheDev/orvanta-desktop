import { useEffect, useState } from 'react'
import { CheckCircle2, Cpu, Download, KeyRound, Loader2, Shield, Stethoscope, Trash2, XCircle } from 'lucide-react'
import type {
  AgentProfileMeta,
  DoctorReport,
  ExecutionMode,
  OpenJarvisStatus,
  OpenJarvisTraceSummary,
  PolicyExecutionMode,
  ProviderMeta,
  ProviderTestResult,
  SettingsState,
  VoiceModelsStatus,
} from '../types'

interface SettingsPanelProps {
  settings: SettingsState
  catalog: ProviderMeta[]
  keyStatus: Record<string, boolean>
  doctor: DoctorReport | null
  onSaveSettings: (patch: Partial<SettingsState>) => Promise<void>
  onSaveKey: (vendor: string, secret: string) => Promise<void>
  onDeleteKey: (vendor: string) => Promise<void>
  onTestProvider: (provider: string) => Promise<ProviderTestResult>
  onRunDoctor: () => Promise<void>
  onGetVoiceModels: () => Promise<VoiceModelsStatus | null>
  onInstallVoiceModel: (model: string) => Promise<{ ok: boolean; error?: string }>
  agents: AgentProfileMeta[]
  onGetOpenJarvisStatus: () => Promise<OpenJarvisStatus | null>
  onGetOpenJarvisTraces: (limit?: number) => Promise<OpenJarvisTraceSummary[]>
  onIngestOpenJarvisNote: (text: string) => Promise<{ ok: boolean; count?: number; error?: string }>
  onClearOpenJarvisMemory: () => Promise<{ ok: boolean; count?: number }>
}

const BASE_URL_FIELD: Record<string, keyof Pick<SettingsState, 'nvidia_url' | 'openai_compatible_url' | 'ollama_url' | 'lmstudio_url'>> = {
  nvidia: 'nvidia_url',
  'openai-compatible': 'openai_compatible_url',
  ollama: 'ollama_url',
  lmstudio: 'lmstudio_url',
}

export function SettingsPanel({
  settings,
  catalog,
  keyStatus,
  doctor,
  onSaveSettings,
  onSaveKey,
  onDeleteKey,
  onTestProvider,
  onRunDoctor,
  onGetVoiceModels,
  onInstallVoiceModel,
  agents,
  onGetOpenJarvisStatus,
  onGetOpenJarvisTraces,
  onIngestOpenJarvisNote,
  onClearOpenJarvisMemory,
}: SettingsPanelProps) {
  const currentVendor = settings.provider.split(':', 1)[0] || 'fake'
  const vendorMeta = catalog.find((p) => p.vendor === currentVendor) || catalog[0]
  const baseUrlField = BASE_URL_FIELD[currentVendor]
  const persistedBaseUrl = baseUrlField ? settings[baseUrlField] || vendorMeta?.base_url || '' : ''

  const [apiKeyDraft, setApiKeyDraft] = useState('')
  const [baseUrlDraft, setBaseUrlDraft] = useState(persistedBaseUrl)
  const [savingKey, setSavingKey] = useState(false)
  const [testing, setTesting] = useState(false)
  const [testResult, setTestResult] = useState<ProviderTestResult | null>(null)
  const [excludedDraft, setExcludedDraft] = useState(settings.excluded_apps.join(', '))
  const [shortcutDraft, setShortcutDraft] = useState(settings.shortcut)
  const [statusMsg, setStatusMsg] = useState<string | null>(null)
  const [voiceModels, setVoiceModels] = useState<VoiceModelsStatus | null>(null)
  const [installingVoice, setInstallingVoice] = useState(false)
  const [ojStatus, setOjStatus] = useState<OpenJarvisStatus | null>(null)
  const [ojTraces, setOjTraces] = useState<OpenJarvisTraceSummary[]>([])
  const [ojNoteDraft, setOjNoteDraft] = useState('')
  const [ojShowTraces, setOjShowTraces] = useState(false)

  useEffect(() => {
    setBaseUrlDraft(persistedBaseUrl)
  }, [persistedBaseUrl])

  useEffect(() => {
    onGetVoiceModels().then((vm) => {
      if (vm) setVoiceModels(vm)
    })
  }, [onGetVoiceModels])

  useEffect(() => {
    onGetOpenJarvisStatus().then((st) => {
      if (st) setOjStatus(st)
    })
  }, [onGetOpenJarvisStatus, settings.openjarvis_enabled, settings.agent_profile, settings.openjarvis_memory_enabled])

  const localModelInfo = voiceModels?.models?.[settings.stt]

  const handleInstallVoiceModel = async () => {
    setInstallingVoice(true)
    setStatusMsg(null)
    try {
      const res = await onInstallVoiceModel(settings.stt)
      if (res.ok) {
        setStatusMsg(`Downloaded local speech model ${settings.stt}.`)
        const vm = await onGetVoiceModels()
        if (vm) setVoiceModels(vm)
        await onRunDoctor()
      } else {
        setStatusMsg(res.error || 'Voice model download failed')
      }
    } catch (e) {
      setStatusMsg(String(e))
    } finally {
      setInstallingVoice(false)
    }
  }

  const handleVendorChange = async (vendor: string) => {
    const meta = catalog.find((p) => p.vendor === vendor)
    if (!meta) return
    setTestResult(null)
    await onSaveSettings({ provider: meta.default_model })
  }

  const handleKeySave = async () => {
    if (!apiKeyDraft.trim()) return
    setSavingKey(true)
    setStatusMsg(null)
    try {
      await onSaveKey(currentVendor, apiKeyDraft.trim())
      setApiKeyDraft('')
      setStatusMsg(`Saved ${currentVendor} key in Windows Credential Manager.`)
    } catch (e) {
      setStatusMsg(String(e))
    } finally {
      setSavingKey(false)
    }
  }

  const handleBaseUrlSave = async () => {
    if (!baseUrlField) return
    const nextUrl = baseUrlDraft.trim() || vendorMeta?.base_url || ''
    if (!nextUrl || nextUrl === persistedBaseUrl) return
    setBaseUrlDraft(nextUrl)
    await onSaveSettings({ [baseUrlField]: nextUrl })
  }

  const handleTest = async () => {
    setTesting(true)
    setTestResult(null)
    try {
      await handleBaseUrlSave()
      const res = await onTestProvider(settings.provider)
      setTestResult(res)
    } finally {
      setTesting(false)
    }
  }

  const stripVendorPrefix = (vendor: string, raw: string) => {
    let model = raw.trim()
    const prefix = `${vendor}:`
    while (model.toLowerCase().startsWith(prefix)) {
      model = model.slice(prefix.length).trim()
    }
    return model
  }

  const displayedModelValue =
    currentVendor === 'nvidia' ? stripVendorPrefix('nvidia', settings.provider) : settings.provider

  const handleModelInputChange = (raw: string) => {
    if (currentVendor === 'nvidia') {
      const cleanModel = stripVendorPrefix('nvidia', raw)
      void onSaveSettings({ provider: `nvidia:${cleanModel}` })
    } else {
      void onSaveSettings({ provider: raw })
    }
  }

  return (
    <div className="flex h-full flex-col gap-3 overflow-y-auto p-3 text-xs">
      {/* AI Provider & Model */}
      <section className="rounded-xl border border-white/10 bg-white/[0.03] p-3">
        <div className="mb-2 flex items-center justify-between">
          <span className="font-semibold text-zinc-100">AI Model Provider</span>
          {currentVendor === 'fake' ? (
            <span className="rounded bg-sky-500/20 px-1.5 py-0.5 text-[10px] font-medium text-sky-300">
              DEMO MODE
            </span>
          ) : (
            <span className="rounded bg-emerald-500/20 px-1.5 py-0.5 text-[10px] font-medium text-emerald-300">
              LIVE AI
            </span>
          )}
        </div>

        <div className="grid grid-cols-2 gap-2">
          <div>
            <label className="mb-1 block text-[11px] text-zinc-400">Provider</label>
            <select
              value={currentVendor}
              onChange={(e) => handleVendorChange(e.target.value)}
              className="w-full rounded-lg border border-white/10 bg-zinc-900 px-2 py-1.5 text-xs text-zinc-100"
            >
              {catalog.map((p) => (
                <option key={p.vendor} value={p.vendor}>
                  {p.label}
                </option>
              ))}
            </select>
          </div>
          <div>
            <label className="mb-1 block text-[11px] text-zinc-400">Model</label>
            <input
              value={displayedModelValue}
              onChange={(e) => handleModelInputChange(e.target.value)}
              list="model-suggestions"
              className="w-full rounded-lg border border-white/10 bg-zinc-900 px-2 py-1.5 font-mono text-[11px] text-zinc-100"
            />
            <datalist id="model-suggestions">
              {(vendorMeta?.models || []).map((m) => {
                const optionVal = currentVendor === 'nvidia' ? stripVendorPrefix('nvidia', m) : m
                return <option key={m} value={optionVal} />
              })}
            </datalist>
          </div>
        </div>

        {baseUrlField && (
          <div className="mt-2.5">
            <label className="mb-1 block text-[11px] text-zinc-400">Base URL</label>
            <div className="flex gap-1.5">
              <input
                type="url"
                value={baseUrlDraft}
                onChange={(e) => setBaseUrlDraft(e.target.value)}
                onBlur={() => void handleBaseUrlSave()}
                placeholder={vendorMeta?.base_url || 'https://integrate.api.nvidia.com/v1'}
                className="flex-1 rounded-lg border border-white/10 bg-zinc-900 px-2.5 py-1.5 font-mono text-[11px] text-zinc-100 placeholder:text-zinc-500"
              />
              <button
                type="button"
                onClick={() => void handleBaseUrlSave()}
                disabled={!baseUrlDraft.trim() || baseUrlDraft.trim() === persistedBaseUrl}
                className="rounded-lg bg-white/10 px-2.5 text-[11px] text-zinc-200 hover:bg-white/20 disabled:opacity-50"
              >
                Apply
              </button>
            </div>
          </div>
        )}

        {vendorMeta?.requires_key && (
          <div className="mt-2.5">
            <div className="mb-1 flex items-center justify-between text-[11px]">
              <span className="inline-flex items-center gap-1 text-zinc-400">
                <KeyRound className="h-3 w-3" />
                API Key ({vendorMeta.env_var})
              </span>
              {keyStatus[currentVendor] ? (
                <span className="inline-flex items-center gap-1 text-emerald-400">
                  <CheckCircle2 className="h-3 w-3" />
                  Stored in Windows Credential Manager
                </span>
              ) : (
                <span className="text-amber-400">Not configured</span>
              )}
            </div>
            <div className="flex gap-1.5">
              <input
                type="password"
                value={apiKeyDraft}
                onChange={(e) => setApiKeyDraft(e.target.value)}
                placeholder={keyStatus[currentVendor] ? '•••••••••••••••• (enter new key to replace)' : 'Paste API key...'}
                className="flex-1 rounded-lg border border-white/10 bg-zinc-900 px-2.5 py-1.5 text-xs text-zinc-100 placeholder:text-zinc-500"
              />
              <button
                type="button"
                onClick={handleKeySave}
                disabled={savingKey || !apiKeyDraft.trim()}
                className="rounded-lg bg-sky-500 px-3 py-1.5 text-xs font-semibold text-zinc-950 hover:bg-sky-400 disabled:opacity-50"
              >
                Save
              </button>
              {keyStatus[currentVendor] && (
                <button
                  type="button"
                  onClick={() => onDeleteKey(currentVendor)}
                  title="Remove stored key"
                  className="rounded-lg border border-red-500/30 bg-red-500/10 px-2 text-red-300 hover:bg-red-500/20"
                >
                  <Trash2 className="h-3.5 w-3.5" />
                </button>
              )}
            </div>
          </div>
        )}

        <div className="mt-2.5 flex items-center justify-between gap-2">
          <div className="flex-1">
            <label className="mb-1 block text-[11px] text-zinc-400">Fast Decision Engine</label>
            <select
              value={settings.decider}
              onChange={(e) => onSaveSettings({ decider: e.target.value })}
              className="w-full rounded-lg border border-white/10 bg-zinc-900 px-2 py-1 text-xs text-zinc-100"
            >
              <option value="local">Local Heuristic (Zero Latency)</option>
              <option value="same">Same as Main Provider</option>
              <option value="gemini:gemini-2.5-flash">Gemini 2.5 Flash</option>
              <option value="openai:gpt-4.1-mini">OpenAI GPT-4.1 Mini</option>
              <option value="ollama:qwen2.5:7b">Ollama Local (qwen2.5:7b)</option>
            </select>
          </div>
          <button
            type="button"
            onClick={handleTest}
            disabled={testing}
            className="mt-4 inline-flex items-center gap-1.5 rounded-lg border border-white/15 bg-white/5 px-3 py-1.5 text-xs font-medium text-zinc-100 hover:bg-white/10 disabled:opacity-50"
          >
            {testing && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
            Test Connection
          </button>
        </div>

        {testResult && (
          <div
            className={`mt-2 flex items-start gap-2 rounded-lg border px-2.5 py-2 text-[11px] ${
              testResult.ok
                ? 'border-emerald-500/30 bg-emerald-950/40 text-emerald-200'
                : 'border-red-500/30 bg-red-950/40 text-red-200'
            }`}
          >
            {testResult.ok ? (
              <CheckCircle2 className="mt-0.5 h-3.5 w-3.5 shrink-0 text-emerald-400" />
            ) : (
              <XCircle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-red-400" />
            )}
            <div className="min-w-0">
              {testResult.ok ? (
                <div>
                  Connected to <span className="font-mono">{testResult.provider}</span> ({testResult.latency_ms} ms,
                  vision: {testResult.supports_vision ? 'Yes' : 'No'})
                </div>
              ) : (
                <div className="break-words">{testResult.error}</div>
              )}
            </div>
          </div>
        )}
        {statusMsg && <div className="mt-2 text-[11px] text-sky-300">{statusMsg}</div>}
      </section>

      {/* Voice & Shortcut */}
      <section className="rounded-xl border border-white/10 bg-white/[0.03] p-3">
        <div className="mb-2 font-semibold text-zinc-100">Voice & Global Shortcut</div>
        <div className="grid grid-cols-2 gap-2">
          <div>
            <label className="mb-1 block text-[11px] text-zinc-400">Speech-to-Text</label>
            <select
              value={settings.stt}
              onChange={(e) => onSaveSettings({ stt: e.target.value })}
              className="w-full rounded-lg border border-white/10 bg-zinc-900 px-2 py-1.5 text-xs text-zinc-100"
            >
              <option value="parakeet:v3">Parakeet v3 (Offline Local)</option>
              <option value="whisper:small">Whisper Small (Offline Local)</option>
              <option value="openai:gpt-4o-mini-transcribe">OpenAI Transcribe</option>
              <option value="gemini:gemini-2.5-flash">Gemini Audio</option>
              <option value="whisper-local">Local Whisper Server (127.0.0.1)</option>
            </select>
            {localModelInfo && (
              <div className="mt-1.5 flex items-center justify-between gap-2 text-[11px]">
                {localModelInfo.ready ? (
                  <span className="inline-flex items-center gap-1 text-emerald-400">
                    <CheckCircle2 className="h-3 w-3" />
                    Model ready ({localModelInfo.size_mb} MB)
                  </span>
                ) : (
                  <>
                    <span className="text-amber-300">Not downloaded ({localModelInfo.size_mb} MB)</span>
                    <button
                      type="button"
                      onClick={handleInstallVoiceModel}
                      disabled={installingVoice}
                      className="inline-flex items-center gap-1 rounded bg-sky-500/20 px-2 py-0.5 text-[10px] font-medium text-sky-300 hover:bg-sky-500/30 disabled:opacity-50"
                    >
                      {installingVoice ? <Loader2 className="h-3 w-3 animate-spin" /> : <Download className="h-3 w-3" />}
                      {installingVoice ? 'Downloading...' : 'Download'}
                    </button>
                  </>
                )}
              </div>
            )}
          </div>
          <div>
            <label className="mb-1 block text-[11px] text-zinc-400">Activation Shortcut</label>
            <div className="flex gap-1">
              <input
                value={shortcutDraft}
                onChange={(e) => setShortcutDraft(e.target.value)}
                className="w-full rounded-lg border border-white/10 bg-zinc-900 px-2 py-1.5 font-mono text-[11px] text-zinc-100"
              />
              <button
                type="button"
                onClick={() => onSaveSettings({ shortcut: shortcutDraft })}
                className="rounded-lg bg-white/10 px-2 text-[11px] text-zinc-200 hover:bg-white/20"
              >
                Set
              </button>
            </div>
          </div>
        </div>
        <label className="mt-2.5 flex cursor-pointer items-center justify-between text-xs text-zinc-300">
          <span>Spoken assistant responses (Windows SAPI TTS)</span>
          <input
            type="checkbox"
            checked={settings.tts_enabled}
            onChange={(e) => onSaveSettings({ tts_enabled: e.target.checked })}
            className="h-4 w-4 accent-sky-500"
          />
        </label>
      </section>

      {/* Execution Mode & Privacy */}
      <section className="rounded-xl border border-white/10 bg-white/[0.03] p-3">
        <div className="mb-2 flex items-center gap-1.5 font-semibold text-zinc-100">
          <Shield className="h-3.5 w-3.5 text-sky-400" />
          Safety & Privacy
        </div>
        <div className="mb-2 grid grid-cols-4 gap-1">
          {(['dry-run', 'drive', 'background', 'guide'] as ExecutionMode[]).map((m) => (
            <button
              key={m}
              type="button"
              onClick={() => onSaveSettings({ mode: m })}
              className={`rounded-lg border px-2 py-1 text-[11px] font-medium capitalize transition ${
                settings.mode === m
                  ? 'border-sky-400 bg-sky-500/20 text-sky-200'
                  : 'border-white/10 bg-white/5 text-zinc-400 hover:text-zinc-200'
              }`}
            >
              {m}
            </button>
          ))}
        </div>
        <label className="mb-2 flex cursor-pointer items-center justify-between text-xs text-zinc-300">
          <span>Require confirmation for send, delete, payment & passwords</span>
          <input
            type="checkbox"
            checked={settings.confirmations}
            onChange={(e) => onSaveSettings({ confirmations: e.target.checked })}
            className="h-4 w-4 accent-sky-500"
          />
        </label>
        <div>
          <label className="mb-1 block text-[11px] text-zinc-400">
            Privacy-excluded apps (masked black in screenshots)
          </label>
          <div className="flex gap-1.5">
            <input
              value={excludedDraft}
              onChange={(e) => setExcludedDraft(e.target.value)}
              className="flex-1 rounded-lg border border-white/10 bg-zinc-900 px-2.5 py-1 text-[11px] text-zinc-100"
            />
            <button
              type="button"
              onClick={() =>
                onSaveSettings({
                  excluded_apps: excludedDraft
                    .split(',')
                    .map((s) => s.trim())
                    .filter(Boolean),
                })
              }
              className="rounded-lg bg-white/10 px-2.5 text-[11px] text-zinc-200 hover:bg-white/20"
            >
              Apply
            </button>
          </div>
        </div>
      </section>

      {/* Execution Policy & OpenJarvis Engine */}
      <section className="rounded-xl border border-white/10 bg-white/[0.03] p-3">
        <div className="mb-2 flex items-center justify-between">
          <span className="inline-flex items-center gap-1.5 font-semibold text-zinc-100">
            <Cpu className="h-3.5 w-3.5 text-violet-400" />
            Execution Policy & OpenJarvis
          </span>
          <span
            className={`rounded-md px-1.5 py-0.5 text-[10px] font-medium ${
              settings.execution_mode === 'local'
                ? 'bg-emerald-500/15 text-emerald-300'
                : ojStatus?.enabled
                  ? 'bg-emerald-500/15 text-emerald-300'
                  : 'bg-amber-500/15 text-amber-300'
            }`}
          >
            {settings.execution_mode === 'local'
              ? 'Local Only (No AI)'
              : ojStatus?.available
                ? ojStatus.enabled
                  ? 'OpenJarvis Ready'
                  : 'AI Disabled'
                : 'OpenJarvis Unavailable'}
          </span>
        </div>

        <div className="mb-2">
          <label className="mb-1 block text-[11px] text-zinc-400">Global Inference & Execution Mode</label>
          <div className="grid grid-cols-3 gap-1">
            {(['local', 'hybrid', 'openjarvis'] as PolicyExecutionMode[]).map((em) => (
              <button
                key={em}
                type="button"
                onClick={() =>
                  onSaveSettings({
                    execution_mode: em,
                    agent_profile:
                      em === 'local'
                        ? 'local'
                        : em === 'hybrid'
                          ? 'hybrid'
                          : settings.openjarvis_agent || 'openjarvis:orchestrator',
                  })
                }
                className={`rounded-lg border px-2 py-1 text-[11px] font-medium uppercase transition ${
                  (settings.execution_mode || 'hybrid') === em
                    ? em === 'local'
                      ? 'border-emerald-400 bg-emerald-500/20 text-emerald-200'
                      : em === 'hybrid'
                        ? 'border-sky-400 bg-sky-500/20 text-sky-200'
                        : 'border-violet-400 bg-violet-500/20 text-violet-200'
                    : 'border-white/10 bg-white/5 text-zinc-400 hover:text-zinc-200'
                }`}
              >
                {em}
              </button>
            ))}
          </div>
          <div className="mt-1 text-[10px] text-zinc-400">
            {(settings.execution_mode || 'hybrid') === 'local'
              ? 'Blocks all cloud, local LLM, and vision inference. Runs deterministic local commands & workflows only.'
              : settings.openjarvis_enabled === false
                ? 'OpenJarvis disabled: only deterministic local commands run in HYBRID; no hidden AI fallback.'
                : (settings.execution_mode || 'hybrid') === 'hybrid'
                  ? 'Runs safe deterministic commands locally (0 AI calls); delegates reasoning to OpenJarvis.'
                  : 'Runs tasks through the selected OpenJarvis agent via Skydive SafetyGate.'}
          </div>
        </div>

        <label className="mb-2 flex cursor-pointer items-center justify-between text-xs text-zinc-300">
          <span>Enable OpenJarvis integration</span>
          <input
            type="checkbox"
            checked={settings.openjarvis_enabled !== false}
            onChange={(e) => onSaveSettings({ openjarvis_enabled: e.target.checked })}
            className="h-4 w-4 accent-violet-500"
          />
        </label>

        <div className="mb-2">
          <label className="mb-1 block text-[11px] text-zinc-400">OpenJarvis Agent (for Hybrid / OpenJarvis)</label>
          <select
            disabled={settings.openjarvis_enabled === false || (settings.execution_mode || 'hybrid') === 'local'}
            value={settings.openjarvis_agent || 'openjarvis:orchestrator'}
            onChange={(e) => onSaveSettings({ openjarvis_agent: e.target.value })}
            className="w-full rounded-lg border border-white/10 bg-zinc-900 px-2.5 py-1.5 text-xs text-zinc-100 disabled:opacity-50"
          >
            {(ojStatus?.agents?.length ? ojStatus.agents : agents).map((ag) => (
              <option key={ag.id} value={ag.id}>
                {ag.label}
              </option>
            ))}
          </select>
        </div>

        <label className="mb-1.5 flex cursor-pointer items-center justify-between text-xs text-zinc-300">
          <span>Isolated SQLite FTS5 memory ({ojStatus?.memory_entries ?? 0} notes)</span>
          <input
            type="checkbox"
            disabled={settings.openjarvis_enabled === false}
            checked={Boolean(settings.openjarvis_memory_enabled)}
            onChange={(e) => onSaveSettings({ openjarvis_memory_enabled: e.target.checked })}
            className="h-4 w-4 accent-violet-500"
          />
        </label>

        {settings.openjarvis_memory_enabled && settings.openjarvis_enabled !== false && (
          <div className="mb-2 flex gap-1.5">
            <input
              value={ojNoteDraft}
              onChange={(e) => setOjNoteDraft(e.target.value)}
              placeholder="Save explicit memory note..."
              className="flex-1 rounded-lg border border-white/10 bg-zinc-900 px-2 py-1 text-[11px] text-zinc-100"
            />
            <button
              type="button"
              onClick={async () => {
                const txt = ojNoteDraft.trim()
                if (!txt) return
                const res = await onIngestOpenJarvisNote(txt)
                if (res.ok) {
                  setOjNoteDraft('')
                  const st = await onGetOpenJarvisStatus()
                  if (st) setOjStatus(st)
                } else if (res.error) {
                  setStatusMsg(res.error)
                }
              }}
              className="rounded-lg bg-white/10 px-2 text-[11px] text-zinc-200 hover:bg-white/20"
            >
              Save
            </button>
            <button
              type="button"
              onClick={async () => {
                await onClearOpenJarvisMemory()
                const st = await onGetOpenJarvisStatus()
                if (st) setOjStatus(st)
              }}
              title="Clear isolated memory"
              className="rounded-lg bg-white/10 px-2 text-[11px] text-rose-300 hover:bg-rose-500/20"
            >
              Clear
            </button>
          </div>
        )}

        <div className="flex items-center justify-between text-xs text-zinc-300">
          <label className="flex cursor-pointer items-center gap-2">
            <input
              type="checkbox"
              disabled={settings.openjarvis_enabled === false}
              checked={settings.openjarvis_traces_enabled !== false}
              onChange={(e) => onSaveSettings({ openjarvis_traces_enabled: e.target.checked })}
              className="h-3.5 w-3.5 accent-violet-500"
            />
            <span>Local execution traces ({ojStatus?.trace_count ?? 0})</span>
          </label>
          <button
            type="button"
            disabled={!ojStatus?.available}
            onClick={async () => {
              const next = !ojShowTraces
              setOjShowTraces(next)
              if (next) setOjTraces(await onGetOpenJarvisTraces(8))
            }}
            className="text-[11px] text-violet-300 hover:underline disabled:opacity-40"
          >
            {ojShowTraces ? 'Hide Traces' : 'View Traces'}
          </button>
        </div>

        {ojShowTraces && (
          <div className="mt-2 max-h-32 space-y-1 overflow-y-auto rounded-lg border border-white/10 bg-zinc-900/70 p-2 text-[10px] text-zinc-300">
            {ojTraces.length === 0 ? (
              <div className="text-zinc-500">No OpenJarvis traces recorded yet.</div>
            ) : (
              ojTraces.map((tr) => (
                <div key={tr.trace_id} className="flex items-center justify-between gap-2 border-b border-white/5 pb-1 last:border-0">
                  <span className="truncate">{tr.agent}: {tr.query}</span>
                  <span className="shrink-0 text-zinc-400">
                    {tr.step_count} steps • {tr.total_latency_seconds}s
                  </span>
                </div>
              ))
            )}
          </div>
        )}
      </section>

      {/* System Doctor */}
      <section className="rounded-xl border border-white/10 bg-white/[0.03] p-3">
        <div className="mb-2 flex items-center justify-between">
          <span className="inline-flex items-center gap-1.5 font-semibold text-zinc-100">
            <Stethoscope className="h-3.5 w-3.5 text-emerald-400" />
            System Readiness
          </span>
          <button
            type="button"
            onClick={onRunDoctor}
            className="rounded-lg bg-white/10 px-2.5 py-1 text-[11px] text-zinc-200 hover:bg-white/20"
          >
            Run Doctor
          </button>
        </div>
        {doctor ? (
          <div className="space-y-1 text-[11px] text-zinc-300">
            <div>OS: {doctor.windows_version}</div>
            <div>
              Python {doctor.python_version} • Displays: {doctor.displays.length} • Mics:{' '}
              {doctor.microphones.length} • UIA: {doctor.uia_available ? 'Ready' : 'Unavailable'}
            </div>
            {doctor.local_stt_problem && (
              <div className="text-amber-300">Local STT note: {doctor.local_stt_problem}</div>
            )}
          </div>
        ) : (
          <div className="text-[11px] text-zinc-500">Click Run Doctor to check hardware and provider readiness.</div>
        )}
      </section>
    </div>
  )
}
