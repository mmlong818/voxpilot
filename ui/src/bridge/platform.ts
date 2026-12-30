/**
 * Cross-platform runtime bridge:
 *   - Inside Tauri v2 Desktop / Mobile: invokes native Rust commands
 *     (local Brain process lifecycle, Windows Credential Manager vault, compact capsule window).
 *   - Inside a plain Web browser / Mobile PWA: degrades cleanly to WebSocket-only mode.
 */

import type {
  DockPosition,
  InkDrawData,
  KeepFocusMode,
  LiveEngine,
  LiveTransport,
  ModelSpeed,
  MouseSpeed,
} from "../protocol/types";

export type PlatformKind = "desktop-tauri" | "web" | "mobile-web";

export interface RuntimeInfo {
  platform: PlatformKind;
  os: string;
  appVersion: string;
  supportsNativeBrain: boolean;
  supportsNativeAgent: boolean;
  supportsCredentialVault: boolean;
  supportsCompactWindow: boolean;
  supportsOverlayWindow: boolean;
  isElevated?: boolean;
}

export interface OverlaySyncPayload {
  inkShapes: InkDrawData[];
  cursor: { x: number; y: number } | null;
  mouseSpeed: MouseSpeed;
  reply: string | null;
  viewWidth?: number;
  viewHeight?: number;
}

export type ReplyBubbleStyle = "glass" | "dark" | "accent";
export type ReplyBubbleSize = "normal" | "large";

export const REPLY_OPACITY_STEPS = [30, 40, 50, 60, 70, 80, 90, 100] as const;

export function normalizeReplyOpacity(value: unknown, fallback = 80): number {
  const num = typeof value === "number" ? value : Number(value);
  if (!Number.isFinite(num)) return fallback;
  const clamped = Math.max(30, Math.min(100, num));
  return Math.round(clamped / 10) * 10;
}

export interface StoredSkydivePrefs {
  customInstructions: string;
  modelSpeed: ModelSpeed;
  mouseSpeed: MouseSpeed;
  keepFocus: KeepFocusMode;
  dockPosition: DockPosition;
  replyStyle: ReplyBubbleStyle;
  replySize: ReplyBubbleSize;
  replyOpacity: number;
  captureShield: boolean;
  allowedApp: string;
  privacyMaskPasswords: boolean;
  privacyMaskedApps: string;
  smartVad: boolean;
  liveEngine: LiveEngine;
  liveTransport: LiveTransport;
  saveRecordings: boolean;
  targetDisplay: number;
}

export interface NativeAgentStatus {
  running: boolean;
  mode: string;
  privateApp: string | null;
  pid: number | null;
  backend: string;
  lastError: string | null;
}

export interface BrainProcessStatus {
  running: boolean;
  port: number;
  url: string;
  provider: string;
  pid: number | null;
  lastError: string | null;
}

export interface SavedKeyStatus {
  vendor: string;
  envVar: string;
  saved: boolean;
}

interface TauriInternals {
  invoke<T>(cmd: string, args?: Record<string, unknown>): Promise<T>;
}

const PREFS_STORAGE_KEY = "voxpilot.skydive.prefs.v1";
const ONBOARDING_STORAGE_KEY = "voxpilot.skydive.onboarding.v1";
const TIMELINE_STORAGE_KEY = "voxpilot.skydive.timeline.v1";

export function loadStoredTimeline<T>(): T[] {
  if (typeof window === "undefined" || !window.localStorage) return [];
  try {
    const raw = window.localStorage.getItem(TIMELINE_STORAGE_KEY);
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    return Array.isArray(parsed) ? (parsed as T[]).slice(-60) : [];
  } catch {
    return [];
  }
}

export function saveStoredTimeline<T>(items: T[]): void {
  if (typeof window === "undefined" || !window.localStorage) return;
  try {
    window.localStorage.setItem(TIMELINE_STORAGE_KEY, JSON.stringify(items.slice(-60)));
  } catch {
    // Non-fatal in private browsing contexts.
  }
}

export function hasCompletedOnboarding(): boolean {
  if (typeof window === "undefined" || !window.localStorage) {
    return true;
  }
  try {
    return window.localStorage.getItem(ONBOARDING_STORAGE_KEY) === "done";
  } catch {
    return true;
  }
}

