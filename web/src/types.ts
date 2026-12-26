export type Severity = 'low' | 'medium' | 'high'
export type Impact = 'critical' | 'important' | 'nice_to_know'
export type ChipMode = 'single' | 'multi'
export type Urgency = 'low' | 'medium' | 'high' | 'critical'

export type LLMProviderId = 'hydra' | 'openrouter' | 'routerai'

/** ── Итерация 2: рой гипотез, зонды, веса ── */
export type SwarmSlice =
  | 'root_reframing'
  | 'economics_and_resources'
  | 'strategy_and_mechanics'
  | 'risk_and_constraints'
  | 'cognitive_trap'
  | 'hidden_payoff'
export type HypothesisStatus = 'active' | 'confirmed' | 'eliminated' | 'winner'
export type HypothesesCount = 6 | 12 | 18
export type ProbeType = 'provocation_cards' | 'direct_fork' | 'clarify_miss'
export type Verdict = 'refute_hard' | 'refute_soft' | 'neutral' | 'support_soft' | 'support_hard'

export interface SwarmHypothesis {
  id: string
  slice: SwarmSlice
  title: string
  description: string
  weight: number
  previous_weight: number
  status: HypothesisStatus
  initial_priority: number
  profile_anchor: string | null
  /** Гипотеза родилась из нового факта в ответе пользователя (мутация роя). */
  is_mutated?: boolean
}

export interface ProbeOption {
  id: string
  label: string
  target_hypothesis_ids: string[]
  linked_hypothesis_ids?: string[]
}

export interface Probe {
  step: number
  probe_type: ProbeType
  question: string
  why_this_split: string
  options: ProbeOption[]
  target_hypothesis_ids: string[]
  allow_free_text: boolean
}

export interface WeightUpdate {
  hypothesis_id: string
  verdict: Verdict
  multiplier: number
  weight_before: number
  weight_after: number
  eliminated: boolean
}

export interface ProbeAnswerPayload {
  option_ids: string[]
  free_text: string
  nothing_fits: boolean
}

export interface ProbeStep {
  step: number
  probe: Probe
  answer: ProbeAnswerPayload
  read: string
  weight_updates: WeightUpdate[]
  /** Гипотезы, добавленные мутацией роя на этом шаге. */
  mutated_ids?: string[]
  /** «Всё мимо»: промах карточек модели, не сопротивление пользователя. */
  model_miss?: boolean
  /** Что сделал бэкенд после промаха: уточнение или пересборка роя. */
  recovery?: 'none' | 'clarify' | 'mutation'
  at: string
}

export interface DiagnosisSummary {
  status: 'completed_early' | 'max_probes_reached'
  winner_ids: string[]
  reason: string
  probes_used: number
  active_left: number
  finished_at: string
}

export interface SwarmInitResponse {
  session_id: string
  stage: string
  hypotheses_count: HypothesesCount
  hypotheses_swarm: SwarmHypothesis[]
  probe: Probe
  probes_used: number
  max_probes: number
  min_probes: number
  llm: LlmRunInfo[]
}

