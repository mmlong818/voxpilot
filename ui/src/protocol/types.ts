/**
 * VoxPilot / Freefall client-brain wire protocol v1 types.
 * Strictly aligned with `protocol/freefall-protocol.v1.json`.
 */

export type SessionMode = "dry-run" | "background" | "drive" | "guide";

export type MouseSpeed = "deliberate" | "balanced" | "fast";

export type ModelSpeed = "default" | "fastest";

export type KeepFocusMode = "automatic" | "always" | "never";

export type LiveEngine = "auto" | "gpt-live-1.2" | "gpt-realtime-2.1";

export type LiveTransport = "auto" | "webrtc" | "websocket";

export type DockPosition = "left" | "center" | "right";

export interface SessionPreferences {
  mode: SessionMode;
  custom_instructions: string;
  mouse_speed: MouseSpeed;
  model_speed: ModelSpeed;
  keep_focus: KeepFocusMode;
  confirmations: boolean;
  allowed_app?: string;
  privacy_mask_passwords?: boolean;
  privacy_masked_apps?: string;
  smart_vad?: boolean;
  live_engine?: LiveEngine;
  live_transport?: LiveTransport;
  save_recordings?: boolean;
  target_display?: number;
}

export type CaptureScope = "screen" | "app";

export type SafetyOutcome = "allow" | "confirm" | "block";

export type TaskState = "active" | "queued" | "done" | "stopped";

export type NackScope = "user-input" | "escape" | "permission";

export interface DisplayInfo {
  id: number;
  width_pt: number;
  height_pt: number;
  scale: number;
  origin: [number, number];
}

export interface SessionCreateData {
  client?: string;
  displays?: DisplayInfo[];
  modes: SessionMode[];
  mode: SessionMode;
  input_backend?: string;
  target_app?: string | null;
  capabilities?: string[];
  drive_consent?: boolean;
  capture?: CaptureScope;
  confirmations?: boolean;
  custom_instructions?: string;
  mouse_speed?: MouseSpeed;
  model_speed?: ModelSpeed;
  keep_focus?: KeepFocusMode;
  allowed_app?: string;
  privacy_mask_passwords?: boolean;
  privacy_masked_apps?: string;
  smart_vad?: boolean;
  live_engine?: LiveEngine;
  live_transport?: LiveTransport;
  save_recordings?: boolean;
  target_display?: number;
}

export interface InputTextAppendData {
  text: string;
}

export interface CommandResultItem {
  cmd_id: string;
  ok: boolean;
  at?: number;
  error?: string | null;
  capture_to_ready_ms?: number | null;
  exec_ms?: number | null;
  observed?: Record<string, unknown>;
}

export interface CommandResultsData {
  results: CommandResultItem[];
}

export interface InputNackData {
  scope: NackScope;
  cmd_ids: string[];
  released: string[];
}

export interface TaskActionData {
  task_id: number | string;
}

export interface ConfirmReplyData {
  confirm_id: string;
  approved: boolean;
}

export interface ClientStateData {
  held: string[];
  frontmost_app?: string | null;
  pointer: { x: number; y: number };
  drive_consent?: boolean;
  ax_focus?: { role: string; title: string };
}

export interface FrameMetaData {
  seq: number;
  width?: number;
  height?: number;
  display?: number;
  scale?: number;
  changed_rect?: number[];
  region?: [number, number, number, number];
  windows?: number;
}

export interface LiveStartData {
  provider?: string | null;
}

export interface SessionCreatedData {
  session: string;
  brain: string;
  provider?: string | null;
  decider?: string | null;
  preferences?: SessionPreferences;
}

export interface LabelUpdatedData {
  label: string;
  detail?: string;
}

export interface WireCommand {
  cmd_id: string;
  line: string;
  seq?: number;
  frame_seq?: number;
  frame_w?: number;
  frame_h?: number;
  mode?: SessionMode;
  mouse_speed?: MouseSpeed;
  capture_to_ready_ms?: number | null;
  target?: {
    x: number;
    y: number;
    display?: number;
  };
  element?: { table: string; n: number };
}

export interface CommandsData {
  cmds: WireCommand[];
  turn?: string;
  frame_seq?: number;
}

export interface SafetyEventData {
  cmd_id: string;
  risk?: number | null;
  outcome?: SafetyOutcome;
  reason?: string | null;
}

export interface ConfirmRequestData {
  confirm_id: string;
  cmd_id?: string | null;
  summary: string;
  countdown_s: number;
}

export interface InkDrawData {
  shape: "circle" | "rect" | "arrow" | "line" | "text" | "polyline" | "backdrop" | "clear";
  params: Record<string, unknown>;
  color?: string;
  ttl_ms?: number;
}

