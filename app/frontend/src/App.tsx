import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  Activity,
  ChevronDown,
  ChevronUp,
  Eye,
  History,
  Layers,
  Mic,
  MicOff,
  Play,
  RefreshCw,
  Send,
  Settings,
  Square,
  Terminal,
} from 'lucide-react'
import { ConfirmCard } from './components/ConfirmCard'
import { ObservationPanel } from './components/ObservationPanel'
import { SettingsPanel } from './components/SettingsPanel'
import { SkillsPanel } from './components/SkillsPanel'
import {
  BrainHttpClient,
  deleteApiKey,
  emergencyStop,
  getBridgeInfo,
  getKeyStatus,
  isTauri,
  listenTauriEvent,
  restartBrain,
  saveApiKey,
  setWindowSize,
  updateGlobalShortcut,
} from './lib/ipc'
import type {
  AgentProfileMeta,
  AgentState,
  BridgeInfo,
  CommandSuggestionItem,
  ConfirmRequest,
  DoctorReport,
  ExecutionMode,
  HistoryItem,
  OpenJarvisStatus,
  OpenJarvisTraceSummary,
  ProviderMeta,
  ScreenObservation,
  SettingsState,
  SkillHistoryEntry,
  SkillInfo,
  TimelineItem,
  UserWorkflowEntry,
} from './types'

type Tab = 'timeline' | 'observe' | 'skills' | 'history' | 'settings'

const MODE_BADGE: Record<ExecutionMode, string> = {
  'dry-run': 'bg-sky-500/15 text-sky-300 border-sky-400/30',
  drive: 'bg-emerald-500/15 text-emerald-300 border-emerald-400/30',
  background: 'bg-violet-500/15 text-violet-300 border-violet-400/30',
  guide: 'bg-amber-500/15 text-amber-300 border-amber-400/30',
}

const PROVIDER_OPTIONS: ProviderMeta[] = [
  {
    vendor: 'fake',
    label: 'Demo (Offline, No Key)',
    default_model: 'fake:demo',
    models: ['fake:demo'],
    requires_key: false,
    supports_vision: true,
    local: true,
  },
  {
    vendor: 'openai',
    label: 'OpenAI',
    default_model: 'openai:gpt-4.1',
    models: ['openai:gpt-4.1', 'openai:gpt-4o', 'openai:gpt-4.1-mini', 'openai:o4-mini'],
    requires_key: true,
    env_var: 'OPENAI_API_KEY',
    supports_vision: true,
    local: false,
  },
  {
    vendor: 'anthropic',
    label: 'Anthropic Claude',
    default_model: 'anthropic:claude-sonnet-4-5',
    models: ['anthropic:claude-sonnet-4-5', 'anthropic:claude-opus-4-5', 'anthropic:claude-haiku-4-5'],
    requires_key: true,
    env_var: 'ANTHROPIC_API_KEY',
    supports_vision: true,
    local: false,
  },
  {
    vendor: 'gemini',
    label: 'Google Gemini',
    default_model: 'gemini:gemini-2.5-flash',
    models: ['gemini:gemini-2.5-flash', 'gemini:gemini-2.5-pro', 'gemini:gemini-2.0-flash'],
    requires_key: true,
    env_var: 'GEMINI_API_KEY',
    supports_vision: true,
    local: false,
  },
  {
    vendor: 'openrouter',
    label: 'OpenRouter',
    default_model: 'openrouter:google/gemini-2.5-flash',
    models: [
      'openrouter:google/gemini-2.5-flash',
      'openrouter:anthropic/claude-sonnet-4.5',
      'openrouter:openai/gpt-4o',
    ],
    requires_key: true,
    env_var: 'OPENROUTER_API_KEY',
    supports_vision: true,
    local: false,
  },
  {
    vendor: 'nvidia',
    label: 'NVIDIA NIM',
    default_model: 'nvidia:nvidia/nemotron-3.5-super-vl-120b-a12b',
    models: [
      'nvidia:nvidia/nemotron-3.5-super-vl-120b-a12b',
      'nvidia:meta/llama-3.2-90b-vision-instruct',
      'nvidia:moonshotai/kimi-k2.6',
    ],
    requires_key: true,
    env_var: 'NVIDIA_API_KEY',
    base_url: 'https://integrate.api.nvidia.com/v1',
    supports_vision: true,
    local: false,
  },
  {
    vendor: 'deepseek',
    label: 'DeepSeek',
    default_model: 'deepseek:deepseek-chat',
    models: ['deepseek:deepseek-chat', 'deepseek:deepseek-reasoner'],
    requires_key: true,
    env_var: 'DEEPSEEK_API_KEY',
    supports_vision: false,
    local: false,
  },
  {
    vendor: 'ollama',
    label: 'Ollama (Local)',
    default_model: 'ollama:qwen2.5vl:7b',
    models: ['ollama:qwen2.5vl:7b', 'ollama:llama3.2-vision', 'ollama:qwen2.5:7b'],
    requires_key: false,
    base_url: 'http://localhost:11434/v1',
    supports_vision: true,
    local: true,
  },
  {
    vendor: 'lmstudio',
    label: 'LM Studio (Local)',
    default_model: 'lmstudio:local-model',
    models: ['lmstudio:local-model'],
    requires_key: false,
    base_url: 'http://localhost:1234/v1',
    supports_vision: true,
    local: true,
  },
  {
    vendor: 'openai-compatible',
    label: 'Custom (OpenAI-Compatible)',
    default_model: 'openai-compatible:local-model',
    models: ['openai-compatible:local-model'],
    requires_key: true,
    env_var: 'OPENAI_COMPATIBLE_API_KEY',
    base_url: 'http://localhost:8000/v1',
    supports_vision: true,
    local: false,
  },
]