export interface ProbeAnswerResponse {
  session_id: string
  stage: string
  hypotheses_count: HypothesesCount
  hypotheses_swarm: SwarmHypothesis[]
  applied: ProbeStep
  next_probe: Probe | null
  diagnosis_summary: DiagnosisSummary | null
  probes_used: number
  max_probes: number
  min_probes: number
  llm: LlmRunInfo[]
}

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
  hypotheses_counts?: HypothesesCount[]
  default_hypotheses_count?: HypothesesCount
  probe_limits?: Record<string, [number, number]>
  default_llm?: { provider: string; model: string }
  providers?: string[]
  radar?: {
    model: string
    normalized_sum: boolean
    initial_confidence_range: [number, number]
    elimination_threshold: number
    confirmed_threshold: number
    uncertain_range: [number, number]
    max_mutations_per_session: number
  }
  profile_loaded: boolean
  profile_user_id: string | null
  profile_mode?: ProfileMode
  profile_modes?: Record<
    ProfileMode,
    {
      state_path: string
      exists: boolean
      writable?: boolean
      loaded?: boolean
      user_id?: string
      traits_count?: number
      current_facts_count?: number
      assets_count?: number
      blind_spots_count?: number
    }
  >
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
  self_reported_admissions?: SelfReportedAdmission[]
  structural_anomalies?: StructuralAnomaly[]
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
  profile_hint?: string | null
  profile_fact_id?: string | null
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
  assets_count?: number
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
  profile_mode?: ProfileMode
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
  /** ID группы чипсов, к которой жёстко привязан ответ (не позиция в массиве). */
  chip_group_id?: string | null
  /** Человеческая метка той же группы чипсов. */
  chip_group_label?: string | null
  answers: string[]
  source: 'calibration' | 'profile' | 'query'
  signal_source?: 'APPROXIMATE_UI_CHIP' | 'VERBATIM_USER_FACT' | 'PROFILE_RECORD'
  answered: boolean
  status?: 'confirmed' | 'not_provided'
  note: string | null
}

/** Тезис, который пользователь уже назвал вслух: его нельзя продавать как открытие. */
export interface SelfReportedAdmission {
  thesis: string
  evidence: string
  source: 'query' | 'calibration' | 'profile'
}

/** Кричащая нестыковка в данных: первый срез роя обязан её атаковать. */
export interface StructuralAnomaly {
  id: string
  anomaly: string
  why_it_matters: string
  severity: Severity
  kind: 'unexplained_survival' | 'abstract_plan' | 'broken_foundation' | 'missing_root' | 'other'
}

/** Аномалия, которую пользователь фактически объяснил в парадоксах. */
export interface ResolvedAnomaly {
  id: string
  anomaly: string
  resolved_fact: string
  severity: Severity
  kind: StructuralAnomaly['kind']
}

export interface NotProvidedField {
  field: string
  parameter: string
  kind: 'calibration_chip' | 'open_question'
  status: 'NOT_PROVIDED_BY_USER'
  meaning: string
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
  verified_constraints?: ConstraintEntry[]
  self_reported_admissions?: SelfReportedAdmission[]
  structural_anomalies?: StructuralAnomaly[]
  resolved_anomalies?: ResolvedAnomaly[]
  synthesized_truths?: string[]
  profile_facts_in_play: ProfileFactInPlay[]
  linguistic_flags: LinguisticMarker[]
  contradictions_in_play: ProfileContradiction[]
  open_answers: OpenAnswerRead[]
  not_provided?: NotProvidedField[]
  remaining_unknowns: string[]
  completeness: Completeness
  handoff_notes: string[]
}

/** ── Этап парадоксов: 3×5 → 2×4 → 1×3 ── */
export type ParadoxFunnelStatus = 'pending' | 'round_1' | 'round_2' | 'round_3' | 'completed' | 'skipped'

export interface ParadoxItem {
  id: string
  title: string
  question: string
  options: string[]
  selected_options: string[]
  free_text: string | null
  selected_signal_source: 'APPROXIMATE_UI_CHIP' | 'VERBATIM_USER_FACT' | 'PROFILE_RECORD'
  free_text_signal_source: 'APPROXIMATE_UI_CHIP' | 'VERBATIM_USER_FACT' | 'PROFILE_RECORD'
}

export interface ParadoxRound {
  round_number: 1 | 2 | 3
  title: string
  paradoxes: ParadoxItem[]
}

export interface ParadoxFunnel {
  status: ParadoxFunnelStatus
  current_round: 1 | 2 | 3
  rounds: ParadoxRound[]
  synthesized_truths: string[]
  /** Закрытые фактами аномалии: показываются в итоге парадоксов и не висят в радаре. */
  resolved_anomalies: ResolvedAnomaly[]
}