export interface SayData {
  text: string;
}

export interface TaskUpdatedData {
  task_id: number | string;
  state: TaskState;
  title: string;
  notes?: string[] | string;
}

export interface ClockReportData {
  cmd_id: string;
  obs?: number | null;
  net?: number | null;
  inf?: number | null;
  line?: number | null;
  disp?: number | null;
  app?: number | null;
  fb?: number | null;
}

export interface ErrorData {
  code: string;
  message: string;
}

export interface LiveStateData {
  on: boolean;
  provider?: string | null;
  fps?: number | null;
  audio_rate?: number;
  error?: string;
  reconnecting?: boolean;
  retry_in_s?: number;
  attempt?: number;
}

export interface LiveTranscriptData {
  role: "user" | "agent";
  text: string;
  final?: boolean;
}

export interface LiveActivityData {
  who: "user" | "agent";
  active: boolean;
  interrupted?: boolean;
}

export interface RoutineItem {
  name: string;
  triggers: string[];
  steps: string[];
  created_at?: number;
  run_count?: number;
}

export interface RoutinesUpdatedData {
  routines: RoutineItem[];
  can_save_last?: boolean;
  last_title?: string;
}

export interface LearnedAppMemory {
  app: string;
  display_name: string;
  controls_count: number;
  worked_count: number;
  pitfalls_count: number;
  episodes_count: number;
  last_used_at?: number;
  top_controls?: string[];
  top_worked?: string[];
  top_pitfalls?: string[];
}

export interface FrequentTargetItem {
  name: string;
  kind: "app" | "site";
  target?: string;
  use_count: number;
  last_used_at?: number;
  aliases?: string[];
  common_actions?: string[];
}

export interface DisplayInventoryItem {
  display_id: number;
  device?: string;
  is_main: boolean;
  x: number;
  y: number;
  width_px: number;
  height_px: number;
  dpi_scale: number;
  aspect_label: string;
  is_4k?: boolean;
  is_ultrawide?: boolean;
  is_portrait?: boolean;
  capture_w: number;
  capture_h: number;
}

export interface MemorySnapshot {
  apps_count: number;
  bookmarks_count?: number;
  drives: string[];
  folders_count: number;
  display_count?: number;
  displays?: DisplayInventoryItem[];
  display_changes?: string[];
  refreshed_at?: number;
  auto_refresh_hours?: number;
  recent_added_apps?: string[];
  recent_removed_apps?: string[];
  changes_at?: number;
  frequent_apps?: FrequentTargetItem[];
  frequent_sites?: FrequentTargetItem[];
  learned_apps: LearnedAppMemory[];
}

export interface DemoStateData {
  recording: boolean;
  name?: string;
  steps_count: number;
  apps?: string[];
  preview_steps?: string[];
  saved_routine?: string;
}

export interface TaskProgressData {
  step: number;
  max_steps: number;
  summary: string;
  status: "running" | "recovering" | "done";
  strategy?: string;
}

export type ScheduleKind = "daily" | "interval" | "weekly" | "once";

export interface ScheduledJobItem {
  id: string;
  name: string;
  command: string;
  kind: ScheduleKind;
  time_hhmm: string;
  interval_min: number;
  weekday: number;
  enabled: boolean;
  next_run_at: number;
  last_run_at: number;
  last_status: string;
  last_note: string;
  run_count: number;
  schedule_label?: string;
  next_run_text?: string;
}

export interface ScheduleSaveData {
  id?: string;
  name?: string;
  command: string;
  kind: ScheduleKind;
  time_hhmm?: string;
  interval_min?: number;
  weekday?: number;
  delay_min?: number;
  enabled?: boolean;
}

export interface SchedulesUpdatedData {
  schedules: ScheduledJobItem[];
}

export interface WorkspaceTaskItem {
  id: string;
  title: string;
  status: string;
  summary: string;
  evidence?: string;
  steps_count: number;
  created_at: number;
  updated_at: number;
}

export interface WorkspaceFileItem {
  id: string;
  task_id: string;
  path: string;
  revision: number;
  byte_count: number;
  updated_at: number;
  preview: string;
  content?: string;
}

export interface WorkspaceRecordingItem {
  id: string;
  task_id: string;
  title: string;
  file_path: string;
  mp4_path?: string;
  frame_count: number;
  duration_s: number;
  created_at: number;
  exists?: boolean;
}

export interface WorkspaceSnapshot {
  encrypted: boolean;
  dpapi_backed?: boolean;
  recordings_dir?: string;
  tasks: WorkspaceTaskItem[];
  files: WorkspaceFileItem[];
  recordings: WorkspaceRecordingItem[];
}

export interface LiveWebRTCAnswerData {
  offer_id: string;
  ok: boolean;
  sdp?: string;
  model?: string;
  fallback_reason?: string;
  error?: string;
}