export function setOnboardingCompleted(done: boolean): void {
  if (typeof window === "undefined" || !window.localStorage) return;
  try {
    if (done) {
      window.localStorage.setItem(ONBOARDING_STORAGE_KEY, "done");
    } else {
      window.localStorage.removeItem(ONBOARDING_STORAGE_KEY);
    }
  } catch {
    // Non-fatal in restricted storage environments.
  }
}

export const DEFAULT_SKYDIVE_PREFS: StoredSkydivePrefs = {
  customInstructions: "",
  modelSpeed: "default",
  mouseSpeed: "balanced",
  keepFocus: "automatic",
  dockPosition: "center",
  replyStyle: "glass",
  replySize: "normal",
  replyOpacity: 80,
  captureShield: true,
  allowedApp: "",
  privacyMaskPasswords: true,
  privacyMaskedApps: "",
  smartVad: true,
  liveEngine: "auto",
  liveTransport: "auto",
  saveRecordings: true,
  targetDisplay: 0,
};

export function loadStoredPrefs(): StoredSkydivePrefs {
  if (typeof window === "undefined" || !window.localStorage) {
    return { ...DEFAULT_SKYDIVE_PREFS };
  }
  try {
    const raw = window.localStorage.getItem(PREFS_STORAGE_KEY);
    if (!raw) return { ...DEFAULT_SKYDIVE_PREFS };
    const parsed = JSON.parse(raw) as Partial<StoredSkydivePrefs>;
    const rawDisp = typeof parsed.targetDisplay === "number" ? Math.trunc(parsed.targetDisplay) : 0;
    return {
      customInstructions:
        typeof parsed.customInstructions === "string" ? parsed.customInstructions : "",
      modelSpeed: parsed.modelSpeed === "fastest" ? "fastest" : "default",
      mouseSpeed:
        parsed.mouseSpeed === "deliberate" || parsed.mouseSpeed === "fast"
          ? parsed.mouseSpeed
          : "balanced",
      keepFocus:
        parsed.keepFocus === "always" || parsed.keepFocus === "never"
          ? parsed.keepFocus
          : "automatic",
      dockPosition:
        parsed.dockPosition === "left" || parsed.dockPosition === "right"
          ? parsed.dockPosition
          : "center",
      replyStyle:
        parsed.replyStyle === "dark" || parsed.replyStyle === "accent" ? parsed.replyStyle : "glass",
      replySize: parsed.replySize === "large" ? "large" : "normal",
      replyOpacity: normalizeReplyOpacity(parsed.replyOpacity, 80),
      captureShield: typeof parsed.captureShield === "boolean" ? parsed.captureShield : true,
      allowedApp: typeof parsed.allowedApp === "string" ? parsed.allowedApp.trim().slice(0, 120) : "",
      privacyMaskPasswords:
        typeof parsed.privacyMaskPasswords === "boolean" ? parsed.privacyMaskPasswords : true,
      privacyMaskedApps:
        typeof parsed.privacyMaskedApps === "string" ? parsed.privacyMaskedApps.trim().slice(0, 400) : "",
      smartVad: typeof parsed.smartVad === "boolean" ? parsed.smartVad : true,
      liveEngine:
        parsed.liveEngine === "gpt-live-1.2" || parsed.liveEngine === "gpt-realtime-2.1"
          ? parsed.liveEngine
          : "auto",
      liveTransport:
        parsed.liveTransport === "webrtc" || parsed.liveTransport === "websocket"
          ? parsed.liveTransport
          : "auto",
      saveRecordings: typeof parsed.saveRecordings === "boolean" ? parsed.saveRecordings : true,
      targetDisplay: rawDisp >= 0 && rawDisp <= 16 ? rawDisp : 0,
    };
  } catch {
    return { ...DEFAULT_SKYDIVE_PREFS };
  }
}

export function saveStoredPrefs(prefs: StoredSkydivePrefs): void {
  if (typeof window === "undefined" || !window.localStorage) return;
  try {
    window.localStorage.setItem(PREFS_STORAGE_KEY, JSON.stringify(prefs));
  } catch {
    // Non-fatal in private browsing contexts.
  }
}