export interface ParadoxResponse {
  session_id: string
  stage: string
  funnel: ParadoxFunnel
  round: ParadoxRound | null
  completed: boolean
  skipped: boolean
  llm: LlmRunInfo[]
}

export interface ParadoxAnswerPayload {
  paradox_id: string
  selected_options: string[]
  free_text: string
}

export interface SessionEvent {
  at: string
  step: string
  note: string
}

/** ── Итерация 3: стратегическое досье ── */
export type DossierBlockId =
  | 'verdict'
  | 'reality_vs_strategy'
  | 'self_deception'
  | 'hidden_context'
  | 'root_reframing'
  | 'failure_modes'
  | 'leverage_action'
export type DossierStatus = 'pending' | 'ready'
export type DossierFeedback = 'hit' | 'challenged'
export type DossierAction = 'hit' | 'deep_dive' | 'challenge'
export type DossierInteractionType = 'challenge' | 'deep_dive'
export type CrossExamMode = 'resistance' | 'model_miss'

export interface DossierInteraction {
  type: DossierInteractionType
  user_note: string | null
  strategist_reply: string
  updated_content: string | null
  mode: CrossExamMode | null
  timestamp: string
}

export interface DossierBlock {
  id: DossierBlockId
  title: string
  content: string
  evidence_refs: string[]
  feedback: DossierFeedback | null
  interactions: DossierInteraction[]
}

export interface Dossier {
  status: DossierStatus
  generated_at: string | null
  strategist_note: string
  blocks: DossierBlock[]
}

/** ── Шаг 2/3: пространство решений ── */
export type RouteId = 'R1' | 'R2' | 'R3'
export type RouteFeasibility = 'viable_now' | 'requires_blocker_zero' | 'high_tail_risk'
export type StrategySpaceStatus = 'pending' | 'ready' | 'selected'

export interface StrategyRoute {
  id: RouteId
  title: string
  core_mechanism: string
  what_it_buys: string
  honest_cost_and_risks: string
  feasibility_verdict: RouteFeasibility
  first_condition: string
}

export interface StrategySpace {
  status: StrategySpaceStatus
  hard_constraints_summary: string[]
  routes: StrategyRoute[]
  selected_route_id: RouteId | null
  user_route_note: string | null
}

export interface RoutesResponse {
  session_id: string
  stage: string
  strategy_space: StrategySpace
  cached: boolean
  llm: LlmRunInfo[]
}

export interface DossierResponse {
  session_id: string
  stage: string
  dossier: Dossier
  block: DossierBlock | null
  interaction: DossierInteraction | null
  cached: boolean
  llm: LlmRunInfo[]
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
  paradox_funnel?: ParadoxFunnel | null
  hypotheses_count?: HypothesesCount | null
  hypotheses_swarm?: SwarmHypothesis[]
  current_probe?: Probe | null
  probes_history?: ProbeStep[]
  diagnosis_summary?: DiagnosisSummary | null
  strategy_space?: StrategySpace | null
  dossier?: Dossier | null
  memory_consolidation?: MemoryConsolidation | null
  profile_mode?: ProfileMode
  events: SessionEvent[]
}

// Снимок состояния сессии: страхует калибровку на serverless, где между запросами
// может не быть общего диска (Vercel). Локально бэкенд просто читает файл сессии.
export interface SessionSnapshot {
  raw_query: string
  initial_extraction: InitialExtraction
  calibration_schema: CalibrationSchema
  llm: LlmRunInfo | null
  profile_mode?: ProfileMode
}

export interface CalibratePayload {
  selected_chips: Record<string, string[]>
  optional_answers: Record<string, string>
  skipped: boolean
  session_snapshot?: SessionSnapshot
}


/** ── Итерация 4: память, TTL и «Рентген профиля» ── */
export type ProfileMode = 'demo' | 'fresh'

export type MemoryLayer =
  | 'traits_and_cognitive'
  | 'life_nuances'
  | 'contradictions_and_defenses'
  | 'blind_spots'
  | 'assets_and_superpowers'