const DEFAULT_SETTINGS: SettingsState = {
  provider: 'fake:demo',
  decider: 'local',
  mode: 'dry-run',
  stt: 'parakeet:v3',
  stt_language: 'en',
  tts_enabled: false,
  shortcut: 'CommandOrControl+Space',
  excluded_apps: ['keepass.exe', '1password.exe', 'bitwarden.exe'],
  confirmations: true,
  max_turns: 15,
  fps: 2,
  max_edge: 1280,
  display: 0,
  nvidia_url: 'https://integrate.api.nvidia.com/v1',
  openai_compatible_url: 'http://localhost:8000/v1',
  ollama_url: 'http://localhost:11434/v1',
  lmstudio_url: 'http://localhost:1234/v1',
  openjarvis_enabled: true,
  execution_mode: 'hybrid',
  openjarvis_agent: 'openjarvis:orchestrator',
  agent_profile: 'hybrid',
  openjarvis_memory_enabled: false,
  openjarvis_traces_enabled: true,
}

const DEFAULT_AGENT_PROFILES: AgentProfileMeta[] = [
  {
    id: 'openjarvis:orchestrator',
    label: 'OpenJarvis Orchestrator',
    backend: 'openjarvis',
    description: 'Multi-turn reasoning & gated Skydive tools',
    supports_tools: true,
  },
]