function getTauri(): TauriInternals | null {
  if (typeof window === "undefined") return null;
  const w = window as unknown as { __TAURI_INTERNALS__?: TauriInternals };
  return w.__TAURI_INTERNALS__ && typeof w.__TAURI_INTERNALS__.invoke === "function"
    ? w.__TAURI_INTERNALS__
    : null;
}

export function detectPlatform(): PlatformKind {
  if (getTauri()) return "desktop-tauri";
  if (typeof navigator !== "undefined" && /Android|iPhone|iPad|iPod/i.test(navigator.userAgent)) {
    return "mobile-web";
  }
  return "web";
}

export const SUPPORTED_VENDORS: ReadonlyArray<{ vendor: string; label: string; envVar: string }> = [
  { vendor: "openai", label: "OpenAI (官方 GPT · 音视频看屏推荐)", envVar: "OPENAI_API_KEY" },
  { vendor: "gemini", label: "Google Gemini", envVar: "GEMINI_API_KEY" },
  { vendor: "anthropic", label: "Anthropic Claude", envVar: "ANTHROPIC_API_KEY" },
  { vendor: "openrouter", label: "OpenRouter", envVar: "OPENROUTER_API_KEY" },
];

export async function getRuntimeInfo(): Promise<RuntimeInfo> {
  const tauri = getTauri();
  if (tauri) {
    try {
      const info = await tauri.invoke<RuntimeInfo>("get_runtime_info");
      return {
        ...info,
        supportsOverlayWindow: info.supportsOverlayWindow ?? true,
        isElevated: info.isElevated ?? false,
      };
    } catch {
      // Fallback if running in a Tauri preview without backend handler.
    }
  }
  const kind = detectPlatform();
  return {
    platform: kind,
    os: typeof navigator !== "undefined" ? navigator.platform || "web" : "web",
    appVersion: "0.3.35",
    supportsNativeBrain: false,
    supportsNativeAgent: false,
    supportsCredentialVault: false,
    supportsCompactWindow: false,
    supportsOverlayWindow: false,
    isElevated: false,
  };
}

export interface AppNoteEntry {
  app: string;
  lines: string[];
}

export interface UpdateCheckResult {
  currentVersion: string;
  latestVersion: string;
  updateAvailable: boolean;
  updateMode: "delta" | "full" | "none";
  hasToken: boolean;
  needsToken: boolean;
  releaseName: string;
  releaseNotes: string;
  publishedAt: string | null;
  htmlUrl: string;
  assetName: string | null;
  assetApiUrl: string | null;
  assetSize: number;
  assetSha256: string | null;
  deltaAssetName: string | null;
  deltaAssetApiUrl: string | null;
  deltaAssetSize: number;
  deltaAssetSha256: string | null;
  message: string;
}

export interface UpdateDownloadProgress {
  downloaded: number;
  total: number;
  percent: number;
  stage: string;
}

export async function getBrainStatus(): Promise<BrainProcessStatus | null> {
  const tauri = getTauri();
  if (!tauri) return null;
  return tauri.invoke<BrainProcessStatus>("brain_status");
}

export async function startLocalBrain(provider?: string): Promise<BrainProcessStatus | null> {
  const tauri = getTauri();
  if (!tauri) return null;
  return tauri.invoke<BrainProcessStatus>("start_brain", { provider: provider || null });
}

export async function stopLocalBrain(): Promise<BrainProcessStatus | null> {
  const tauri = getTauri();
  if (!tauri) return null;
  return tauri.invoke<BrainProcessStatus>("stop_brain");
}

export async function getNativeAgentStatus(): Promise<NativeAgentStatus | null> {
  const tauri = getTauri();
  if (!tauri) return null;
  return tauri.invoke<NativeAgentStatus>("native_agent_status");
}

export async function startNativeAgent(
  mode: "dry-run" | "background",
  privateApp?: string,
): Promise<NativeAgentStatus | null> {
  const tauri = getTauri();
  if (!tauri) return null;
  return tauri.invoke<NativeAgentStatus>("start_native_agent", {
    mode,
    privateApp: privateApp?.trim() || null,
  });
}

