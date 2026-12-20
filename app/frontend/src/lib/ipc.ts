import { invoke } from '@tauri-apps/api/core'
import { listen, type UnlistenFn } from '@tauri-apps/api/event'
import type {
  AgentProfileMeta,
  BridgeInfo,
  DoctorReport,
  HistoryItem,
  OpenJarvisStatus,
  OpenJarvisTraceSummary,
  ProviderMeta,
  ProviderTestResult,
  ScreenObservation,
  SettingsState,
  SkillHistoryEntry,
  SkillInfo,
  SuggestionsResponse,
  UserWorkflowEntry,
  VoiceModelsStatus,
} from '../types'

export const isTauri = (): boolean =>
  typeof window !== 'undefined' && '__TAURI_INTERNALS__' in window

export async function getBridgeInfo(): Promise<BridgeInfo> {
  if (isTauri()) {
    return invoke<BridgeInfo>('get_bridge_info')
  }
  const fallbackPort = 8766
  const token = new URLSearchParams(window.location.search).get('token') || ''
  return {
    url: `http://127.0.0.1:${fallbackPort}`,
    ws_url: `ws://127.0.0.1:${fallbackPort}/v1/desktop/ws?token=${encodeURIComponent(token)}`,
    token,
    port: fallbackPort,
    ready: Boolean(token),
    error: token ? null : 'Running outside Tauri without bridge token',
  }
}

export async function restartBrain(): Promise<BridgeInfo> {
  return invoke<BridgeInfo>('restart_brain')
}

export async function emergencyStop(): Promise<void> {
  if (isTauri()) {
    await invoke('emergency_stop')
  }
}

export async function saveApiKey(vendor: string, secret: string): Promise<Record<string, boolean>> {
  return invoke<Record<string, boolean>>('save_api_key', { vendor, secret })
}

export async function getKeyStatus(): Promise<Record<string, boolean>> {
  if (!isTauri()) return {}
  return invoke<Record<string, boolean>>('get_key_status')
}

export async function deleteApiKey(vendor: string): Promise<Record<string, boolean>> {
  return invoke<Record<string, boolean>>('delete_api_key', { vendor })
}

export async function setWindowSize(width: number, height: number): Promise<void> {
  if (isTauri()) {
    await invoke('set_window_size', { width, height })
  }
}

export async function updateGlobalShortcut(shortcut: string): Promise<void> {
  if (isTauri()) {
    await invoke('update_global_shortcut', { shortcut })
  }
}

export async function listenTauriEvent<T>(name: string, cb: (payload: T) => void): Promise<UnlistenFn> {
  if (!isTauri()) return () => {}
  return listen<T>(name, (ev) => cb(ev.payload))
}

export class BrainHttpClient {
  constructor(private readonly baseUrl: string, private readonly token: string) {}

  private async request<T>(path: string, init?: RequestInit): Promise<T> {
    const res = await fetch(`${this.baseUrl}${path}`, {
      ...init,
      headers: {
        Authorization: `Bearer ${this.token}`,
        ...(init?.body ? { 'Content-Type': 'application/json' } : {}),
        ...(init?.headers || {}),
      },
    })
    if (!res.ok) {
      const txt = await res.text()
      throw new Error(txt || `HTTP ${res.status}`)
    }
    return res.json() as Promise<T>
  }

  getCatalog() {
    return this.request<{ providers: ProviderMeta[]; modes: string[]; agents?: AgentProfileMeta[] }>('/v1/providers/catalog')
  }

  getSettings() {
    return this.request<{ settings: SettingsState; keys_configured: Record<string, boolean> }>('/v1/settings')
  }

  saveSettings(patch: Partial<SettingsState>) {
    return this.request<{ ok: boolean; settings: SettingsState }>('/v1/settings', {
      method: 'POST',
      body: JSON.stringify(patch),
    })
  }

  testProvider(provider?: string) {
    return this.request<ProviderTestResult>('/v1/provider/test', {
      method: 'POST',
      body: JSON.stringify({ provider }),
    })
  }

  getDoctor() {
    return this.request<DoctorReport>('/v1/doctor')
  }

  observe(includeImage = true) {
    return this.request<ScreenObservation>(`/v1/observe?image=${includeImage ? '1' : '0'}`)
  }

  getHistory() {
    return this.request<{ items: HistoryItem[] }>('/v1/history')
  }

  stop(reason = 'stopped by user') {
    return this.request<{ ok: boolean }>('/v1/stop', {
      method: 'POST',
      body: JSON.stringify({ reason }),
    })
  }

  getVoiceModels() {
    return this.request<VoiceModelsStatus>('/v1/voice/models')
  }

  installVoiceModel(model: string) {
    return this.request<{ ok: boolean; model?: string; error?: string }>('/v1/voice/models/install', {
      method: 'POST',
      body: JSON.stringify({ model }),
    })
  }

  getOpenJarvisStatus() {
    return this.request<{ ok: boolean } & OpenJarvisStatus>('/v1/openjarvis/status')
  }

  getOpenJarvisTraces(limit = 10) {
    return this.request<{ ok: boolean; items: OpenJarvisTraceSummary[]; error?: string }>(
      `/v1/openjarvis/traces?limit=${limit}`,
    )
  }

  ingestOpenJarvisMemory(payload: { text?: string; path?: string; source?: string; consent: boolean }) {
    return this.request<{ ok: boolean; count?: number; error?: string }>('/v1/openjarvis/memory/ingest', {
      method: 'POST',
      body: JSON.stringify(payload),
    })
  }

  clearOpenJarvisMemory() {
    return this.request<{ ok: boolean; count?: number }>('/v1/openjarvis/memory/clear', {
      method: 'POST',
      body: JSON.stringify({}),
    })
  }

  getSkills() {
    return this.request<{ ok: boolean; skills: SkillInfo[]; history: SkillHistoryEntry[] }>('/v1/skills')
  }

  toggleSkill(skill_id: string, enabled: boolean) {
    return this.request<{ ok: boolean; skill_id?: string; enabled?: boolean; error?: string }>('/v1/skills/toggle', {
      method: 'POST',
      body: JSON.stringify({ skill_id, enabled }),
    })
  }

  installSkill(source_path: string, trust_approved: boolean) {
    return this.request<{ ok: boolean; skill_id?: string; version?: string; error?: string }>('/v1/skills/install', {
      method: 'POST',
      body: JSON.stringify({ source_path, trust_approved }),
    })
  }

  removeSkill(skill_id: string) {
    return this.request<{ ok: boolean; skill_id?: string; error?: string }>('/v1/skills/remove', {
      method: 'POST',
      body: JSON.stringify({ skill_id }),
    })
  }

  getWorkflows() {
    return this.request<{ ok: boolean; workflows: UserWorkflowEntry[] }>('/v1/workflows')
  }

  deleteWorkflow(workflow_id: string) {
    return this.request<{ ok: boolean; error?: string }>('/v1/workflows/delete', {
      method: 'POST',
      body: JSON.stringify({ workflow_id }),
    })
  }

  getSuggestions(q: string) {
    return this.request<SuggestionsResponse>(`/v1/commands/suggest?q=${encodeURIComponent(q)}`)
  }
}
