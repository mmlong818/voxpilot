import type { ConnectionStatus } from "../protocol/client";
import type {
  BrainEvent,
  ClockReportData,
  ConfirmRequestData,
  DemoStateData,
  InkDrawData,
  MemorySnapshot,
  RoutineItem,
  SafetyOutcome,
  ScheduledJobItem,
  SessionMode,
  SessionPreferences,
  TaskProgressData,
  TaskUpdatedData,
  WorkspaceSnapshot,
} from "../protocol/types";

export interface TimelineEntry {
  id: string;
  ts: number;
  kind: "user" | "say" | "command" | "safety" | "error" | "system";
  title: string;
  detail?: string;
  cmdId?: string;
  verdict?: SafetyOutcome;
  clocks?: ClockReportData;
}

export interface TimedInkShape extends InkDrawData {
  _id?: string;
  _expiresAt?: number;
}

export interface SessionState {
  connection: ConnectionStatus;
  connectionDetail: string;
  sessionId: string | null;
  brainVersion: string | null;
  provider: string | null;
  decider: string | null;
  label: string;
  mode: SessionMode;
  liveOn: boolean;
  liveReconnecting: string | null;
  lastReply: string | null;
  preferences: SessionPreferences;
  timeline: TimelineEntry[];
  tasks: TaskUpdatedData[];
  routines: RoutineItem[];
  schedules: ScheduledJobItem[];
  canSaveLastRoutine: boolean;
  lastRoutineTitle: string;
  memorySnapshot: MemorySnapshot | null;
  workspaceSnapshot: WorkspaceSnapshot | null;
  elevatedRequired: string | null;
  demoState: DemoStateData | null;
  taskProgress: TaskProgressData | null;
  pendingConfirm: ConfirmRequestData | null;
  inkShapes: TimedInkShape[];
  lastTarget: { x: number; y: number } | null;
  overlayFrameSize: { width: number; height: number };
}

export type SessionAction =
  | { type: "connection"; status: ConnectionStatus; detail?: string }
  | { type: "mode"; mode: SessionMode }
  | { type: "preferences"; patch: Partial<SessionPreferences> }
  | { type: "user_sent"; text: string }
  | { type: "set_reply"; text: string | null }
  | { type: "brain_event"; event: BrainEvent }
  | { type: "clear_confirm" }
  | { type: "clear_elevated" }
  | { type: "clear_ink" }
  | { type: "prune_expired_ink"; now: number }
  | { type: "clear_cursor" }
  | { type: "clear_timeline" };

const MAX_TIMELINE = 120;
const DEFAULT_INK_TTL_MS = 2500;
const MAX_INK_TTL_MS = 15000;

export function createInitialState(
  mode: SessionMode = "dry-run",
  initialTimeline: TimelineEntry[] = [],
): SessionState {
  return {
    connection: "disconnected",
    connectionDetail: "",
    sessionId: null,
    brainVersion: null,
    provider: null,
    decider: null,
    label: "Idle",
    mode,
    liveOn: false,
    liveReconnecting: null,
    lastReply: null,
    preferences: {
      mode,
      custom_instructions: "",
      mouse_speed: "balanced",
      model_speed: "default",
      keep_focus: "automatic",
      confirmations: true,
      allowed_app: "",
      privacy_mask_passwords: true,
      privacy_masked_apps: "",
      smart_vad: true,
      live_engine: "auto",
      live_transport: "auto",
      save_recordings: true,
      target_display: 0,
    },
    timeline: initialTimeline.slice(-MAX_TIMELINE),
    tasks: [],
    routines: [],
    schedules: [],
    canSaveLastRoutine: false,
    lastRoutineTitle: "",
    memorySnapshot: null,
    workspaceSnapshot: null,
    elevatedRequired: null,
    demoState: null,
    taskProgress: null,
    pendingConfirm: null,
    inkShapes: [],
    lastTarget: null,
    overlayFrameSize: { width: 1600, height: 900 },
  };
}

function appendTimeline(list: TimelineEntry[], item: TimelineEntry): TimelineEntry[] {
  const next = [...list, item];
  return next.length > MAX_TIMELINE ? next.slice(next.length - MAX_TIMELINE) : next;
}