export async function stopNativeAgent(): Promise<NativeAgentStatus | null> {
  const tauri = getTauri();
  if (!tauri) return null;
  return tauri.invoke<NativeAgentStatus>("stop_native_agent");
}

export async function listSavedKeys(): Promise<SavedKeyStatus[]> {
  const tauri = getTauri();
  if (!tauri) {
    return SUPPORTED_VENDORS.map((v) => ({ vendor: v.vendor, envVar: v.envVar, saved: false }));
  }
  return tauri.invoke<SavedKeyStatus[]>("list_saved_keys");
}

export async function saveApiKey(vendor: string, secret: string): Promise<SavedKeyStatus[]> {
  const tauri = getTauri();
  if (!tauri) {
    throw new Error("当前为网页端模式，API Key 仅在桌面端凭据库或本地环境变量中保存");
  }
  return tauri.invoke<SavedKeyStatus[]>("save_api_key", { vendor, secret });
}

export async function deleteApiKey(vendor: string): Promise<SavedKeyStatus[]> {
  const tauri = getTauri();
  if (!tauri) {
    throw new Error("当前为网页端模式，无法操作本地凭据库");
  }
  return tauri.invoke<SavedKeyStatus[]>("delete_api_key", { vendor });
}

export async function listAppNotes(): Promise<AppNoteEntry[]> {
  const tauri = getTauri();
  if (!tauri) return [];
  try {
    return await tauri.invoke<AppNoteEntry[]>("list_app_notes");
  } catch {
    return [];
  }
}

export async function addAppNote(app: string, line: string): Promise<AppNoteEntry[]> {
  const tauri = getTauri();
  if (!tauri) {
    throw new Error("分软件规则仅在桌面客户端可用");
  }
  return tauri.invoke<AppNoteEntry[]>("add_app_note", { app, line });
}

export async function removeAppNote(app: string): Promise<AppNoteEntry[]> {
  const tauri = getTauri();
  if (!tauri) return [];
  return tauri.invoke<AppNoteEntry[]>("remove_app_note", { app });
}

export async function openReleasesPage(): Promise<void> {
  const tauri = getTauri();
  if (tauri) {
    await tauri.invoke<void>("open_releases_page");
    return;
  }
  if (typeof window !== "undefined") {
    window.open("https://github.com/mmlong818/voxpilot/releases", "_blank", "noopener,noreferrer");
  }
}

export async function openTokenCreatePage(): Promise<void> {
  const tauri = getTauri();
  if (tauri) {
    await tauri.invoke<void>("open_token_create_page");
    return;
  }
  if (typeof window !== "undefined") {
    window.open(
      "https://github.com/settings/personal-access-tokens/new",
      "_blank",
      "noopener,noreferrer",
    );
  }
}

export async function hasUpdateToken(): Promise<boolean> {
  const tauri = getTauri();
  if (!tauri) return false;
  try {
    return await tauri.invoke<boolean>("has_update_token");
  } catch {
    return false;
  }
}

export async function saveUpdateToken(token: string): Promise<boolean> {
  const tauri = getTauri();
  if (!tauri) {
    throw new Error("自动更新凭证仅在桌面客户端可用");
  }
  return tauri.invoke<boolean>("save_update_token", { token });
}

export async function deleteUpdateToken(): Promise<boolean> {
  const tauri = getTauri();
  if (!tauri) return false;
  return tauri.invoke<boolean>("delete_update_token");
}

export async function checkForUpdate(): Promise<UpdateCheckResult> {
  const tauri = getTauri();
  if (!tauri) {
    throw new Error("网页端无需更新，桌面客户端才支持一键自动更新");
  }
  return tauri.invoke<UpdateCheckResult>("check_for_update");
}

export async function downloadAndInstallUpdate(
  assetApiUrl: string,
  assetName: string,
  expectedSha256: string | null,
  isDelta = false,
): Promise<void> {
  const tauri = getTauri();
  if (!tauri) {
    throw new Error("仅桌面客户端支持一键下载并安装更新");
  }
  await tauri.invoke<void>("download_and_install_update", {
    assetApiUrl,
    assetName,
    expectedSha256,
    isDelta,
  });
}