export function App() {
  const [bridge, setBridge] = useState<BridgeInfo | null>(null)
  const [connected, setConnected] = useState(false)
  const [agentState, setAgentState] = useState<AgentState | null>(null)
  const [settings, setSettings] = useState<SettingsState>(DEFAULT_SETTINGS)
  const [catalog, setCatalog] = useState<ProviderMeta[]>(PROVIDER_OPTIONS)
  const [agents, setAgents] = useState<AgentProfileMeta[]>(DEFAULT_AGENT_PROFILES)
  const [keyStatus, setKeyStatus] = useState<Record<string, boolean>>({})
  const [doctor, setDoctor] = useState<DoctorReport | null>(null)
  const [observation, setObservation] = useState<ScreenObservation | null>(null)
  const [observing, setObserving] = useState(false)
  const [history, setHistory] = useState<HistoryItem[]>([])
  const [timeline, setTimeline] = useState<TimelineItem[]>([])
  const [confirmReq, setConfirmReq] = useState<ConfirmRequest | null>(null)
  const [inputText, setInputText] = useState('')
  const [expanded, setExpanded] = useState(false)
  const [tab, setTab] = useState<Tab>('timeline')
  const [errorBanner, setErrorBanner] = useState<string | null>(null)
  const [skills, setSkills] = useState<SkillInfo[]>([])
  const [skillHistory, setSkillHistory] = useState<SkillHistoryEntry[]>([])
  const [workflows, setWorkflows] = useState<UserWorkflowEntry[]>([])
  const [suggestions, setSuggestions] = useState<CommandSuggestionItem[]>([])
  const [inputFocused, setInputFocused] = useState(false)

  const wsRef = useRef<WebSocket | null>(null)
  const inputRef = useRef<HTMLInputElement | null>(null)
  const timelineEndRef = useRef<HTMLDivElement | null>(null)
  const isListeningRef = useRef(false)
  const sendWsRef = useRef<(type: string, data?: Record<string, unknown>) => boolean>(() => false)

  const http = useMemo(
    () => (bridge?.ready ? new BrainHttpClient(bridge.url, bridge.token) : null),
    [bridge],
  )

  const refreshSkills = useCallback(async () => {
    if (!http) return
    try {
      const [skRes, wfRes] = await Promise.all([http.getSkills(), http.getWorkflows()])
      setSkills(skRes.skills || [])
      setSkillHistory(skRes.history || [])
      setWorkflows(wfRes.workflows || [])
    } catch {
      // ignore transient errors
    }
  }, [http])

  useEffect(() => {
    if (!http || !inputFocused || !expanded) {
      setSuggestions([])
      return
    }
    const timer = window.setTimeout(() => {
      http
        .getSuggestions(inputText)
        .then((res) => setSuggestions(res.suggestions || []))
        .catch(() => setSuggestions([]))
    }, 120)
    return () => window.clearTimeout(timer)
  }, [http, inputText, inputFocused, expanded])

  const pushTimeline = useCallback((item: Omit<TimelineItem, 'id' | 'ts'>) => {
    setTimeline((prev) => [
      ...prev.slice(-120),
      { ...item, id: `${Date.now()}-${Math.random().toString(36).slice(2, 7)}`, ts: Date.now() },
    ])
  }, [])

  // Resize native window smoothly when expanding/collapsing or showing confirmation/error banner
  useEffect(() => {
    const needsExpand = expanded || Boolean(confirmReq)
    setWindowSize(needsExpand ? 560 : 540, needsExpand ? 580 : errorBanner ? 156 : 116)
  }, [expanded, confirmReq, errorBanner])

  // Auto-scroll timeline
  useEffect(() => {
    timelineEndRef.current?.scrollIntoView({ behavior: 'smooth' })
  }, [timeline])

  // Bootstrap bridge info from Tauri
  useEffect(() => {
    let active = true
    const init = async () => {
      try {
        const info = await getBridgeInfo()
        if (!active) return
        setBridge(info)
        if (!info.ready && info.error) {
          setErrorBanner(info.error)
        }
        setKeyStatus(await getKeyStatus())
      } catch (e) {
        if (active) setErrorBanner(String(e))
      }
    }
    init()
    return () => {
      active = false
    }
  }, [])

  // Fetch initial catalog, settings, and history when HTTP bridge is ready
  useEffect(() => {
    if (!http) return
    let active = true
    Promise.all([http.getCatalog(), http.getSettings(), http.getHistory()])
      .then(([cat, cfg, hist]) => {
        if (!active) return
        setCatalog(cat.providers)
        if (cat.agents?.length) setAgents(cat.agents)
        setSettings(cfg.settings)
        setKeyStatus((prev) => ({ ...prev, ...cfg.keys_configured }))
        setHistory(hist.items)
        setErrorBanner(null)
      })
      .catch((e) => {
        if (active) setErrorBanner(`Brain sync failed: ${e}`)
      })
    return () => {
      active = false
    }
  }, [http])

  // Connect WebSocket for real-time agent events
  useEffect(() => {
    if (!bridge?.ready || !bridge.ws_url) return
    let closedByCleanup = false
    let reconnectTimer: number | undefined

    const connect = () => {
      const ws = new WebSocket(bridge.ws_url)
      wsRef.current = ws

      ws.onopen = () => {
        setConnected(true)
        setErrorBanner(null)
      }

      ws.onclose = () => {
        setConnected(false)
        if (!closedByCleanup) {
          reconnectTimer = window.setTimeout(connect, 1500)
        }
      }

      ws.onerror = () => {
        setConnected(false)
      }

      ws.onmessage = (ev) => {
        try {
          const msg = JSON.parse(ev.data) as { type: string; data: Record<string, unknown> }
          const d = msg.data || {}
          switch (msg.type) {
            case 'state':
              setAgentState(d as unknown as AgentState)
              break
            case 'task.started':
              setTimeline([])
              setExpanded(true)
              setTab('timeline')
              setErrorBanner(null)
              pushTimeline({
                kind: 'plan',
                text: `Task: ${String(d.text || '')} (${String(d.mode || '')})`,
              })
              break
            case 'plan.step':
              pushTimeline({ kind: d.is_error ? 'error' : 'plan', text: String(d.text || '') })
              break
            case 'action.event':
              pushTimeline({
                kind: 'action',
                verb: String(d.verb || ''),
                text: String(d.description || d.verb || ''),
                injected: Boolean(d.injected),
                elapsed_ms: Number(d.elapsed_ms || 0),
                error: d.error ? String(d.error) : null,
              })
              break
            case 'assistant.say':
              pushTimeline({ kind: 'say', text: String(d.text || '') })
              break
            case 'confirm.request':
              setExpanded(true)
              setConfirmReq(d as unknown as ConfirmRequest)
              break
            case 'task.finished':
              setConfirmReq(null)
              pushTimeline({
                kind: d.ok ? 'done' : 'error',
                text: String(d.summary || d.error || d.status || 'Finished'),
              })
              break
            case 'speech.final':
              if (d.text) setInputText(String(d.text))
              break
            case 'observation.update':
              setObservation(d as unknown as ScreenObservation)
              setObserving(false)
              break
            case 'history.update':
              if (Array.isArray(d.items)) setHistory(d.items as HistoryItem[])
              break
            case 'error':
              setErrorBanner(String(d.message || 'Unknown error'))
              pushTimeline({ kind: 'error', text: String(d.message || 'Error') })
              break
          }
        } catch {
          // Ignore malformed frame
        }
      }
    }

    connect()
    return () => {
      closedByCleanup = true
      if (reconnectTimer) window.clearTimeout(reconnectTimer)
      wsRef.current?.close()
      wsRef.current = null
    }
  }, [bridge, pushTimeline])

  const sendWs = useCallback((type: string, data: Record<string, unknown> = {}) => {
    const ws = wsRef.current
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify({ type, data }))
      return true
    }
    return false
  }, [])

  // Subscribe to Tauri global shortcut / system tray events
  useEffect(() => {
    const unlisteners: Array<() => void> = []
    listenTauriEvent('skydive://shortcut-activated', () => {
      inputRef.current?.focus()
      setErrorBanner(null)
      if (isListeningRef.current) {
        sendWsRef.current('ptt.stop', { auto_run: true })
      } else {
        sendWsRef.current('ptt.start', {})
      }
    }).then((u) => unlisteners.push(u))

    listenTauriEvent<string>('skydive://set-mode', (mode) => {
      sendWs('set_mode', { mode })
      setSettings((s) => ({ ...s, mode: mode as ExecutionMode }))
    }).then((u) => unlisteners.push(u))

    listenTauriEvent('skydive://open-settings', () => {
      setExpanded(true)
      setTab('settings')
    }).then((u) => unlisteners.push(u))

    listenTauriEvent('skydive://emergency-stop', () => {
      setConfirmReq(null)
      pushTimeline({ kind: 'error', text: 'Emergency stop triggered (Esc ×2)' })
    }).then((u) => unlisteners.push(u))

    // In-window double-Esc fallback in case security software filters WH_KEYBOARD_LL on unsigned binaries
    let lastEscMs = 0
    const onKeyDown = (ev: KeyboardEvent) => {
      if (ev.key !== 'Escape' || ev.repeat) return
      const now = Date.now()
      if (now - lastEscMs <= 650) {
        lastEscMs = 0
        sendWs('stop', { reason: 'Esc ×2 in window' })
        setConfirmReq(null)
        if (isTauri()) {
          void emergencyStop()
        } else {
          pushTimeline({ kind: 'error', text: 'Emergency stop triggered (Esc ×2)' })
        }
      } else {
        lastEscMs = now
      }
    }
    window.addEventListener('keydown', onKeyDown)

    return () => {
      window.removeEventListener('keydown', onKeyDown)
      unlisteners.forEach((u) => u())
    }
  }, [pushTimeline, sendWs])

  const handleSubmit = (textOverride?: string) => {
    const text = (textOverride ?? inputText).trim()
    if (!text) return
    if (!sendWs('run_task', { text, mode: settings.mode })) {
      setErrorBanner('Not connected to Python brain yet.')
      return
    }
    setInputText('')
  }

  const handleStop = async () => {
    sendWs('stop', { reason: 'Stop button clicked' })
    await emergencyStop()
    setConfirmReq(null)
  }

  const handleToggleMic = () => {
    setErrorBanner(null)
    if (agentState?.mic_active) {
      if (!sendWs('ptt.stop', { auto_run: true })) {
        setErrorBanner('Not connected to Python brain yet.')
      }
    } else if (!sendWs('ptt.start', {})) {
      setErrorBanner('Not connected to Python brain yet.')
    }
  }

  const handleRefreshObserve = async () => {
    if (!http) return
    setObserving(true)
    try {
      const obs = await http.observe(true)
      setObservation(obs)
    } catch (e) {
      setErrorBanner(String(e))
    } finally {
      setObserving(false)
    }
  }

  const handleSaveSettings = async (patch: Partial<SettingsState>) => {
    if (!http) return
    if (patch.shortcut && patch.shortcut !== settings.shortcut) {
      await updateGlobalShortcut(patch.shortcut)
    }
    const res = await http.saveSettings(patch)
    setSettings(res.settings)
  }

  const handleRestartBrain = async () => {
    setErrorBanner(null)
    const info = await restartBrain()
    setBridge(info)
    if (!info.ready && info.error) setErrorBanner(info.error)
  }

  const status = agentState?.status || 'idle'
  const isBusy = status === 'planning' || status === 'executing' || status === 'confirming'
  const isListening = status === 'listening' || Boolean(agentState?.mic_active)
  isListeningRef.current = isListening
  sendWsRef.current = sendWs

  const statusColor =
    status === 'executing'
      ? 'bg-emerald-400 animate-pulse'
      : status === 'planning'
        ? 'bg-sky-400 animate-pulse'
        : status === 'listening'
          ? 'bg-rose-400 animate-ping'
          : status === 'confirming'
            ? 'bg-amber-400 animate-pulse'
            : connected
              ? 'bg-emerald-500'
              : 'bg-zinc-500'

  return (
    <div className="flex h-full w-full flex-col overflow-hidden rounded-2xl border border-white/15 bg-zinc-950/[0.97] text-zinc-100 shadow-2xl backdrop-blur-xl">
      {/* Compact Header / Drag Handle */}
      <div
        data-tauri-drag-region
        className="flex items-center justify-between gap-2 border-b border-white/10 px-3 py-1.5 select-none"
      >
        <div data-tauri-drag-region className="flex min-w-0 items-center gap-2">
          <span className={`h-2 w-2 shrink-0 rounded-full ${statusColor}`} />
          <span data-tauri-drag-region className="text-xs font-semibold tracking-tight text-zinc-100">
            Skydive
          </span>
          <span
            className={`rounded-md border px-1.5 py-0.5 text-[10px] font-medium uppercase ${
              MODE_BADGE[settings.mode]
            }`}
          >
            {settings.mode}
          </span>
          {agentState?.is_demo && (
            <span className="rounded bg-white/10 px-1.5 py-0.5 text-[10px] text-zinc-300">
              Demo
            </span>
          )}
          {(agentState?.execution_mode || settings.execution_mode) === 'local' ? (
            <span className="rounded bg-emerald-500/20 px-1.5 py-0.5 text-[10px] font-medium text-emerald-200">
              LOCAL
            </span>
          ) : (agentState?.execution_mode || settings.execution_mode || 'hybrid') === 'hybrid' ? (
            <span className="rounded bg-sky-500/20 px-1.5 py-0.5 text-[10px] font-medium text-sky-200">
              HYBRID
            </span>
          ) : (
            <span className="rounded bg-violet-500/20 px-1.5 py-0.5 text-[10px] font-medium text-violet-200">
              OJ:{(settings.openjarvis_agent || 'openjarvis:orchestrator').split(':')[1]}
            </span>
          )}
          {agentState?.active_window?.process_name && (
            <span className="truncate text-[11px] text-zinc-400">
              • {agentState.active_window.process_name}
            </span>
          )}
        </div>

        <div className="flex items-center gap-1">
          {agentState?.screen_sharing && (
            <span
              title="Screen observation active"
              className="inline-flex items-center gap-1 rounded bg-sky-500/15 px-1.5 py-0.5 text-[10px] text-sky-300"
            >
              <Eye className="h-3 w-3" />
            </span>
          )}
          <button
            type="button"
            onClick={() => {
              setExpanded(true)
              setTab('settings')
            }}
            title="Settings"
            className="rounded-lg p-1 text-zinc-400 transition hover:bg-white/10 hover:text-zinc-100"
          >
            <Settings className="h-3.5 w-3.5" />
          </button>
          <button
            type="button"
            onClick={() => setExpanded((v) => !v)}
            title={expanded ? 'Compact mode' : 'Expand panel'}
            className="rounded-lg p-1 text-zinc-400 transition hover:bg-white/10 hover:text-zinc-100"
          >
            {expanded ? <ChevronUp className="h-3.5 w-3.5" /> : <ChevronDown className="h-3.5 w-3.5" />}
          </button>
        </div>
      </div>

      {/* Main Command Bar */}
      <div className="flex items-center gap-2 px-3 py-2.5">
        <button
          type="button"
          onClick={handleToggleMic}
          title={isListening ? 'Stop speaking & run' : 'Push to talk'}
          className={`flex h-9 w-9 shrink-0 items-center justify-center rounded-xl border transition ${
            isListening
              ? 'border-rose-400 bg-rose-500/20 text-rose-300'
              : 'border-white/10 bg-white/5 text-zinc-300 hover:bg-white/10 hover:text-white'
          }`}
        >
          {isListening ? <MicOff className="h-4 w-4" /> : <Mic className="h-4 w-4" />}
        </button>

        <input
          ref={inputRef}
          value={inputText}
          onChange={(e) => setInputText(e.target.value)}
          onFocus={() => setInputFocused(true)}
          onBlur={() => window.setTimeout(() => setInputFocused(false), 160)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && !e.shiftKey) {
              e.preventDefault()
              setSuggestions([])
              handleSubmit()
            }
          }}
          placeholder={
            isListening
              ? 'Listening... speak now (auto-stops after 1.4s silence, or click mic)'
              : `Ask Skydive (${settings.shortcut.replace('CommandOrControl', 'Ctrl')})...`
          }
          className="h-9 min-w-0 flex-1 rounded-xl border border-white/10 bg-white/[0.04] px-3 text-xs text-zinc-100 placeholder:text-zinc-500 focus:border-sky-500/60 focus:outline-none"
        />

        {isBusy ? (
          <button
            type="button"
            onClick={handleStop}
            title="Emergency Stop (Esc twice)"
            className="inline-flex h-9 shrink-0 items-center gap-1.5 rounded-xl bg-rose-500 px-3 text-xs font-semibold text-white transition hover:bg-rose-400"
          >
            <Square className="h-3 w-3 fill-current" />
            Stop
          </button>
        ) : (
          <button
            type="button"
            onClick={() => handleSubmit()}
            disabled={!inputText.trim() || !connected}
            className="inline-flex h-9 shrink-0 items-center gap-1.5 rounded-xl bg-sky-500 px-3 text-xs font-semibold text-zinc-950 transition hover:bg-sky-400 disabled:opacity-40"
          >
            <Send className="h-3.5 w-3.5" />
            Run
          </button>
        )}
      </div>

      {errorBanner && (
        <div className="mx-3 mb-2 flex items-center justify-between gap-2 rounded-lg border border-rose-500/30 bg-rose-950/50 px-2.5 py-1.5 text-[11px] text-rose-200">
          <span className="truncate">{errorBanner}</span>
          <div className="flex shrink-0 items-center gap-1">
            {(!connected || /brain|exited|timed out/i.test(errorBanner)) && (
              <button
                type="button"
                onClick={handleRestartBrain}
                className="inline-flex shrink-0 items-center gap-1 rounded bg-white/10 px-2 py-0.5 text-[10px] hover:bg-white/20"
              >
                <RefreshCw className="h-3 w-3" />
                Restart Brain
              </button>
            )}
            <button
              type="button"
              onClick={() => setErrorBanner(null)}
              title="Dismiss"
              className="rounded bg-white/10 px-1.5 py-0.5 text-[10px] hover:bg-white/20"
            >
              ×
            </button>
          </div>
        </div>
      )}

      {confirmReq && (
        <ConfirmCard
          request={confirmReq}
          onReply={(cid, approved) => {
            sendWs('confirm.reply', { confirm_id: cid, approved })
            setConfirmReq(null)
          }}
        />
      )}

      {/* Command Autocomplete Suggestions (populated only; user must press Enter or Run) */}
      {expanded && inputFocused && suggestions.length > 0 && (
        <div className="flex flex-wrap items-center gap-1 border-t border-white/5 bg-white/[0.02] px-3 py-1.5">
          <span className="text-[10px] text-zinc-500">Suggestions:</span>
          {suggestions.slice(0, 5).map((s) => (
            <button
              key={s.text}
              type="button"
              onMouseDown={(e) => {
                e.preventDefault()
                setInputText(s.text)
                setSuggestions([])
              }}
              title={s.description || s.source}
              className="rounded-md border border-white/10 bg-white/5 px-2 py-0.5 text-[10px] text-zinc-300 hover:border-sky-400/40 hover:bg-sky-500/15 hover:text-white"
            >
              {s.text}
            </button>
          ))}
        </div>
      )}

      {/* Expanded Workspace */}
      {expanded && (
        <div className="flex min-h-0 flex-1 flex-col border-t border-white/10">
          <nav className="flex items-center gap-1 border-b border-white/10 px-3 py-1.5 text-[11px]">
            {(
              [
                ['timeline', 'Timeline', Activity],
                ['observe', 'Screen & UI', Eye],
                ['skills', 'Skills', Layers],
                ['history', 'History', History],
                ['settings', 'Settings', Settings],
              ] as const
            ).map(([id, label, Icon]) => (
              <button
                key={id}
                type="button"
                onClick={() => {
                  setTab(id)
                  if (id === 'observe' && !observation) handleRefreshObserve()
                  if (id === 'skills') void refreshSkills()
                  if (id === 'settings' && !doctor && http) http.getDoctor().then(setDoctor)
                }}
                className={`inline-flex items-center gap-1.5 rounded-lg px-2.5 py-1 font-medium transition ${
                  tab === id
                    ? 'bg-white/10 text-white'
                    : 'text-zinc-400 hover:bg-white/5 hover:text-zinc-200'
                }`}
              >
                <Icon className="h-3.5 w-3.5" />
                {label}
              </button>
            ))}
          </nav>

          <div className="min-h-0 flex-1 overflow-hidden">
            {tab === 'timeline' && (
              <div className="flex h-full flex-col gap-1.5 overflow-y-auto p-3 text-xs">
                {timeline.length === 0 ? (
                  <div className="flex h-full flex-col items-center justify-center gap-2 text-center text-zinc-500">
                    <Terminal className="h-6 w-6 opacity-50" />
                    <p className="max-w-xs text-xs leading-relaxed">
                      Type a task or press the microphone. Double-tap <kbd className="rounded bg-white/10 px-1">Esc</kbd> anytime to stop immediately.
                    </p>
                  </div>
                ) : (
                  timeline.map((item) => (
                    <div
                      key={item.id}
                      className={`rounded-lg border px-2.5 py-1.5 ${
                        item.kind === 'error' || item.error
                          ? 'border-rose-500/30 bg-rose-950/30 text-rose-200'
                          : item.kind === 'done'
                            ? 'border-emerald-500/30 bg-emerald-950/30 text-emerald-200'
                            : item.kind === 'say'
                              ? 'border-sky-500/30 bg-sky-950/30 text-sky-100'
                              : 'border-white/10 bg-white/[0.03] text-zinc-200'
                      }`}
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-mono text-[11px]">{item.text}</span>
                        {typeof item.elapsed_ms === 'number' && (
                          <span className="shrink-0 text-[10px] text-zinc-500">
                            {item.injected ? 'live' : 'dry'} • {item.elapsed_ms}ms
                          </span>
                        )}
                      </div>
                      {item.error && <div className="mt-1 text-[11px] text-rose-300">{item.error}</div>}
                    </div>
                  ))
                )}
                <div ref={timelineEndRef} />
              </div>
            )}

            {tab === 'observe' && (
              <ObservationPanel
                observation={observation}
                loading={observing}
                onRefresh={handleRefreshObserve}
              />
            )}

            {tab === 'skills' && (
              <SkillsPanel
                skills={skills}
                history={skillHistory}
                workflows={workflows}
                onToggleSkill={async (sid, en) => {
                  if (!http) return
                  await http.toggleSkill(sid, en)
                  await refreshSkills()
                }}
                onInstallSkill={async (src, approved) => {
                  if (!http) return { ok: false, error: 'Brain offline' }
                  const res = await http.installSkill(src, approved)
                  if (res.ok) await refreshSkills()
                  return res
                }}
                onRemoveSkill={async (sid) => {
                  if (!http) return
                  await http.removeSkill(sid)
                  await refreshSkills()
                }}
                onRunCommand={(cmd) => {
                  setTab('timeline')
                  handleSubmit(cmd)
                }}
                onDeleteWorkflow={async (wfId) => {
                  if (!http) return
                  await http.deleteWorkflow(wfId)
                  await refreshSkills()
                }}
              />
            )}

            {tab === 'history' && (
              <div className="h-full space-y-2 overflow-y-auto p-3 text-xs">
                {history.length === 0 ? (
                  <div className="p-6 text-center text-zinc-500">No tasks recorded yet.</div>
                ) : (
                  history.map((h) => (
                    <div
                      key={h.task_id}
                      className="flex items-start justify-between gap-2 rounded-xl border border-white/10 bg-white/[0.03] p-2.5"
                    >
                      <div className="min-w-0">
                        <div className="truncate font-medium text-zinc-100">{h.text}</div>
                        <div className="mt-0.5 text-[11px] text-zinc-400">
                          {h.status} • {h.engine || h.agent_profile || 'skydive'} • {h.mode} • {h.commands} actions • {h.duration_s}s
                        </div>
                        {h.summary && <div className="mt-1 text-[11px] text-zinc-300">{h.summary}</div>}
                      </div>
                      <button
                        type="button"
                        onClick={() => handleSubmit(h.text)}
                        title="Run again"
                        className="shrink-0 rounded-lg bg-white/10 p-1.5 text-zinc-200 hover:bg-white/20"
                      >
                        <Play className="h-3.5 w-3.5" />
                      </button>
                    </div>
                  ))
                )}
              </div>
            )}

            {tab === 'settings' && (
              <SettingsPanel
                settings={settings}
                catalog={catalog}
                keyStatus={keyStatus}
                doctor={doctor}
                onSaveSettings={handleSaveSettings}
                onSaveKey={async (vendor, secret) => {
                  setKeyStatus(await saveApiKey(vendor, secret))
                }}
                onDeleteKey={async (vendor) => {
                  setKeyStatus(await deleteApiKey(vendor))
                }}
                onTestProvider={(prov) =>
                  http
                    ? http.testProvider(prov)
                    : Promise.resolve({ ok: false, provider: prov, latency_ms: 0, error: 'Brain offline' })
                }
                onRunDoctor={async () => {
                  if (http) setDoctor(await http.getDoctor())
                }}
                onGetVoiceModels={() => (http ? http.getVoiceModels() : Promise.resolve(null))}
                onInstallVoiceModel={(model) =>
                  http ? http.installVoiceModel(model) : Promise.resolve({ ok: false, error: 'Brain offline' })
                }
                agents={agents}
                onGetOpenJarvisStatus={(): Promise<OpenJarvisStatus | null> =>
                  http ? http.getOpenJarvisStatus() : Promise.resolve(null)
                }
                onGetOpenJarvisTraces={(limit = 8): Promise<OpenJarvisTraceSummary[]> =>
                  http ? http.getOpenJarvisTraces(limit).then((r) => r.items || []) : Promise.resolve([])
                }
                onIngestOpenJarvisNote={(text) =>
                  http
                    ? http.ingestOpenJarvisMemory({ text, source: 'user-note', consent: true })
                    : Promise.resolve({ ok: false, error: 'Brain offline' })
                }
                onClearOpenJarvisMemory={() =>
                  http ? http.clearOpenJarvisMemory() : Promise.resolve({ ok: false })
                }
              />
            )}
          </div>
        </div>
      )}
    </div>
  )
}

export default App
