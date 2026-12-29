import {
  decodeMediaFrame,
  encodeMediaFrame,
  MEDIA_KIND_AUDIO_IN,
  MEDIA_KIND_SCREEN,
  type DecodedMediaFrame,
} from "./media";
import type {
  BrainEvent,
  ClientEvent,
  CommandResultItem,
  DisplayInfo,
  KeepFocusMode,
  LiveEngine,
  LiveTransport,
  ModelSpeed,
  MouseSpeed,
  NackScope,
  ScheduleSaveData,
  SessionMode,
  SessionPreferences,
} from "./types";

export interface SocketLike {
  readonly readyState: number;
  binaryType: string;
  onopen: ((ev: unknown) => void) | null;
  onclose: ((ev: { code?: number; reason?: string }) => void) | null;
  onerror: ((ev: unknown) => void) | null;
  onmessage: ((ev: { data: unknown }) => void) | null;
  send(data: string | ArrayBuffer | Uint8Array): void;
  close(code?: number, reason?: string): void;
}

export type SocketFactory = (url: string, protocols?: string[]) => SocketLike;

export const APP_SUBPROTOCOL = "voxpilot.v1";
export const AUTH_SUBPROTOCOL_PREFIX = "voxpilot-auth.";

export interface ClientCallbacks {
  onStatusChange?: (status: ConnectionStatus, detail?: string) => void;
  onEvent?: (event: BrainEvent) => void;
  onMedia?: (frame: DecodedMediaFrame) => void;
}

export type ConnectionStatus = "disconnected" | "connecting" | "connected" | "error";

export interface ConnectOptions {
  url: string;
  mode: SessionMode;
  token?: string;
  modes?: SessionMode[];
  driveConsent?: boolean;
  confirmations?: boolean;
  customInstructions?: string;
  mouseSpeed?: MouseSpeed;
  modelSpeed?: ModelSpeed;
  keepFocus?: KeepFocusMode;
  allowedApp?: string;
  privacyMaskPasswords?: boolean;
  privacyMaskedApps?: string;
  smartVad?: boolean;
  liveEngine?: LiveEngine;
  liveTransport?: LiveTransport;
  saveRecordings?: boolean;
  targetDisplay?: number;
  displays?: DisplayInfo[];
  clientName?: string;
}

const WS_OPEN = 1;

export function buildAuthProtocols(token?: string): string[] | undefined {
  const trimmed = token?.trim();
  if (!trimmed) return undefined;
  return [APP_SUBPROTOCOL, `${AUTH_SUBPROTOCOL_PREFIX}${trimmed}`];
}

export class VoxPilotClient {
  private ws: SocketLike | null = null;
  private readonly socketFactory: SocketFactory;
  private readonly callbacks: ClientCallbacks;
  private startedAtMs = Date.now();
  private mediaSeq = 0;
  private status: ConnectionStatus = "disconnected";

  constructor(callbacks: ClientCallbacks = {}, socketFactory?: SocketFactory) {
    this.callbacks = callbacks;
    this.socketFactory =
      socketFactory ??
      ((url: string, protocols?: string[]) =>
        (protocols ? new WebSocket(url, protocols) : new WebSocket(url)) as unknown as SocketLike);
  }

  get connectionStatus(): ConnectionStatus {
    return this.status;
  }

  private setStatus(next: ConnectionStatus, detail?: string): void {
    this.status = next;
    this.callbacks.onStatusChange?.(next, detail);
  }

  private elapsedSec(): number {
    return Math.max(0, (Date.now() - this.startedAtMs) / 1000);
  }

