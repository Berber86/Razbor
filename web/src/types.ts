export type Severity = 'low' | 'medium' | 'high'
export type Impact = 'critical' | 'important' | 'nice_to_know'
export type ChipMode = 'single' | 'multi'
export type Urgency = 'low' | 'medium' | 'high' | 'critical'

export type LLMProviderId = 'hydra' | 'openrouter' | 'routerai'

export interface ProviderInfo {
  id: string
  label: string
  base_url: string
  default_model: string
  env_key: string
  models: string[]
  env_key_configured: boolean
}

export interface ProvidersCatalog {
  providers: ProviderInfo[]
  defaults: { provider: string; model: string }
  mock_mode: boolean
  model_pattern: string
  notes: string[]
}

/** То, что лежит в localStorage браузера (ключи по провайдерам). */
export interface LLMSettings {
  provider: LLMProviderId
  model: string
  keys: Record<LLMProviderId, string>
}

/** То, что уходит на бэкенд вместе с запросом и НЕ сохраняется на диске. */
export interface LLMRequestSettings {
  provider: string
  model: string
  api_key: string
}

export interface Health {
  status: string
  llm_mode: 'mock' | 'live'
  model: string
  default_llm?: { provider: string; model: string }
  providers?: string[]
  profile_loaded: boolean
  profile_user_id: string | null
  sessions_dir: string
  stage: string
}

export interface LinguisticMarker {
  quote: string
  kind: string
  label: string
  read: string
  severity: Severity
}

export interface ProfileContradiction {
  profile_ref: string
  declared: string
  observed: string
  note: string
}

export interface ContextGap {
  id: string
  gap: string
  why_it_matters: string
  impact: Impact
  covered_by_profile: boolean
}

export interface KnownFact {
  source_layer: 'traits_and_cognitive' | 'life_nuances' | 'contradictions_and_defenses' | 'blind_spots'
  source_id: string
  category?: string | null
  fact: string
  why_used: string
  stale: boolean
}

export interface InitialExtraction {
  domain: string
  domain_tags: string[]
  stuck_type: string
  stuck_type_note: string
  urgency: Urgency
  urgency_note: string
  situation_oneline: string
  explicit_facts: string[]
  stakes_guess: string
  linguistic_markers: LinguisticMarker[]
  contradictions: ProfileContradiction[]
  context_gaps: ContextGap[]
  known_from_profile: KnownFact[]
}

export interface ChipOption {
  id: string
  label: string
}

export interface ChipGroup {
  id: string
  parameter: string
  why_it_matters: string
  mode: ChipMode
  options: ChipOption[]
}

export interface OptionalQuestion {
  id: string
  question: string
  why_this_stings: string
  placeholder: string
}

export interface CalibrationSchema {
  intro: string
  chip_groups: ChipGroup[]
  optional_questions: OptionalQuestion[]
}

export interface ProfileSummary {
  user_id: string
  traits_count: number
  current_facts_count: number
  stale_facts_count: number
  blind_spots_count: number
  updated_at: string | null
}

export interface LlmRunInfo {
  mode: 'mock' | 'live'
  provider: string | null
  model: string
  latency_ms: number
  attempts: number
  response_format: string | null
  request_id: string | null
}

export interface StartResponse {
  session_id: string
  created_at: string
  stage: string
  raw_query: string
  initial_extraction: InitialExtraction
  calibration_schema: CalibrationSchema
  profile_summary: ProfileSummary
  llm: LlmRunInfo
}

export interface CalibrationAnswers {
  selected_chips: Record<string, string[]>
  optional_answers: Record<string, string>
  skipped: boolean
  submitted_at: string
}

export interface ConstraintEntry {
  parameter: string
  parameter_id: string
  answers: string[]
  source: 'calibration' | 'profile'
  answered: boolean
  note: string | null
}

export interface ProfileFactInPlay {
  layer: string
  id: string
  headline: string
  detail: string | null
  weight: string | null
  why_it_matters: string
  stale: boolean
}

export interface OpenAnswerRead {
  question_id: string
  question: string
  answer: string | null
  probes: string
  read: string
}

export interface Completeness {
  score: number
  level: 'high' | 'medium' | 'low'
  skipped: boolean
  summary: string
}

export interface FinalContextPayload {
  situation_framing: string
  domain: string
  domain_tags: string[]
  stuck_type: string
  urgency: Urgency
  confirmed_constraints: ConstraintEntry[]
  profile_facts_in_play: ProfileFactInPlay[]
  linguistic_flags: LinguisticMarker[]
  contradictions_in_play: ProfileContradiction[]
  open_answers: OpenAnswerRead[]
  remaining_unknowns: string[]
  completeness: Completeness
  handoff_notes: string[]
}

export interface SessionEvent {
  at: string
  step: string
  note: string
}

export interface SessionFile {
  schema_version: string
  session_id: string
  created_at: string
  updated_at: string
  stage: string
  raw_query: string
  llm: LlmRunInfo | null
  initial_extraction: InitialExtraction | null
  calibration_schema: CalibrationSchema | null
  calibration_answers: CalibrationAnswers | null
  final_context_payload: FinalContextPayload | null
  events: SessionEvent[]
}

// Снимок состояния сессии: страхует калибровку на serverless, где между запросами
// может не быть общего диска (Vercel). Локально бэкенд просто читает файл сессии.
export interface SessionSnapshot {
  raw_query: string
  initial_extraction: InitialExtraction
  calibration_schema: CalibrationSchema
  llm: LlmRunInfo | null
}

export interface CalibratePayload {
  selected_chips: Record<string, string[]>
  optional_answers: Record<string, string>
  skipped: boolean
  session_snapshot?: SessionSnapshot
}
