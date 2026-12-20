export type ExecutionMode = 'dry-run' | 'drive' | 'background' | 'guide'

export type AgentStatus =
  | 'idle'
  | 'listening'
  | 'planning'
  | 'executing'
  | 'confirming'
  | 'error'

export interface BridgeInfo {
  url: string
  ws_url: string
  token: string
  port: number
  ready: boolean
  error?: string | null
}

export interface WindowInfo {
  hwnd: number
  pid: number
  process_name: string
  exe_path: string
  title: string
  rect: [number, number, number, number]
}

export type PolicyExecutionMode = 'local' | 'hybrid' | 'openjarvis'

export interface AgentState {
  status: AgentStatus
  mode: ExecutionMode
  provider: string
  is_demo: boolean
  decider: string
  stt: string
  tts_enabled: boolean
  mic_active: boolean
  screen_sharing: boolean
  active_task_id: string | null
  active_task_text: string
  active_window: WindowInfo
  key_status: Record<string, boolean>
  openjarvis_enabled?: boolean
  execution_mode?: PolicyExecutionMode
  openjarvis_agent?: string
  agent_profile?: string
}

export interface TimelineItem {
  id: string
  kind: 'plan' | 'action' | 'say' | 'error' | 'done'
  text: string
  verb?: string
  injected?: boolean
  elapsed_ms?: number
  error?: string | null
  ts: number
}

export interface ConfirmRequest {
  confirm_id: string
  task_id: string
  reason: string
  target_app: string
}

export interface UIAElement {
  id: number
  name: string
  role: string
  control_type: string
  automation_id: string
  rect: [number, number, number, number]
  center: [number, number]
  is_enabled: boolean
  is_password: boolean
  value: string
  patterns: string[]
}

export interface ScreenObservation {
  active_window: WindowInfo
  excluded: boolean
  elements: UIAElement[]
  redacted_password_count: number
  frame_b64: string | null
  width: number
  height: number
}

export interface ProviderMeta {
  vendor: string
  label: string
  default_model: string
  models: string[]
  requires_key: boolean
  env_var?: string
  base_url?: string
  supports_vision: boolean
  local: boolean
}

export interface SettingsState {
  provider: string
  decider: string
  mode: ExecutionMode
  stt: string
  stt_language: string
  tts_enabled: boolean
  shortcut: string
  excluded_apps: string[]
  confirmations: boolean
  max_turns: number
  fps: number
  max_edge: number
  display: number
  nvidia_url: string
  openai_compatible_url: string
  ollama_url: string
  lmstudio_url: string
  openjarvis_enabled?: boolean
  execution_mode?: PolicyExecutionMode
  openjarvis_agent?: string
  agent_profile?: string
  openjarvis_memory_enabled?: boolean
  openjarvis_traces_enabled?: boolean
}

export interface AgentProfileMeta {
  id: string
  label: string
  backend: 'skydive' | 'local' | 'hybrid' | 'openjarvis'
  description: string
  supports_tools: boolean
}

export interface OpenJarvisStatus {
  available: boolean
  enabled: boolean
  execution_mode?: PolicyExecutionMode
  openjarvis_agent?: string
  agent: string
  memory_enabled: boolean
  traces_enabled: boolean
  memory_entries: number
  trace_count: number
  data_dir?: string
  telemetry?: string
  agents: AgentProfileMeta[]
  error?: string
}

export interface OpenJarvisTraceSummary {
  trace_id: string
  query: string
  agent: string
  model: string
  engine: string
  result: string
  outcome: string | null
  started_at: number
  ended_at: number
  total_tokens: number
  total_latency_seconds: number
  step_count: number
}

export interface HistoryItem {
  task_id: string
  text: string
  mode: ExecutionMode
  provider: string
  execution_mode?: PolicyExecutionMode
  agent_profile?: string
  engine?: string
  status: string
  summary: string
  turns: number
  commands: number
  duration_s: number
  timestamp: number
}

export interface DoctorReport {
  ok: boolean
  windows_version: string
  python_version: string
  agent_version: string
  displays: Array<{ display_id: number; width_pt: number; height_pt: number; scale: number; is_main: boolean }>
  microphones: string[]
  uia_available: boolean
  active_window: WindowInfo
  provider: string
  decider: string
  stt: string
  local_stt_problem: string | null
  keys_configured: Record<string, boolean>
  openjarvis?: OpenJarvisStatus
}

export interface ProviderTestResult {
  ok: boolean
  provider: string
  supports_vision?: boolean
  latency_ms: number
  reply_preview?: string
  error?: string
}

export interface VoiceModelsStatus {
  ok: boolean
  python_supported: boolean
  runtime_available: boolean
  models: Record<string, { ready: boolean; size_mb: number }>
}

export interface SkillCommandInfo {
  phrase: string
  capability_id: string
  description: string
  examples: string[]
}

export interface SkillWorkflowInfo {
  workflow_id: string
  name: string
  description: string
  activation_phrases: string[]
  steps: Array<{ capability_id: string; description: string }>
}

export interface SkillInfo {
  skill_id: string
  name: string
  version: string
  schema_version: string
  description: string
  activation_phrases: string[]
  required_capabilities: string[]
  required_dependencies: string[]
  permissions: string[]
  requires_confirmation: boolean
  offline_available: boolean
  supported_apps: string[]
  author: string
  license: string
  builtin: boolean
  trusted: boolean
  enabled: boolean
  missing_dependencies: string[]
  commands: SkillCommandInfo[]
  workflows: SkillWorkflowInfo[]
}

export interface SkillHistoryEntry {
  timestamp: number
  skill_id: string
  capability_id: string
  command: string
  ok: boolean
  status: string
}

export interface UserWorkflowEntry {
  workflow_id: string
  name: string
  description: string
  steps: Array<Record<string, unknown>>
  updated_at?: number
}

export interface CommandSuggestionItem {
  text: string
  source: string
  description: string
}

export interface SuggestionsResponse {
  ok: boolean
  query: string
  suggestions: CommandSuggestionItem[]
  corrections: string[]
  recent: string[]
}