  connect(opts: ConnectOptions): void {
    this.disconnect();
    this.startedAtMs = Date.now();
    this.mediaSeq = 0;
    this.setStatus("connecting", opts.url);

    let ws: SocketLike;
    try {
      const protocols = buildAuthProtocols(opts.token);
      ws = this.socketFactory(opts.url, protocols);
      ws.binaryType = "arraybuffer";
    } catch (err) {
      this.setStatus("error", err instanceof Error ? err.message : String(err));
      return;
    }

    this.ws = ws;

    ws.onopen = () => {
      if (this.ws !== ws) return;
      this.setStatus("connected", opts.url);
      const displays: DisplayInfo[] =
        opts.displays && opts.displays.length > 0
          ? opts.displays
          : [{ id: 1, width_pt: 1280, height_pt: 720, scale: 1, origin: [0, 0] }];
      this.send({
        type: "session.create",
        data: {
          client: opts.clientName ?? "VoxPilot/0.1",
          displays,
          modes: opts.modes ?? ["dry-run", "background", "drive", "guide"],
          mode: opts.mode,
          input_backend: opts.mode === "dry-run" ? "dry-run" : "sendinput",
          drive_consent: opts.driveConsent ?? opts.mode === "drive",
          capture: "screen",
          confirmations: opts.confirmations ?? true,
          custom_instructions: opts.customInstructions ?? "",
          mouse_speed: opts.mouseSpeed ?? "balanced",
          model_speed: opts.modelSpeed ?? "default",
          keep_focus: opts.keepFocus ?? "automatic",
          ...(opts.allowedApp ? { allowed_app: opts.allowedApp } : {}),
          privacy_mask_passwords: opts.privacyMaskPasswords ?? true,
          ...(opts.privacyMaskedApps ? { privacy_masked_apps: opts.privacyMaskedApps } : {}),
          smart_vad: opts.smartVad ?? true,
          live_engine: opts.liveEngine ?? "auto",
          live_transport: opts.liveTransport ?? "auto",
          save_recordings: opts.saveRecordings ?? true,
          target_display: typeof opts.targetDisplay === "number" ? opts.targetDisplay : 0,
          capabilities: ["voice.out"],
        },
      });
    };

    ws.onmessage = (ev) => {
      if (this.ws !== ws) return;
      const raw = ev.data;
      if (typeof raw === "string") {
        try {
          const parsed = JSON.parse(raw) as BrainEvent;
          if (parsed && typeof parsed.type === "string") {
            this.callbacks.onEvent?.(parsed);
          }
        } catch {
          // Ignore malformed text frames rather than crashing the UI loop.
        }
        return;
      }
      if (raw instanceof ArrayBuffer || raw instanceof Uint8Array) {
        try {
          this.callbacks.onMedia?.(decodeMediaFrame(raw));
        } catch {
          // Ignore truncated media packets.
        }
      }
    };

    ws.onerror = () => {
      if (this.ws !== ws) return;
      this.setStatus("error", "WebSocket 连接失败，请确认 voxpilot serve 已启动");
    };

    ws.onclose = (ev) => {
      if (this.ws !== ws) return;
      this.ws = null;
      if (this.status !== "error") {
        this.setStatus("disconnected", ev?.reason || undefined);
      }
    };
  }

  disconnect(): void {
    const prev = this.ws;
    this.ws = null;
    if (prev) {
      prev.onopen = null;
      prev.onclose = null;
      prev.onerror = null;
      prev.onmessage = null;
      try {
        prev.close(1000, "client disconnect");
      } catch {
        // Ignore close errors on already-closed sockets.
      }
    }
    if (this.status !== "disconnected") {
      this.setStatus("disconnected");
    }
  }

  send(event: ClientEvent): boolean {
    if (!this.ws || this.ws.readyState !== WS_OPEN) {
      return false;
    }
    this.ws.send(JSON.stringify(event));
    return true;
  }

  sendText(text: string): boolean {
    const trimmed = text.trim();
    if (!trimmed) return false;
    return this.send({ type: "input.text.append", data: { text: trimmed } });
  }

  updatePreferences(prefs: Partial<SessionPreferences>): boolean {
    return this.send({ type: "session.preferences", data: prefs });
  }

  resetMemory(): boolean {
    return this.send({ type: "session.reset_memory", data: {} });
  }

  sendScreenFrame(jpeg: Uint8Array, width: number, height: number, displayId = 1): number | null {
    if (!this.ws || this.ws.readyState !== WS_OPEN) return null;
    const seq = ++this.mediaSeq;
    const frame = encodeMediaFrame(MEDIA_KIND_SCREEN, this.elapsedSec(), seq, jpeg);
    this.ws.send(frame);
    this.send({
      type: "media.frame.meta",
      data: { seq, width, height, display: displayId, scale: 1 },
    });
    return seq;
  }