export async function getUpdateProgress(): Promise<UpdateDownloadProgress | null> {
  const tauri = getTauri();
  if (!tauri) return null;
  try {
    return await tauri.invoke<UpdateDownloadProgress | null>("get_update_progress");
  } catch {
    return null;
  }
}

export async function setCompactWindow(compact: boolean): Promise<void> {
  const tauri = getTauri();
  if (!tauri) return;
  try {
    await tauri.invoke<void>("set_compact_window", { compact });
  } catch {
    // Non-fatal on web or unsupported window managers.
  }
}

export interface DockHitRect {
  x: number;
  y: number;
  width: number;
  height: number;
}

export interface DockPassThroughConfig {
  expanded: boolean;
  forcePassThrough: boolean;
  rects: DockHitRect[];
}

export async function setDockPassThrough(config: DockPassThroughConfig): Promise<boolean> {
  const tauri = getTauri();
  if (!tauri) return false;
  try {
    return await tauri.invoke<boolean>("set_dock_pass_through", {
      expanded: config.expanded,
      forcePassThrough: config.forcePassThrough,
      rects: config.rects,
    });
  } catch {
    return false;
  }
}

export async function setDockHeight(height: number, width?: number): Promise<void> {
  const tauri = getTauri();
  if (!tauri) return;
  const targetH = Math.max(56, Math.min(420, Math.ceil(height)));
  const targetW =
    typeof width === "number" && Number.isFinite(width)
      ? Math.max(96, Math.min(560, Math.ceil(width)))
      : undefined;
  try {
    await tauri.invoke<void>("set_dock_height", {
      height: targetH,
      ...(targetW !== undefined ? { width: targetW } : {}),
    });
  } catch {
    // Fallback for older Tauri shells if set_dock_height is unavailable.
  }
}

export async function snapDockPosition(position: DockPosition): Promise<DockPosition> {
  const tauri = getTauri();
  if (!tauri) return position;
  try {
    const snapped = await tauri.invoke<DockPosition>("snap_dock_position", { position });
    return snapped;
  } catch {
    return position;
  }
}

export async function setCaptureShield(enabled: boolean): Promise<boolean> {
  const tauri = getTauri();
  if (!tauri) return enabled;
  try {
    return await tauri.invoke<boolean>("set_capture_shield", { enabled });
  } catch {
    return enabled;
  }
}

export interface CleanBrowserResult {
  browser: string;
  profileDir: string;
  cageApp: string;
}

export async function launchCleanBrowser(
  url?: string,
  preferred?: string,
): Promise<CleanBrowserResult> {
  const tauri = getTauri();
  if (!tauri) {
    throw new Error("仅桌面客户端支持拉起本地干净浏览器分身");
  }
  return tauri.invoke<CleanBrowserResult>("launch_clean_browser", {
    url: url || null,
    preferred: preferred || null,
  });
}

export async function resetCleanBrowserProfile(): Promise<boolean> {
  const tauri = getTauri();
  if (!tauri) {
    throw new Error("仅桌面客户端支持清空本地干净浏览器分身数据");
  }
  return tauri.invoke<boolean>("reset_clean_browser_profile");
}

export async function syncOverlayWindow(visible: boolean, payload: OverlaySyncPayload): Promise<void> {
  const tauri = getTauri();
  if (!tauri) return;
  try {
    await tauri.invoke<void>("sync_overlay", { visible, payload });
  } catch {
    // Non-fatal outside Tauri overlay window.
  }
}

export async function relaunchAsAdmin(): Promise<boolean> {
  const tauri = getTauri();
  if (!tauri) {
    throw new Error("仅 Windows 桌面客户端支持一键管理员权限重启");
  }
  return tauri.invoke<boolean>("relaunch_as_admin");
}

export async function openLocalPath(path: string): Promise<void> {
  const tauri = getTauri();
  if (!tauri) {
    throw new Error("仅桌面客户端支持打开本地录像文件夹或回放文件");
  }
  await tauri.invoke<void>("open_local_path", { path });
}