export type AssetCategory = 'skill' | 'traction' | 'resilience' | 'resource' | 'network'
export type LifeCategory = 'finance' | 'relationships' | 'health' | 'career' | 'obligations'
export type ImpactWeight = 'low' | 'medium' | 'high'
export type TraitSource = 'inferred' | 'user_edited'
export type ContradictionStatus = 'active' | 'resolved' | 'rejected_by_user'
export type BlindSpotStatus = 'latent' | 'testing' | 'confirmed' | 'rejected'
export type ChangeKind =
  | 'added'
  | 'reinforced'
  | 'weakened'
  | 'updated'
  | 'refreshed'
  | 'archived'
  | 'removed'
  | 'resolved'
  | 'confirmed'
  | 'rejected'

export interface Trait {
  id: string
  label: string
  confidence: number
  evidence_count: number
  source: TraitSource
  created_at: string | null
  last_updated: string | null
}

export interface LifeNuance {
  id: string
  category: LifeCategory
  fact: string
  impact_weight: ImpactWeight
  verified_by_user: boolean
  created_at: string | null
  last_updated: string | null
  expires_at: string | null
  is_expired: boolean
}

export interface Contradiction {
  id: string
  declared: string
  observed_pattern: string
  defense_mechanism: string
  resistance_level: number
  evidence_count: number
  status: ContradictionStatus
  last_updated: string | null
}

export interface BlindSpot {
  id: string
  domain: string
  hypothesis: string
  confidence: number
  status: BlindSpotStatus
  last_updated: string | null
}

export interface AssetAndSuperpower {
  id: string
  category: AssetCategory
  asset: string
  leverage_potential: string
  evidence: string
  confidence: number
  source: TraitSource
  created_at: string | null
  last_updated: string | null
}

export interface ProfileView {
  schema_version: string
  mode: ProfileMode
  user_id: string
  updated_at: string | null
  note: string | null
  traits_and_cognitive: Trait[]
  life_nuances: LifeNuance[]
  contradictions_and_defenses: Contradiction[]
  blind_spots: BlindSpot[]
  assets_and_superpowers: AssetAndSuperpower[]
}

export interface AppliedChange {
  layer: MemoryLayer
  op: string
  item_id: string
  kind: ChangeKind
  text: string
}

export interface MemoryConsolidation {
  status: 'applied' | 'cached' | 'failed'
  applied_diff: AppliedChange[]
  learnings_summary: string[]
  synced_interactions_count: number
  created_items: string[]
  timestamp: string
  note: string | null
}

export interface MemoryConsolidateResponse {
  session_id: string
  stage: string
  consolidation: MemoryConsolidation
  profile: ProfileView
  llm: LlmRunInfo[]
}

export interface NuanceCreatePayload {
  category: LifeCategory
  fact: string
  impact_weight: ImpactWeight
  ttl_days?: number | null
  expires_at?: string | null
}

export interface AssetCreatePayload {
  category: AssetCategory
  asset: string
  leverage_potential: string
  evidence: string
  confidence?: number
}

export interface ProfileItemPatchPayload {
  label?: string
  fact?: string
  hypothesis?: string
  domain?: string
  declared?: string
  observed_pattern?: string
  defense_mechanism?: string
  category?: LifeCategory
  asset_category?: AssetCategory
  asset?: string
  leverage_potential?: string
  evidence?: string
  impact_weight?: ImpactWeight
  confidence?: number
  resistance_level?: number
  status?: string
  expires_at?: string | null
  ttl_days?: number
  extend_ttl?: boolean
  verified_by_user?: boolean
}

export interface ProfileItemResponse {
  profile: ProfileView
  item_id: string | null
  layer: MemoryLayer | null
  message: string | null
}

export interface ProfileModeResponse {
  profile: ProfileView
  mode: ProfileMode
  message: string
}

export interface ProfileImportResponse {
  imported: boolean
  mode: ProfileMode
  message: string
  profile: ProfileView
}