export function sessionReducer(state: SessionState, action: SessionAction): SessionState {
  switch (action.type) {
    case "connection":
      return {
        ...state,
        connection: action.status,
        connectionDetail: action.detail ?? "",
        label: action.status === "disconnected" ? "Idle" : state.label,
        liveOn: action.status === "disconnected" ? false : state.liveOn,
        liveReconnecting: action.status === "disconnected" ? null : state.liveReconnecting,
        elevatedRequired: action.status === "disconnected" ? null : state.elevatedRequired,
        demoState: action.status === "disconnected" ? null : state.demoState,
        taskProgress: action.status === "disconnected" ? null : state.taskProgress,
        pendingConfirm: action.status === "disconnected" ? null : state.pendingConfirm,
        inkShapes: action.status === "disconnected" ? [] : state.inkShapes,
        lastTarget: action.status === "disconnected" ? null : state.lastTarget,
      };

    case "mode":
      return {
        ...state,
        mode: action.mode,
        preferences: { ...state.preferences, mode: action.mode },
      };

    case "preferences": {
      const nextPrefs = { ...state.preferences, ...action.patch };
      let overlayFrameSize = state.overlayFrameSize;
      if (action.patch.target_display !== undefined && state.memorySnapshot?.displays?.length) {
        const picked =
          state.memorySnapshot.displays.find((d) => d.display_id === action.patch.target_display) ??
          state.memorySnapshot.displays.find((d) => d.is_main) ??
          state.memorySnapshot.displays[0];
        if (picked && picked.capture_w > 0 && picked.capture_h > 0) {
          overlayFrameSize = { width: picked.capture_w, height: picked.capture_h };
        }
      }
      return {
        ...state,
        mode: action.patch.mode ?? state.mode,
        preferences: nextPrefs,
        overlayFrameSize,
      };
    }

    case "set_reply":
      return { ...state, lastReply: action.text };

    case "user_sent":
      return {
        ...state,
        timeline: appendTimeline(state.timeline, {
          id: `usr_${Date.now()}_${Math.random().toString(36).slice(2, 6)}`,
          ts: Date.now() / 1000,
          kind: "user",
          title: action.text,
        }),
      };

    case "clear_confirm":
      return { ...state, pendingConfirm: null };

    case "clear_elevated":
      return { ...state, elevatedRequired: null };

    case "clear_ink":
      return { ...state, inkShapes: [], lastTarget: null };

    case "prune_expired_ink": {
      const kept = state.inkShapes.filter(
        (shape) => typeof shape._expiresAt !== "number" || shape._expiresAt > action.now,
      );
      return kept.length === state.inkShapes.length ? state : { ...state, inkShapes: kept };
    }

    case "clear_cursor":
      return state.lastTarget === null ? state : { ...state, lastTarget: null };

    case "clear_timeline":
      return { ...state, timeline: [], inkShapes: [], lastTarget: null, lastReply: null };

    case "brain_event": {
      const ev = action.event;
      switch (ev.type) {
        case "session.created":
          return {
            ...state,
            sessionId: ev.data.session,
            brainVersion: ev.data.brain,
            provider: ev.data.provider ?? null,
            decider: ev.data.decider ?? null,
            preferences: ev.data.preferences ?? state.preferences,
            timeline: appendTimeline(state.timeline, {
              id: ev.id,
              ts: ev.ts,
              kind: "system",
              title: `已连接 ${ev.data.brain}`,
              detail: [ev.data.provider, ev.data.decider].filter(Boolean).join(" · ") || undefined,
            }),
          };

        case "session.preferences.updated":
          return {
            ...state,
            mode: ev.data.mode,
            preferences: ev.data,
          };

        case "session.memory.reset":
          return {
            ...state,
            tasks: [],
            inkShapes: [],
            lastTarget: null,
            lastReply: "已重置 VoxPilot 会话记忆。",
            timeline: appendTimeline(state.timeline, {
              id: ev.id,
              ts: ev.ts,
              kind: "system",
              title: "会话记忆已重置",
            }),
          };

        case "computer.label.updated": {
          const idleNow =
            ev.data.label === "Idle" || ev.data.label === "Listening" || ev.data.label === "Paused";
          return {
            ...state,
            label: ev.data.label,
            taskProgress: idleNow ? null : state.taskProgress,
            lastTarget: idleNow ? null : state.lastTarget,
            inkShapes:
              idleNow && state.mode !== "guide"
                ? state.inkShapes.filter((s) => s.color !== "#4285ff")
                : state.inkShapes,
          };
        }

        case "say": {
          const isElev = ev.data.text.includes("管理员权限运行") || ev.data.text.includes("管理员身份运行");
          return {
            ...state,
            lastReply: ev.data.text,
            elevatedRequired: isElev ? ev.data.text : state.elevatedRequired,
            timeline: appendTimeline(state.timeline, {
              id: ev.id,
              ts: ev.ts,
              kind: "say",
              title: ev.data.text,
            }),
          };
        }

        case "computer.commands": {
          let timeline = state.timeline;
          let lastTarget = state.lastTarget;
          let overlayFrameSize = state.overlayFrameSize;
          for (const cmd of ev.data.cmds) {
            if (cmd.target) {
              lastTarget = { x: cmd.target.x, y: cmd.target.y };
            }
            if (
              typeof cmd.frame_w === "number" &&
              cmd.frame_w > 0 &&
              typeof cmd.frame_h === "number" &&
              cmd.frame_h > 0
            ) {
              overlayFrameSize = { width: cmd.frame_w, height: cmd.frame_h };
            }
            const readyPart =
              typeof cmd.capture_to_ready_ms === "number"
                ? `感知 ${cmd.capture_to_ready_ms >= 1000 ? `${(cmd.capture_to_ready_ms / 1000).toFixed(2)}s` : `${cmd.capture_to_ready_ms}ms`}`
                : null;
            const screenPart =
              typeof cmd.frame_w === "number" && typeof cmd.frame_h === "number"
                ? `${typeof cmd.target?.display === "number" ? `屏#${cmd.target.display} ` : ""}${cmd.frame_w}×${cmd.frame_h}`
                : null;
            const detail =
              [cmd.mode ? `mode=${cmd.mode}` : null, screenPart, readyPart].filter(Boolean).join(" · ") || undefined;
            timeline = appendTimeline(timeline, {
              id: `${ev.id}_${cmd.cmd_id}`,
              ts: ev.ts,
              kind: "command",
              cmdId: cmd.cmd_id,
              title: cmd.line,
              detail,
            });
          }
          return { ...state, timeline, lastTarget, overlayFrameSize };
        }

        case "computer.command.results": {
          const byId = new Map(ev.data.results.map((r) => [r.cmd_id, r]));
          const timeline = state.timeline.map((item) => {
            if (item.kind !== "command" || !item.cmdId) return item;
            const r = byId.get(item.cmdId);
            if (!r) return item;
            const parts: string[] = [];
            if (typeof r.capture_to_ready_ms === "number") {
              parts.push(
                `感知 ${r.capture_to_ready_ms >= 1000 ? `${(r.capture_to_ready_ms / 1000).toFixed(2)}s` : `${r.capture_to_ready_ms}ms`}`,
              );
            }
            if (typeof r.exec_ms === "number") {
              parts.push(`执行 ${r.exec_ms}ms`);
            }
            if (!r.ok && r.error) {
              parts.push(`拦截/失败: ${r.error}`);
            }
            return parts.length > 0 ? { ...item, detail: parts.join(" · ") } : item;
          });
          return { ...state, timeline };
        }

        case "computer.safety.finished": {
          const outcome = ev.data.outcome;
          const riskStr =
            typeof ev.data.risk === "number" ? `risk ${ev.data.risk.toFixed(2)}` : undefined;
          const detail = [riskStr, ev.data.reason ?? undefined].filter(Boolean).join(" · ") || undefined;
          return {
            ...state,
            lastReply:
              outcome === "block"
                ? `安全闸门已拦截：${ev.data.reason || "高风险操作"}`
                : state.lastReply,
            timeline: appendTimeline(state.timeline, {
              id: ev.id,
              ts: ev.ts,
              kind: "safety",
              cmdId: ev.data.cmd_id,
              verdict: outcome,
              title:
                outcome === "block"
                  ? "安全门控已拦截"
                  : outcome === "confirm"
                    ? "需要人工确认"
                    : "安全检查通过",
              detail,
            }),
          };
        }

        case "confirm.request":
          return {
            ...state,
            pendingConfirm: ev.data,
          };

        case "clock.report": {
          const idx = state.timeline.findIndex(
            (item) => item.kind === "command" && item.cmdId === ev.data.cmd_id,
          );
          if (idx === -1) return state;
          const next = state.timeline.slice();
          const c = ev.data;
          const thinkMs =
            typeof c.net === "number" || typeof c.inf === "number"
              ? Math.round((c.net ?? 0) + (c.inf ?? 0))
              : null;
          const dispMs = typeof c.disp === "number" ? Math.round(c.disp) : null;
          const parts: string[] = [];
          if (thinkMs !== null && thinkMs > 0) {
            parts.push(`思考 ${thinkMs >= 1000 ? `${(thinkMs / 1000).toFixed(2)}s` : `${thinkMs}ms`}`);
          }
          if (dispMs !== null) {
            parts.push(`执行 ${dispMs}ms`);
          }
          next[idx] = {
            ...next[idx],
            clocks: ev.data,
            detail: parts.length > 0 ? parts.join(" · ") : next[idx].detail,
          };
          return { ...state, timeline: next };
        }

        case "task.updated": {
          const idx = state.tasks.findIndex((t) => String(t.task_id) === String(ev.data.task_id));
          const tasks = state.tasks.slice();
          if (idx >= 0) {
            tasks[idx] = ev.data;
          } else {
            tasks.unshift(ev.data);
          }
          return { ...state, tasks: tasks.slice(0, 40) };
        }

        case "ink.draw": {
          if (ev.data.shape === "clear") {
            return { ...state, inkShapes: [], lastTarget: null };
          }
          let overlayFrameSize = state.overlayFrameSize;
          const fw = ev.data.params?.frame_w;
          const fh = ev.data.params?.frame_h;
          if (typeof fw === "number" && fw > 0 && typeof fh === "number" && fh > 0) {
            overlayFrameSize = { width: fw, height: fh };
          }
          const rawTtl = typeof ev.data.ttl_ms === "number" ? ev.data.ttl_ms : DEFAULT_INK_TTL_MS;
          const ttlMs = rawTtl > 0 ? Math.min(rawTtl, MAX_INK_TTL_MS) : DEFAULT_INK_TTL_MS;
          const timed: TimedInkShape = {
            ...ev.data,
            _id: ev.id,
            _expiresAt: Date.now() + ttlMs,
          };
          return { ...state, inkShapes: [...state.inkShapes.slice(-15), timed], overlayFrameSize };
        }

        case "live.state": {
          const isReconnecting = ev.data.reconnecting === true;
          const retryS = typeof ev.data.retry_in_s === "number" ? ev.data.retry_in_s : 2;
          const attemptPart =
            typeof ev.data.attempt === "number" ? `（第 ${ev.data.attempt} 次）` : "";
          const reconnectLabel = isReconnecting
            ? `断线自动重连中，${retryS}s 后重试${attemptPart}`
            : null;
          return {
            ...state,
            liveOn: ev.data.on,
            liveReconnecting: reconnectLabel,
            inkShapes: ev.data.on ? state.inkShapes : [],
            lastTarget: ev.data.on ? state.lastTarget : null,
            lastReply: ev.data.error
              ? ev.data.error
              : ev.data.on
                ? `已开启实时音视频看屏（${ev.data.provider || "GPT Realtime"}），直接说话即可控制电脑。`
                : state.lastReply,
            timeline: isReconnecting
              ? state.timeline
              : appendTimeline(state.timeline, {
                  id: ev.id,
                  ts: ev.ts,
                  kind: ev.data.error ? "error" : "system",
                  title: ev.data.error
                    ? ev.data.error
                    : ev.data.on
                      ? `已开启实时音视频模式 (${ev.data.provider || "Live"})`
                      : "已关闭实时音视频模式",
                }),
          };
        }

        case "live.transcript":
          return {
            ...state,
            lastReply: ev.data.role === "user" ? `听到：${ev.data.text}` : ev.data.text,
            timeline: ev.data.final
              ? appendTimeline(state.timeline, {
                  id: ev.id,
                  ts: ev.ts,
                  kind: ev.data.role === "user" ? "user" : "say",
                  title: ev.data.text,
                })
              : state.timeline,
          };

        case "routines.updated":
          return {
            ...state,
            routines: Array.isArray(ev.data.routines) ? ev.data.routines : [],
            canSaveLastRoutine: ev.data.can_save_last === true,
            lastRoutineTitle: typeof ev.data.last_title === "string" ? ev.data.last_title : "",
          };

        case "memory.updated": {
          let overlayFrameSize = state.overlayFrameSize;
          if (Array.isArray(ev.data.displays) && ev.data.displays.length > 0) {
            const targetId = state.preferences.target_display ?? 0;
            const picked =
              (targetId > 0 ? ev.data.displays.find((d) => d.display_id === targetId) : undefined) ??
              ev.data.displays.find((d) => d.is_main) ??
              ev.data.displays[0];
            if (picked && picked.capture_w > 0 && picked.capture_h > 0) {
              overlayFrameSize = { width: picked.capture_w, height: picked.capture_h };
            }
          }
          return {
            ...state,
            memorySnapshot: ev.data,
            overlayFrameSize,
          };
        }

        case "demo.state":
          return {
            ...state,
            demoState: ev.data,
          };

        case "task.progress":
          return {
            ...state,
            taskProgress: ev.data.status === "done" ? null : ev.data,
          };

        case "schedules.updated":
          return {
            ...state,
            schedules: Array.isArray(ev.data.schedules) ? ev.data.schedules : [],
          };

        case "workspace.updated":
          return {
            ...state,
            workspaceSnapshot: ev.data,
          };

        case "error": {
          const isElev =
            ev.data.message.includes("管理员权限") || ev.data.message.includes("elevated_window");
          return {
            ...state,
            lastReply: ev.data.message,
            elevatedRequired: isElev ? ev.data.message : state.elevatedRequired,
            timeline: appendTimeline(state.timeline, {
              id: ev.id,
              ts: ev.ts,
              kind: "error",
              title: ev.data.message,
              detail: ev.data.code,
            }),
          };
        }

        default:
          return state;
      }
    }
  }
}