  sendAudioChunk(pcm16: Uint8Array): boolean {
    if (!this.ws || this.ws.readyState !== WS_OPEN || pcm16.byteLength === 0) return false;
    const seq = ++this.mediaSeq;
    this.ws.send(encodeMediaFrame(MEDIA_KIND_AUDIO_IN, this.elapsedSec(), seq, pcm16));
    return true;
  }

  endAudio(): boolean {
    return this.send({ type: "input.audio.end", data: {} });
  }

  startLive(provider?: string): boolean {
    return this.send({ type: "live.start", data: provider ? { provider } : {} });
  }

  stopLive(): boolean {
    return this.send({ type: "live.stop", data: {} });
  }

  ackCommands(results: CommandResultItem[]): boolean {
    return this.send({ type: "computer.command.results", data: { results } });
  }

  replyConfirm(confirmId: string, approved: boolean): boolean {
    return this.send({
      type: "confirm.reply",
      data: { confirm_id: confirmId, approved },
    });
  }

  sendEmergencyStop(scope: NackScope = "escape", cmdIds: string[] = []): boolean {
    return this.send({
      type: "computer.input.nack",
      data: { scope, cmd_ids: cmdIds, released: [] },
    });
  }

  taskAction(kind: "task.activate" | "task.dismiss" | "task.finish", taskId: number | string): boolean {
    return this.send({ type: kind, data: { task_id: taskId } });
  }

  listRoutines(): boolean {
    return this.send({ type: "routine.list", data: {} });
  }

  saveLastAsRoutine(name?: string): boolean {
    return this.send({ type: "routine.save", data: { from_last: true, ...(name ? { name } : {}) } });
  }

  deleteRoutine(name: string): boolean {
    return this.send({ type: "routine.delete", data: { name } });
  }

  getMemory(): boolean {
    return this.send({ type: "memory.get", data: {} });
  }

  refreshMemory(): boolean {
    return this.send({ type: "memory.refresh", data: {} });
  }

  forgetMemory(app?: string, clearAll = false): boolean {
    return this.send({
      type: "memory.forget",
      data: clearAll ? { all: true } : app ? { app } : {},
    });
  }

  startDemo(name?: string): boolean {
    return this.send({ type: "demo.start", data: name ? { name } : {} });
  }

  stopDemo(name?: string, saveRoutine = true): boolean {
    return this.send({
      type: "demo.stop",
      data: { save_routine: saveRoutine, ...(name ? { name } : {}) },
    });
  }

  cancelDemo(): boolean {
    return this.send({ type: "demo.cancel", data: {} });
  }

  listSchedules(): boolean {
    return this.send({ type: "schedule.list", data: {} });
  }

  saveSchedule(data: ScheduleSaveData): boolean {
    return this.send({ type: "schedule.save", data });
  }

  toggleSchedule(id: string, enabled?: boolean): boolean {
    return this.send({
      type: "schedule.toggle",
      data: typeof enabled === "boolean" ? { id, enabled } : { id },
    });
  }

  deleteSchedule(id: string): boolean {
    return this.send({ type: "schedule.delete", data: { id } });
  }

  runScheduleNow(id: string): boolean {
    return this.send({ type: "schedule.run_now", data: { id } });
  }

  getWorkspace(): boolean {
    return this.send({ type: "workspace.get", data: {} });
  }

  writeWorkspaceFile(path: string, content: string, taskId?: string): boolean {
    return this.send({
      type: "workspace.file.write",
      data: { path, content, ...(taskId ? { task_id: taskId } : {}) },
    });
  }

  deleteWorkspaceFile(path: string): boolean {
    return this.send({ type: "workspace.file.delete", data: { path } });
  }

  deleteRecording(id: string): boolean {
    return this.send({ type: "recording.delete", data: { id } });
  }

  sendWebRTCOffer(offerId: string, sdp: string, provider?: string, hasVideo = false): boolean {
    return this.send({
      type: "live.webrtc.offer",
      data: {
        offer_id: offerId,
        sdp,
        ...(provider ? { provider } : {}),
        has_video: hasVideo,
      },
    });
  }

  sendLiveToolCall(callId: string, name: string, args: Record<string, unknown> = {}): boolean {
    return this.send({
      type: "live.tool.call",
      data: { call_id: callId, name, args },
    });
  }
}