export interface LiveToolResultData {
  call_id: string;
  result: Record<string, unknown>;
}

export type ClientEvent =
  | { type: "session.create"; data: SessionCreateData }
  | { type: "session.preferences"; data: Partial<SessionPreferences> }
  | { type: "session.reset_memory"; data: Record<string, never> }
  | { type: "input.text.append"; data: InputTextAppendData }
  | { type: "input.audio.end"; data: Record<string, never> }
  | { type: "computer.command.results"; data: CommandResultsData }
  | { type: "computer.input.nack"; data: InputNackData }
  | { type: "task.activate"; data: TaskActionData }
  | { type: "task.dismiss"; data: TaskActionData }
  | { type: "task.finish"; data: TaskActionData }
  | { type: "confirm.reply"; data: ConfirmReplyData }
  | { type: "client.state"; data: ClientStateData }
  | { type: "media.frame.meta"; data: FrameMetaData }
  | { type: "live.start"; data: LiveStartData }
  | { type: "live.stop"; data: Record<string, never> }
  | { type: "live.webrtc.offer"; data: { offer_id: string; sdp: string; provider?: string | null; has_video?: boolean } }
  | { type: "live.tool.call"; data: { call_id: string; name: string; args?: Record<string, unknown> } }
  | { type: "routine.list"; data: Record<string, never> }
  | { type: "routine.save"; data: { name?: string; triggers?: string[]; steps?: string[]; from_last?: boolean } }
  | { type: "routine.delete"; data: { name: string } }
  | { type: "memory.get"; data: Record<string, never> }
  | { type: "memory.refresh"; data: Record<string, never> }
  | { type: "memory.forget"; data: { app?: string; all?: boolean } }
  | { type: "demo.start"; data: { name?: string } }
  | { type: "demo.stop"; data: { name?: string; save_routine?: boolean } }
  | { type: "demo.cancel"; data: Record<string, never> }
  | { type: "schedule.list"; data: Record<string, never> }
  | { type: "schedule.save"; data: ScheduleSaveData }
  | { type: "schedule.toggle"; data: { id: string; enabled?: boolean } }
  | { type: "schedule.delete"; data: { id: string } }
  | { type: "schedule.run_now"; data: { id: string } }
  | { type: "workspace.get"; data: Record<string, never> }
  | { type: "workspace.file.write"; data: { path: string; content: string; task_id?: string } }
  | { type: "workspace.file.delete"; data: { path: string } }
  | { type: "recording.delete"; data: { id: string } };

export interface BrainEnvelope<TType extends string = string, TData = Record<string, unknown>> {
  type: TType;
  id: string;
  session: string | null;
  ts: number;
  data: TData;
}

export type BrainEvent =
  | BrainEnvelope<"session.created", SessionCreatedData>
  | BrainEnvelope<"session.preferences.updated", SessionPreferences>
  | BrainEnvelope<"session.memory.reset", { ok: boolean }>
  | BrainEnvelope<"computer.label.updated", LabelUpdatedData>
  | BrainEnvelope<"computer.commands", CommandsData>
  | BrainEnvelope<"computer.command.results", CommandResultsData>
  | BrainEnvelope<"computer.safety.started", SafetyEventData>
  | BrainEnvelope<"computer.safety.finished", SafetyEventData>
  | BrainEnvelope<"confirm.request", ConfirmRequestData>
  | BrainEnvelope<"ink.draw", InkDrawData>
  | BrainEnvelope<"say", SayData>
  | BrainEnvelope<"task.updated", TaskUpdatedData>
  | BrainEnvelope<"clock.report", ClockReportData>
  | BrainEnvelope<"error", ErrorData>
  | BrainEnvelope<"live.state", LiveStateData>
  | BrainEnvelope<"live.transcript", LiveTranscriptData>
  | BrainEnvelope<"live.activity", LiveActivityData>
  | BrainEnvelope<"live.webrtc.answer", LiveWebRTCAnswerData>
  | BrainEnvelope<"live.tool.result", LiveToolResultData>
  | BrainEnvelope<"ax.query", { query_id: string; app?: string | null }>
  | BrainEnvelope<"routines.updated", RoutinesUpdatedData>
  | BrainEnvelope<"memory.updated", MemorySnapshot>
  | BrainEnvelope<"demo.state", DemoStateData>
  | BrainEnvelope<"task.progress", TaskProgressData>
  | BrainEnvelope<"schedules.updated", SchedulesUpdatedData>
  | BrainEnvelope<"workspace.updated", WorkspaceSnapshot>;

export const DEFAULT_BRAIN_URL = "ws://127.0.0.1:8765/v1/session";
