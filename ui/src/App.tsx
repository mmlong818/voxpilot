import React, { useCallback, useEffect, useReducer, useRef, useState } from "react";
import { parsePairingFromLocation } from "./bridge/pairing";
import {
  addAppNote,
  checkForUpdate,
  deleteApiKey,
  deleteUpdateToken,
  detectPlatform,
  downloadAndInstallUpdate,
  getBrainStatus,
  getNativeAgentStatus,
  getRuntimeInfo,
  getUpdateProgress,
  hasCompletedOnboarding,
  hasUpdateToken,
  launchCleanBrowser,
  listAppNotes,
  listSavedKeys,
  loadStoredPrefs,
  loadStoredTimeline,
  normalizeReplyOpacity,
  openLocalPath,
  openReleasesPage,
  openTokenCreatePage,
  relaunchAsAdmin,
  removeAppNote,
  resetCleanBrowserProfile,
  saveApiKey,
  saveStoredPrefs,
  saveStoredTimeline,
  saveUpdateToken,
  setCaptureShield,
  setCompactWindow,
  setDockHeight,
  setDockPassThrough,
  setOnboardingCompleted,
  snapDockPosition,
  startLocalBrain,
  startNativeAgent,
  stopLocalBrain,
  stopNativeAgent,
  syncOverlayWindow,
  type AppNoteEntry,
  type BrainProcessStatus,
  type DockHitRect,
  type NativeAgentStatus,
  type OverlaySyncPayload,
  type ReplyBubbleSize,
  type ReplyBubbleStyle,
  type RuntimeInfo,
  type SavedKeyStatus,
  type UpdateCheckResult,
  type UpdateDownloadProgress,
} from "./bridge/platform";
import { OverlayCanvas } from "./components/OverlayCanvas";
import { SkydiveDock } from "./components/SkydiveDock";
import { SkydiveOnboarding } from "./components/SkydiveOnboarding";
import { SkydiveSettings, type SettingsSection } from "./components/SkydiveSettings";
import { INSTANT_PRESETS } from "./data/instantPresets";
import { VoxPilotClient } from "./protocol/client";
import { float32ToPcm16_24k } from "./protocol/media";
import {
  DEFAULT_BRAIN_URL,
  type BrainEvent,
  type DockPosition,
  type SessionMode,
  type SessionPreferences,
} from "./protocol/types";
import { WebRTCLiveClient } from "./protocol/webrtcLive";
import { createInitialState, sessionReducer, type TimelineEntry } from "./state/sessionReducer";

async function createSyntheticJpeg(width = 640, height = 360): Promise<Uint8Array | null> {
  if (typeof document === "undefined") return null;
  const canvas = document.createElement("canvas");
  canvas.width = width;
  canvas.height = height;
  const ctx = canvas.getContext("2d");
  if (!ctx) return null;
  ctx.fillStyle = "#f5f5f4";
  ctx.fillRect(0, 0, width, height);
  ctx.fillStyle = "#111827";
  ctx.font = "600 20px sans-serif";
  ctx.fillText("VoxPilot Preview Frame", 36, 64);
  return new Promise((resolve) => {
    canvas.toBlob(
      async (blob) => {
        if (!blob) return resolve(null);
        resolve(new Uint8Array(await blob.arrayBuffer()));
      },
      "image/jpeg",
      0.7,
    );
  });
}

function readInitialPairing(): { brainUrl: string; token: string; isOverlayWindow: boolean } {
  if (typeof window === "undefined") {
    return { brainUrl: DEFAULT_BRAIN_URL, token: "", isOverlayWindow: false };
  }
  const params = new URLSearchParams(window.location.search);
  const isOverlayWindow = params.get("window") === "overlay";
  const parsed = parsePairingFromLocation(window.location.search, window.location.hash);
  if (parsed.token && window.history?.replaceState) {
    const clean = `${window.location.pathname}${window.location.search}`;
    window.history.replaceState(null, "", clean);
  }
  return {
    brainUrl: parsed.brainUrl ?? DEFAULT_BRAIN_URL,
    token: parsed.token ?? "",
    isOverlayWindow,
  };
}

const OVERLAY_CHANNEL_NAME = "voxpilot.overlay.sync";

const TransparentOverlayView: React.FC = () => {
  const [payload, setPayload] = useState<OverlaySyncPayload>({
    inkShapes: [],
    cursor: null,
    mouseSpeed: "balanced",
    reply: null,
  });

  useEffect(() => {
    document.documentElement.dataset.transparent = "true";
    const channel =
      typeof BroadcastChannel !== "undefined" ? new BroadcastChannel(OVERLAY_CHANNEL_NAME) : null;
    if (channel) {
      channel.onmessage = (ev) => {
        if (ev.data && typeof ev.data === "object") {
          setPayload(ev.data as OverlaySyncPayload);
        }
      };
    }
    return () => {
      channel?.close();
    };
  }, []);

  return (
    <OverlayCanvas
      fullscreen
      viewWidth={payload.viewWidth ?? 1600}
      viewHeight={payload.viewHeight ?? 900}
      inkShapes={payload.inkShapes}
      cursor={payload.cursor}
      mouseSpeed={payload.mouseSpeed}
    />
  );
};

export const App: React.FC = () => {
  const initialPairing = useRef(readInitialPairing()).current;
  if (initialPairing.isOverlayWindow) {
    return <TransparentOverlayView />;
  }

  const stored = useRef(loadStoredPrefs()).current;
  const initialMode: SessionMode = "drive";
  const [state, dispatch] = useReducer(sessionReducer, initialMode, (mode: SessionMode) => {
    const init = createInitialState(mode, loadStoredTimeline<TimelineEntry>());
    return {
      ...init,
      preferences: {
        ...init.preferences,
        custom_instructions: stored.customInstructions,
        model_speed: stored.modelSpeed,
        mouse_speed: stored.mouseSpeed,
        keep_focus: stored.keepFocus,
        allowed_app: stored.allowedApp,
        privacy_mask_passwords: stored.privacyMaskPasswords,
        privacy_masked_apps: stored.privacyMaskedApps,
        smart_vad: stored.smartVad,
        live_engine: stored.liveEngine,
        live_transport: stored.liveTransport,
        save_recordings: stored.saveRecordings,
        target_display: stored.targetDisplay,
      },
    };
  });

  const [brainUrl, setBrainUrl] = useState(initialPairing.brainUrl);
  const [remoteToken, setRemoteToken] = useState(initialPairing.token);
  const [theme, setTheme] = useState<"light" | "dark">("light");
  const [dockPosition, setDockPosition] = useState<DockPosition>(stored.dockPosition);
  const [replyStyle, setReplyStyle] = useState<ReplyBubbleStyle>(stored.replyStyle);
  const [replySize, setReplySize] = useState<ReplyBubbleSize>(stored.replySize);
  const [replyOpacity, setReplyOpacity] = useState<number>(stored.replyOpacity);
  const [captureShield, setCaptureShieldState] = useState<boolean>(stored.captureShield);
  const [onboardingOpen, setOnboardingOpen] = useState<boolean>(() => !hasCompletedOnboarding());
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [settingsSection, setSettingsSection] = useState<SettingsSection>("general");
  const [webInputText, setWebInputText] = useState<string>("");
  const [recording, setRecording] = useState(false);
  const [webrtcLiveOn, setWebrtcLiveOn] = useState(false);
  const [shareStream, setShareStream] = useState<MediaStream | null>(null);
  const [frameCount, setFrameCount] = useState(0);
  const [runtime, setRuntime] = useState<RuntimeInfo>({
    platform: "web",
    os: "web",
    appVersion: "0.3.36",
    supportsNativeBrain: false,
    supportsNativeAgent: false,
    supportsCredentialVault: false,
    supportsCompactWindow: false,
    supportsOverlayWindow: false,
    isElevated: false,
  });
  const [brainProcess, setBrainProcess] = useState<BrainProcessStatus | null>(null);
  const [nativeAgent, setNativeAgent] = useState<NativeAgentStatus | null>(null);
  const [savedKeys, setSavedKeys] = useState<SavedKeyStatus[]>([]);
  const [appNotes, setAppNotes] = useState<AppNoteEntry[]>([]);
  const [updateTokenSaved, setUpdateTokenSaved] = useState(false);
  const [updateInfo, setUpdateInfo] = useState<UpdateCheckResult | null>(null);
  const [checkingUpdate, setCheckingUpdate] = useState(false);
  const [installingUpdate, setInstallingUpdate] = useState(false);
  const [updateProgress, setUpdateProgress] = useState<UpdateDownloadProgress | null>(null);
  const [updateError, setUpdateError] = useState<string | null>(null);

  const clientRef = useRef<VoxPilotClient | null>(null);
  const videoRef = useRef<HTMLVideoElement | null>(null);
  const lastEscRef = useRef<number>(0);
  const shareTimerRef = useRef<number | null>(null);
  const audioCtxRef = useRef<AudioContext | null>(null);
  const micStreamRef = useRef<MediaStream | null>(null);
  const liveMicModeRef = useRef<boolean>(false);
  const webrtcClientRef = useRef<WebRTCLiveClient | null>(null);
  const webrtcOfferWaitersRef = useRef<
    Map<
      string,
      {
        resolve: (ans: { sdp: string; model: string; fallbackReason?: string }) => void;
        reject: (err: Error) => void;
      }
    >
  >(new Map());
  const liveToolWaitersRef = useRef<
    Map<
      string,
      {
        resolve: (res: Record<string, unknown>) => void;
        reject: (err: Error) => void;
      }
    >
  >(new Map());
  const speechRecRef = useRef<{ stop: () => void } | null>(null);
  const sendCommandRef = useRef<(text: string) => Promise<void>>(async () => {});
  const manualDisconnectRef = useRef<boolean>(false);
  const brainBootAttemptedRef = useRef<boolean>(false);
  const prefsRef = useRef<SessionPreferences>(state.preferences);
  prefsRef.current = state.preferences;

  useEffect(() => {
    document.documentElement.dataset.theme = theme;
  }, [theme]);

  useEffect(() => {
    saveStoredTimeline(state.timeline);
  }, [state.timeline]);

  useEffect(() => {
    let bgTimer: number | null = null;
    void getRuntimeInfo().then(async (info) => {
      setRuntime(info);
      if (info.platform === "desktop-tauri") {
        document.documentElement.dataset.transparent = "true";
        void setCaptureShield(stored.captureShield);
      }
      if (info.supportsNativeBrain) {
        try {
          const st = await getBrainStatus();
          setBrainProcess(st);
        } catch {
          // Non-fatal during initial boot.
        }
      }
      if (info.supportsNativeAgent) {
        void getNativeAgentStatus().then(setNativeAgent).catch(() => {});
      }
      void listSavedKeys().then(setSavedKeys).catch(() => {});
      void listAppNotes().then(setAppNotes).catch(() => {});
      if (info.supportsCredentialVault) {
        try {
          const saved = await hasUpdateToken();
          setUpdateTokenSaved(saved);
        } catch {
          // Non-fatal.
        }
        bgTimer = window.setTimeout(() => {
          void checkForUpdate()
            .then((res) => {
              setUpdateInfo(res);
              if (res.updateAvailable) {
                dispatch({
                  type: "set_reply",
                  text: `发现 VoxPilot 新版本 v${res.latestVersion}，右键右下角托盘图标 → 打开设置即可一键升级！`,
                });
              }
            })
            .catch(() => {});
        }, 3500);
      }
    });
    return () => {
      if (bgTimer !== null) window.clearTimeout(bgTimer);
    };
  }, []);

  const dockAnchorRef = useRef<HTMLDivElement | null>(null);
  const lastDockSizeRef = useRef<{ w: number; h: number }>({ w: 0, h: 0 });
  const lastPassThroughSigRef = useRef<string>("");

  const isDesktopTransparent = runtime.platform === "desktop-tauri";
  const lowerLabel = state.label.toLowerCase();
  const isAutoRunning =
    lowerLabel.includes("work") ||
    lowerLabel.includes("think") ||
    lowerLabel.includes("act") ||
    Boolean(state.taskProgress && state.taskProgress.status !== "done");
  // Keep transparent margins + translucent reply text box + progress bar 100% OS-level
  // click-through at ALL times, while keeping the tiny sculpted microphone orb (and Stop button)
  // ALWAYS clickable by the user — AI clicks targeting behind the dock pass through natively in Win32!
  const dockForcePassThrough = false;

  // Keep Tauri floating dock expanded for Onboarding / Settings, dynamically auto-fit bounds
  // in compact mode, and report exact interactive DOM rects so transparent margins + reply text
  // box are 100% OS-level click-through while the microphone orb itself stays reliably clickable.
  useEffect(() => {
    if (!runtime.supportsCompactWindow) return;
    const expanded = onboardingOpen || settingsOpen;
    if (expanded) {
      lastDockSizeRef.current = { w: 0, h: 0 };
      void setCompactWindow(false);
      const sig = "expanded:1";
      if (lastPassThroughSigRef.current !== sig) {
        lastPassThroughSigRef.current = sig;
        void setDockPassThrough({ expanded: true, forcePassThrough: false, rects: [] });
      }
      return;
    }

    const hasSubCard = Boolean(
      state.pendingConfirm ||
        state.demoState?.recording ||
        state.liveReconnecting ||
        (state.taskProgress && state.taskProgress.status !== "done") ||
        state.lastReply,
    );

    const syncPassThroughRects = (forcePush = false) => {
      const root = dockAnchorRef.current;
      const rects: DockHitRect[] = [];
      if (root) {
        const nodes = root.querySelectorAll<HTMLElement>('[data-vox-interactive="true"]');
        nodes.forEach((node) => {
          const r = node.getBoundingClientRect();
          if (r.width > 1 && r.height > 1) {
            rects.push({
              x: Math.round(r.left * 10) / 10,
              y: Math.round(r.top * 10) / 10,
              width: Math.round(r.width * 10) / 10,
              height: Math.round(r.height * 10) / 10,
            });
          }
        });
      }
      const sig = `rects:${JSON.stringify(rects)}`;
      if (forcePush || lastPassThroughSigRef.current !== sig) {
        lastPassThroughSigRef.current = sig;
        void setDockPassThrough({ expanded: false, forcePassThrough: false, rects });
      }
    };

    let postResizeTimer: number | null = null;
    let postResizeTimer2: number | null = null;
    const syncDockBounds = () => {
      const el = dockAnchorRef.current;
      const pill = el?.querySelector<HTMLElement>(".sd-pill.is-minimal");
      const targetW = hasSubCard
        ? state.pendingConfirm
          ? 520
          : 480
        : Math.max(100, Math.min(340, Math.ceil((pill?.getBoundingClientRect().width ?? 80) + 32)));
      const measuredH = el ? Math.ceil(el.getBoundingClientRect().height) + 20 : 68;
      const targetH = Math.max(64, Math.min(420, measuredH));
      const prev = lastDockSizeRef.current;
      if (Math.abs(targetW - prev.w) >= 4 || Math.abs(targetH - prev.h) >= 2) {
        lastDockSizeRef.current = { w: targetW, h: targetH };
        void setDockHeight(targetH, targetW).finally(() => {
          syncPassThroughRects(true);
          if (postResizeTimer !== null) window.clearTimeout(postResizeTimer);
          if (postResizeTimer2 !== null) window.clearTimeout(postResizeTimer2);
          postResizeTimer = window.setTimeout(() => syncPassThroughRects(true), 80);
          postResizeTimer2 = window.setTimeout(() => syncPassThroughRects(true), 220);
        });
      } else {
        syncPassThroughRects(false);
      }
    };

    const rafId = window.requestAnimationFrame(syncDockBounds);
    const settleTimer = window.setTimeout(syncDockBounds, 140);
    const onResize = () => syncPassThroughRects(true);
    window.addEventListener("resize", onResize);
    let ro: ResizeObserver | null = null;
    if (typeof ResizeObserver !== "undefined" && dockAnchorRef.current) {
      ro = new ResizeObserver(syncDockBounds);
      ro.observe(dockAnchorRef.current);
    }
    return () => {
      window.cancelAnimationFrame(rafId);
      window.clearTimeout(settleTimer);
      if (postResizeTimer !== null) window.clearTimeout(postResizeTimer);
      if (postResizeTimer2 !== null) window.clearTimeout(postResizeTimer2);
      window.removeEventListener("resize", onResize);
      ro?.disconnect();
    };
  }, [
    runtime.supportsCompactWindow,
    onboardingOpen,
    settingsOpen,
    recording,
    state.liveOn,
    webrtcLiveOn,
    state.label,
    state.mode,
    state.preferences.allowed_app,
    state.lastReply,
    state.elevatedRequired,
    state.taskProgress,
    state.liveReconnecting,
    state.demoState?.recording,
    state.pendingConfirm,
    dockForcePassThrough,
    dockPosition,
    replySize,
  ]);

  // Gently auto-dismiss old click-through reply text on desktop once idle so it never lingers forever.
  useEffect(() => {
    if (!isDesktopTransparent || !state.lastReply) return;
    if (isAutoRunning || recording || state.liveOn || webrtcLiveOn || state.elevatedRequired || state.pendingConfirm) {
      return;
    }
    const timer = window.setTimeout(() => {
      dispatch({ type: "set_reply", text: null });
    }, 14_000);
    return () => window.clearTimeout(timer);
  }, [
    isDesktopTransparent,
    state.lastReply,
    isAutoRunning,
    recording,
    state.liveOn,
    webrtcLiveOn,
    state.elevatedRequired,
    state.pendingConfirm,
  ]);

  // Auto-expire ink annotations (e.g. blue #4285ff find circles with ttl_ms=900) so nothing lingers on screen.
  useEffect(() => {
    if (state.inkShapes.length === 0) return;
    const now = Date.now();
    let nextExpiry = Number.POSITIVE_INFINITY;
    for (const shape of state.inkShapes) {
      if (typeof shape._expiresAt === "number" && shape._expiresAt < nextExpiry) {
        nextExpiry = shape._expiresAt;
      }
    }
    if (!Number.isFinite(nextExpiry)) return;
    const delay = Math.max(40, nextExpiry - now + 20);
    const timer = window.setTimeout(() => {
      dispatch({ type: "prune_expired_ink", now: Date.now() });
    }, delay);
    return () => window.clearTimeout(timer);
  }, [state.inkShapes]);

  // Auto-hide the AI cursor indicator shortly after the last coordinate action completes.
  useEffect(() => {
    if (!state.lastTarget) return;
    const timer = window.setTimeout(() => {
      dispatch({ type: "clear_cursor" });
    }, 1600);
    return () => window.clearTimeout(timer);
  }, [state.lastTarget]);

  // Sync ink annotations & AI cursor to the click-through overlay window.
  useEffect(() => {
    const visible = state.inkShapes.length > 0 || Boolean(state.lastTarget);
    const payload: OverlaySyncPayload = {
      inkShapes: state.inkShapes,
      cursor: state.lastTarget,
      mouseSpeed: state.preferences.mouse_speed,
      reply: state.lastReply,
      viewWidth: state.overlayFrameSize.width,
      viewHeight: state.overlayFrameSize.height,
    };
    if (typeof BroadcastChannel !== "undefined") {
      const ch = new BroadcastChannel(OVERLAY_CHANNEL_NAME);
      ch.postMessage(payload);
      ch.close();
    }
    if (runtime.supportsOverlayWindow) {
      void syncOverlayWindow(visible, payload);
    }
  }, [
    runtime.supportsOverlayWindow,
    state.inkShapes,
    state.lastTarget,
    state.preferences.mouse_speed,
    state.lastReply,
    state.overlayFrameSize.width,
    state.overlayFrameSize.height,
  ]);

  useEffect(() => {
    if (videoRef.current) {
      videoRef.current.srcObject = shareStream;
    }
  }, [shareStream]);

  const stopRecording = useCallback(() => {
    setRecording(false);
    setWebrtcLiveOn(false);
    if (webrtcClientRef.current) {
      webrtcClientRef.current.stop();
      webrtcClientRef.current = null;
    }
    for (const [, w] of webrtcOfferWaitersRef.current) {
      w.reject(new Error("WebRTC session stopped"));
    }
    webrtcOfferWaitersRef.current.clear();
    for (const [, w] of liveToolWaitersRef.current) {
      w.reject(new Error("WebRTC session stopped"));
    }
    liveToolWaitersRef.current.clear();
    if (speechRecRef.current) {
      try {
        speechRecRef.current.stop();
      } catch {
        // Ignore stop errors if already ended.
      }
      speechRecRef.current = null;
      return;
    }
    if (audioCtxRef.current) {
      void audioCtxRef.current.close().catch(() => {});
      audioCtxRef.current = null;
    }
    if (micStreamRef.current) {
      for (const track of micStreamRef.current.getTracks()) track.stop();
      micStreamRef.current = null;
    }
    if (liveMicModeRef.current) {
      liveMicModeRef.current = false;
      clientRef.current?.stopLive();
    } else {
      clientRef.current?.endAudio();
    }
  }, []);

  const startRecording = useCallback(async () => {
    const hasOpenAiKey = savedKeys.some((k) => k.saved && k.vendor === "openai");
    const hasGeminiKey = savedKeys.some((k) => k.saved && k.vendor === "gemini");
    const hasCloudLiveKey = hasOpenAiKey || hasGeminiKey;

    // When no cloud realtime/STT key is configured, try built-in browser/WebView2 SpeechRecognition first.
    if (!hasCloudLiveKey && typeof window !== "undefined") {
      const w = window as unknown as {
        SpeechRecognition?: new () => {
          lang: string;
          interimResults: boolean;
          continuous: boolean;
          onresult: ((ev: { results: ArrayLike<{ isFinal: boolean; 0: { transcript: string } }> }) => void) | null;
          onerror: ((ev: { error?: string }) => void) | null;
          onend: (() => void) | null;
          start: () => void;
          stop: () => void;
        };
        webkitSpeechRecognition?: new () => {
          lang: string;
          interimResults: boolean;
          continuous: boolean;
          onresult: ((ev: { results: ArrayLike<{ isFinal: boolean; 0: { transcript: string } }> }) => void) | null;
          onerror: ((ev: { error?: string }) => void) | null;
          onend: (() => void) | null;
          start: () => void;
          stop: () => void;
        };
      };
      const SpeechCtor = w.SpeechRecognition ?? w.webkitSpeechRecognition;
      if (SpeechCtor) {
        try {
          const rec = new SpeechCtor();
          rec.lang = "zh-CN";
          rec.interimResults = true;
          rec.continuous = false;
          let finalTranscript = "";
          let latestTranscript = "";
          rec.onresult = (ev) => {
            let finals = "";
            let interim = "";
            for (let i = 0; i < ev.results.length; i += 1) {
              const res = ev.results[i];
              const chunk = res[0]?.transcript ?? "";
              if (res.isFinal) {
                finals += chunk;
              } else {
                interim += chunk;
              }
            }
            finalTranscript = finals;
            const shown = (finals + interim).trim();
            latestTranscript = shown;
            if (shown) {
              dispatch({ type: "set_reply", text: `正在听：${shown}` });
            }
          };
          rec.onerror = (ev) => {
            speechRecRef.current = null;
            setRecording(false);
            dispatch({
              type: "set_reply",
              text:
                ev.error === "not-allowed"
                  ? "麦克风权限被拒绝，请在 Windows 隐私设置中允许麦克风访问。"
                  : "系统在线语音识别暂不可用，请右键托盘图标 → 打开设置填写 OpenAI 官方密钥。",
            });
          };
          rec.onend = () => {
            speechRecRef.current = null;
            setRecording(false);
            const spoken = (finalTranscript || latestTranscript).trim();
            if (spoken) {
              dispatch({ type: "set_reply", text: `听到：${spoken}` });
              void sendCommandRef.current(spoken);
            }
          };
          speechRecRef.current = rec;
          setRecording(true);
          rec.start();
          return;
        } catch {
          speechRecRef.current = null;
        }
      }
    }

    if (!navigator.mediaDevices?.getUserMedia) {
      dispatch({
        type: "set_reply",
        text: "当前环境不支持麦克风录音，请检查系统麦克风权限。",
      });
      return;
    }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: {
          echoCancellation: true,
          noiseSuppression: true,
          autoGainControl: true,
          channelCount: 1,
        },
      });
      micStreamRef.current = stream;

      const transportPref = prefsRef.current.live_transport ?? "auto";
      const canTryWebRTC =
        hasOpenAiKey &&
        state.connection === "connected" &&
        transportPref !== "websocket" &&
        typeof RTCPeerConnection !== "undefined" &&
        (transportPref === "webrtc" || Boolean(shareStream) || !runtime.supportsNativeBrain);

      if (canTryWebRTC) {
        const preferredWebRTC =
          prefsRef.current.live_engine === "gpt-realtime-2.1"
            ? "openai-realtime:gpt-realtime-2.1"
            : "openai-live:gpt-live-1.2";
        dispatch({
          type: "set_reply",
          text: "正在通过 WebRTC 低延迟通道直连 OpenAI 实时音视频…",
        });
        const rtc = new WebRTCLiveClient({
          sendOffer: (sdp, provider, hasVideo) =>
            new Promise((resolve, reject) => {
              const offerId = `rtc_${Date.now()}_${Math.random().toString(36).slice(2, 7)}`;
              const timer = window.setTimeout(() => {
                webrtcOfferWaitersRef.current.delete(offerId);
                reject(new Error("WebRTC SDP 握手超时"));
              }, 15000);
              webrtcOfferWaitersRef.current.set(offerId, {
                resolve: (ans) => {
                  window.clearTimeout(timer);
                  resolve(ans);
                },
                reject: (err) => {
                  window.clearTimeout(timer);
                  reject(err);
                },
              });
              const sent = clientRef.current?.sendWebRTCOffer(offerId, sdp, provider, Boolean(hasVideo));
              if (!sent) {
                window.clearTimeout(timer);
                webrtcOfferWaitersRef.current.delete(offerId);
                reject(new Error("大脑连接已断开"));
              }
            }),
          onToolCall: (callId, name, args) =>
            new Promise((resolve, reject) => {
              const timer = window.setTimeout(() => {
                liveToolWaitersRef.current.delete(callId);
                reject(new Error("本地工具调用超时"));
              }, 60000);
              liveToolWaitersRef.current.set(callId, {
                resolve: (res) => {
                  window.clearTimeout(timer);
                  resolve(res);
                },
                reject: (err) => {
                  window.clearTimeout(timer);
                  reject(err);
                },
              });
              const sent = clientRef.current?.sendLiveToolCall(callId, name, args);
              if (!sent) {
                window.clearTimeout(timer);
                liveToolWaitersRef.current.delete(callId);
                reject(new Error("大脑连接已断开"));
              }
            }),
          onTranscript: (role, text, final) => {
            if (!final) return;
            if (role === "user") {
              dispatch({ type: "user_sent", text });
              dispatch({ type: "set_reply", text: `听到：${text}` });
            } else {
              dispatch({ type: "set_reply", text });
            }
          },
          onConnected: (model, hasVideo, fallbackReason) => {
            setWebrtcLiveOn(true);
            dispatch({
              type: "set_reply",
              text: `WebRTC 直连已就绪（${model}${hasVideo ? " · 音视频" : " · 实时语音"}）${
                fallbackReason ? ` · ${fallbackReason}` : ""
              }，直接说话即可。`,
            });
          },
          onDisconnected: (reason) => {
            webrtcClientRef.current = null;
            setWebrtcLiveOn(false);
            setRecording(false);
            if (micStreamRef.current) {
              for (const t of micStreamRef.current.getTracks()) t.stop();
              micStreamRef.current = null;
            }
            if (reason) {
              dispatch({ type: "set_reply", text: `WebRTC 实时语音已断开（${reason}）。` });
            }
          },
        });
        webrtcClientRef.current = rtc;
        try {
          let clonedVideo: MediaStream | null = null;
          if (shareStream) {
            const vTrack = shareStream.getVideoTracks()[0];
            if (vTrack) clonedVideo = new MediaStream([vTrack.clone()]);
          }
          await rtc.start({
            micStream: stream,
            videoStream: clonedVideo,
            provider: preferredWebRTC,
          });
          setRecording(true);
          return;
        } catch (rtcErr) {
          rtc.stop();
          webrtcClientRef.current = null;
          setWebrtcLiveOn(false);
          if (transportPref === "webrtc") {
            for (const t of stream.getTracks()) t.stop();
            micStreamRef.current = null;
            dispatch({
              type: "set_reply",
              text: `WebRTC 直连失败：${rtcErr instanceof Error ? rtcErr.message : String(rtcErr)}（可在设置里切回“自动”以允许 WebSocket 回退）。`,
            });
            return;
          }
          dispatch({
            type: "set_reply",
            text: "WebRTC 通道暂不可用，已自动切换为 WebSocket 实时语音通道…",
          });
        }
      }

      const ctx = new AudioContext();
      if (ctx.state === "suspended") {
        await ctx.resume();
      }
      audioCtxRef.current = ctx;
      const source = ctx.createMediaStreamSource(stream);
      const processor = ctx.createScriptProcessor(4096, 1, 1);
      processor.onaudioprocess = (ev) => {
        const samples = ev.inputBuffer.getChannelData(0);
        const pcm16 = float32ToPcm16_24k(samples, ctx.sampleRate);
        clientRef.current?.sendAudioChunk(pcm16);
      };
      source.connect(processor);
      // ScriptProcessorNode outputs all zeros by default; connect directly so WebView2 never
      // optimizes out or suspends onaudioprocess behind a zero-gain node.
      processor.connect(ctx.destination);
      if (hasCloudLiveKey && state.connection === "connected") {
        liveMicModeRef.current = true;
        // Default to the proven OpenAI Realtime endpoint (gpt-realtime-2.1) with text
        // transcripts; use gpt-live-1.2 only when explicitly selected in Settings.
        const preferredLive = hasOpenAiKey
          ? prefsRef.current.live_engine === "gpt-live-1.2"
            ? "openai-live:gpt-live-1.2"
            : "openai-realtime:gpt-realtime-2.1"
          : "gemini-live:gemini-4-live";
        clientRef.current?.startLive(preferredLive);
        dispatch({
          type: "set_reply",
          text: hasOpenAiKey
            ? "正在连接 OpenAI GPT 实时音视频看屏模式…"
            : "正在连接 Gemini 实时音视频看屏模式…",
        });
      } else {
        liveMicModeRef.current = false;
      }
      setRecording(true);
    } catch (err) {
      dispatch({
        type: "set_reply",
        text: err instanceof Error ? `无法访问麦克风：${err.message}` : "无法访问麦克风",
      });
    }
  }, [runtime.supportsNativeBrain, savedKeys, shareStream, state.connection]);

  const handleToggleVoice = useCallback(() => {
    if (recording || state.liveOn || webrtcLiveOn) {
      stopRecording();
    } else {
      void startRecording();
    }
  }, [recording, state.liveOn, webrtcLiveOn, startRecording, stopRecording]);

  const handleEmergencyStop = useCallback(() => {
    if (recording || state.liveOn || webrtcLiveOn) stopRecording();
    clientRef.current?.sendEmergencyStop("escape");
    dispatch({ type: "clear_confirm" });
    dispatch({ type: "clear_ink" });
    dispatch({
      type: "set_reply",
      text: "已立即急停，控制权已完全归还给你。",
    });
  }, [recording, state.liveOn, webrtcLiveOn, stopRecording]);

  // Listen to native Windows system tray menu & global shortcut actions dispatched from Tauri Rust.
  useEffect(() => {
    const onNative = (ev: Event) => {
      const detail = (ev as CustomEvent<{ action?: string; section?: string | null }>).detail;
      if (!detail?.action) return;
      if (detail.action === "open-settings") {
        setOnboardingOpen(false);
        const sec = detail.section;
        if (sec === "general" || sec === "model" || sec === "advanced") {
          setSettingsSection(sec);
        } else if (sec === "guide" || sec === "activity") {
          setSettingsSection("advanced");
        } else {
          setSettingsSection(updateInfo?.updateAvailable ? "model" : "general");
        }
        setSettingsOpen(true);
      } else if (detail.action === "toggle-voice") {
        handleToggleVoice();
      } else if (detail.action === "emergency-stop") {
        handleEmergencyStop();
      } else if (detail.action === "snap-position") {
        const pos = detail.section;
        if (pos === "left" || pos === "center" || pos === "right") {
          setDockPosition(pos);
        }
      }
    };
    window.addEventListener("voxpilot-native", onNative);
    return () => window.removeEventListener("voxpilot-native", onNative);
  }, [handleEmergencyStop, handleToggleVoice, updateInfo?.updateAvailable]);

  // Global double-Esc emergency stop (or single Esc to cancel reconnect) + Ctrl+D voice toggle.
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        if (state.liveReconnecting) {
          handleEmergencyStop();
          return;
        }
        const now = Date.now();
        if (now - lastEscRef.current <= 1000) {
          lastEscRef.current = 0;
          handleEmergencyStop();
        } else {
          lastEscRef.current = now;
          dispatch({ type: "clear_ink" });
        }
        return;
      }
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "d") {
        e.preventDefault();
        if (recording || state.liveOn || webrtcLiveOn || state.liveReconnecting) {
          stopRecording();
        } else {
          void startRecording();
        }
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [handleEmergencyStop, recording, state.liveOn, webrtcLiveOn, state.liveReconnecting, startRecording, stopRecording]);

  const handleBrainEvent = useCallback((event: BrainEvent) => {
    if (event.type === "live.webrtc.answer") {
      const waiter = webrtcOfferWaitersRef.current.get(event.data.offer_id);
      if (waiter) {
        webrtcOfferWaitersRef.current.delete(event.data.offer_id);
        if (event.data.ok && event.data.sdp) {
          waiter.resolve({
            sdp: event.data.sdp,
            model: event.data.model || "gpt-realtime-2.1",
            fallbackReason: event.data.fallback_reason,
          });
        } else {
          waiter.reject(new Error(event.data.error || "WebRTC SDP 协商失败"));
        }
      }
      return;
    }
    if (event.type === "live.tool.result") {
      const waiter = liveToolWaitersRef.current.get(event.data.call_id);
      if (waiter) {
        liveToolWaitersRef.current.delete(event.data.call_id);
        waiter.resolve(event.data.result || { ok: true });
      }
      return;
    }
    dispatch({ type: "brain_event", event });
    if (
      event.type === "live.state" &&
      !event.data.on &&
      !event.data.reconnecting &&
      liveMicModeRef.current
    ) {
      liveMicModeRef.current = false;
      setRecording(false);
      if (audioCtxRef.current) {
        void audioCtxRef.current.close().catch(() => {});
        audioCtxRef.current = null;
      }
      if (micStreamRef.current) {
        for (const track of micStreamRef.current.getTracks()) track.stop();
        micStreamRef.current = null;
      }
    }
    if (event.type === "session.created") {
      clientRef.current?.listRoutines();
      clientRef.current?.getMemory();
      clientRef.current?.listSchedules();
      clientRef.current?.getWorkspace();
    }
    if (event.type === "computer.commands" && prefsRef.current.mode === "dry-run") {
      clientRef.current?.ackCommands(
        event.data.cmds.map((cmd) => ({
          cmd_id: cmd.cmd_id,
          ok: true,
          at: Date.now() / 1000,
          observed: { via: "dry-run" },
        })),
      );
    }
  }, []);

  const connect = useCallback(
    (targetUrl: string, targetMode: SessionMode, targetToken = remoteToken) => {
      clientRef.current?.disconnect();
      const client = new VoxPilotClient({
        onStatusChange: (status, detail) => {
          dispatch({ type: "connection", status, detail });
        },
        onEvent: handleBrainEvent,
      });
      clientRef.current = client;
      const p = prefsRef.current;
      client.connect({
        url: targetUrl,
        mode: targetMode,
        token: targetToken,
        driveConsent: detectPlatform() === "desktop-tauri" || targetMode === "drive",
        confirmations: p.confirmations,
        customInstructions: p.custom_instructions,
        mouseSpeed: p.mouse_speed,
        modelSpeed: p.model_speed,
        keepFocus: p.keep_focus,
        allowedApp: p.allowed_app ?? "",
        privacyMaskPasswords: p.privacy_mask_passwords ?? true,
        privacyMaskedApps: p.privacy_masked_apps ?? "",
        smartVad: p.smart_vad ?? true,
        liveEngine: p.live_engine ?? "auto",
        liveTransport: p.live_transport ?? "auto",
        saveRecordings: p.save_recordings ?? true,
        targetDisplay: p.target_display ?? 0,
      });
    },
    [handleBrainEvent, remoteToken],
  );

  useEffect(() => {
    connect(brainUrl, state.mode, remoteToken);
    return () => {
      clientRef.current?.disconnect();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // On desktop, automatically wait for the bundled Brain to come up and reconnect cleanly.
  useEffect(() => {
    if (!runtime.supportsNativeBrain) return;
    if (state.connection === "connected" || state.connection === "connecting") return;
    if (manualDisconnectRef.current) return;

    let cancelled = false;
    const timer = window.setTimeout(async () => {
      if (cancelled) return;
      try {
        let st = await getBrainStatus();
        if (!st?.running && !brainBootAttemptedRef.current) {
          brainBootAttemptedRef.current = true;
          st = await startLocalBrain();
        }
        if (!cancelled) {
          setBrainProcess(st);
          connect(st?.url || brainUrl, prefsRef.current.mode, remoteToken);
        }
      } catch (err) {
        if (!cancelled && err instanceof Error) {
          dispatch({ type: "set_reply", text: `内置大脑启动失败：${err.message}` });
        }
      }
    }, 1500);

    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [runtime.supportsNativeBrain, state.connection, brainUrl, remoteToken, connect]);

  const persistPrefs = useCallback(
    (
      p: SessionPreferences,
      overrides?: Partial<{
        dockPosition: DockPosition;
        replyStyle: ReplyBubbleStyle;
        replySize: ReplyBubbleSize;
        replyOpacity: number;
        captureShield: boolean;
      }>,
    ) => {
      saveStoredPrefs({
        customInstructions: p.custom_instructions,
        modelSpeed: p.model_speed,
        mouseSpeed: p.mouse_speed,
        keepFocus: p.keep_focus,
        dockPosition: overrides?.dockPosition ?? dockPosition,
        replyStyle: overrides?.replyStyle ?? replyStyle,
        replySize: overrides?.replySize ?? replySize,
        replyOpacity: overrides?.replyOpacity ?? replyOpacity,
        captureShield: overrides?.captureShield ?? captureShield,
        allowedApp: p.allowed_app ?? "",
        privacyMaskPasswords: true,
        privacyMaskedApps: p.privacy_masked_apps ?? "",
        smartVad: p.smart_vad ?? true,
        liveEngine: p.live_engine ?? "auto",
        liveTransport: p.live_transport ?? "auto",
        saveRecordings: p.save_recordings ?? true,
        targetDisplay: p.target_display ?? 0,
      });
    },
    [captureShield, dockPosition, replyOpacity, replySize, replyStyle],
  );

  const handleUpdatePreferences = useCallback(
    (patch: Partial<SessionPreferences>) => {
      const safePatch: Partial<SessionPreferences> = {
        ...patch,
        ...(patch.confirmations === false ? { confirmations: true } : {}),
        ...(patch.privacy_mask_passwords === false ? { privacy_mask_passwords: true } : {}),
      };
      dispatch({ type: "preferences", patch: safePatch });
      const next = {
        ...prefsRef.current,
        ...safePatch,
        confirmations: true,
        privacy_mask_passwords: true,
      };
      persistPrefs(next);
      if (state.connection === "connected") {
        clientRef.current?.updatePreferences(safePatch);
      }
    },
    [persistPrefs, state.connection],
  );

  const handleCycleMode = useCallback(() => {
    const next: SessionMode = state.mode === "background" ? "drive" : "background";
    handleUpdatePreferences({ mode: next });
    dispatch({
      type: "set_reply",
      text:
        next === "drive"
          ? "已切至「代操作」模式：AI 可看屏并操作鼠标键盘。"
          : "已切至「后台」模式：优先通过系统控件接口在后台操作，不抢你的真鼠标。",
    });
  }, [handleUpdatePreferences, state.mode]);

  const handleDockPositionChange = useCallback(
    (pos: DockPosition) => {
      setDockPosition(pos);
      persistPrefs(prefsRef.current, { dockPosition: pos });
      void snapDockPosition(pos);
    },
    [persistPrefs],
  );

  const handleReplyStyleChange = useCallback(
    (nextStyle: ReplyBubbleStyle) => {
      setReplyStyle(nextStyle);
      persistPrefs(prefsRef.current, { replyStyle: nextStyle });
    },
    [persistPrefs],
  );

  const handleReplySizeChange = useCallback(
    (nextSize: ReplyBubbleSize) => {
      setReplySize(nextSize);
      persistPrefs(prefsRef.current, { replySize: nextSize });
    },
    [persistPrefs],
  );

  const handleReplyOpacityChange = useCallback(
    (nextOpacity: number) => {
      const normalized = normalizeReplyOpacity(nextOpacity, 80);
      setReplyOpacity(normalized);
      persistPrefs(prefsRef.current, { replyOpacity: normalized });
    },
    [persistPrefs],
  );

  const handleCaptureShieldChange = useCallback(
    (enabled: boolean) => {
      setCaptureShieldState(enabled);
      persistPrefs(prefsRef.current, { captureShield: enabled });
      void setCaptureShield(enabled);
    },
    [persistPrefs],
  );

  const handleLaunchCleanBrowser = useCallback(
    async (url?: string, lockCage = true) => {
      const res = await launchCleanBrowser(url);
      if (lockCage) {
        const label = res.browser === "chrome" ? "Chrome" : "Edge";
        handleUpdatePreferences({ allowed_app: label });
      }
      dispatch({
        type: "set_reply",
        text: `已启动独立干净 ${res.browser === "chrome" ? "Chrome" : "Edge"} 分身（零个人 Cookie/密码）${
          lockCage ? "，并自动锁定软沙箱。" : "。"
        }`,
      });
    },
    [handleUpdatePreferences],
  );

  const handleResetCleanBrowser = useCallback(async () => {
    await resetCleanBrowserProfile();
    dispatch({
      type: "set_reply",
      text: "已清空 AI 干净浏览器分身的全部 Cookie 与缓存数据。",
    });
  }, []);

  const handleResetMemory = useCallback(() => {
    clientRef.current?.resetMemory();
    dispatch({ type: "clear_timeline" });
    dispatch({ type: "set_reply", text: "已重置 VoxPilot 会话记忆。" });
  }, []);

  const sendCommand = useCallback(
    async (text: string) => {
      const trimmed = text.trim();
      if (!trimmed) return;
      const lower = trimmed.toLowerCase();
      const isStopWord =
        lower === "stop" ||
        lower === "cancel" ||
        trimmed === "停止" ||
        trimmed === "停下" ||
        trimmed === "取消";
      if (webrtcClientRef.current?.active && !isStopWord) {
        dispatch({ type: "user_sent", text: trimmed });
        if (webrtcClientRef.current.sendText(trimmed)) {
          return;
        }
      }
      if (!runtime.supportsNativeBrain && frameCount === 0 && state.connection === "connected") {
        const jpeg = await createSyntheticJpeg();
        if (jpeg) {
          clientRef.current?.sendScreenFrame(jpeg, 640, 360, 1);
          setFrameCount((n) => n + 1);
        }
      }
      dispatch({ type: "user_sent", text: trimmed });
      const ok = clientRef.current?.sendText(trimmed) ?? false;
      if (!ok) {
        dispatch({
          type: "set_reply",
          text: "尚未连接到 VoxPilot 大脑服务，请右键右下角托盘图标 → 打开设置检查连接。",
        });
      }
    },
    [frameCount, runtime.supportsNativeBrain, state.connection],
  );
  sendCommandRef.current = sendCommand;

  const handleRelaunchAdmin = useCallback(async () => {
    try {
      dispatch({ type: "set_reply", text: "正在弹出 Windows 管理员授权（UAC），授权后将自动重启 VoxPilot…" });
      await relaunchAsAdmin();
    } catch (err) {
      dispatch({
        type: "set_reply",
        text: err instanceof Error ? err.message : "未能以管理员身份重启，可右键桌面图标选择「以管理员身份运行」。",
      });
      throw err;
    }
  }, []);

  const handleOpenLocalPath = useCallback(async (path: string) => {
    await openLocalPath(path);
  }, []);

  const stopScreenShare = useCallback(() => {
    if (shareTimerRef.current !== null) {
      window.clearInterval(shareTimerRef.current);
      shareTimerRef.current = null;
    }
    if (shareStream) {
      for (const track of shareStream.getTracks()) track.stop();
      setShareStream(null);
    }
  }, [shareStream]);

  const startScreenShare = useCallback(async () => {
    if (!navigator.mediaDevices?.getDisplayMedia) {
      const jpeg = await createSyntheticJpeg();
      if (jpeg && clientRef.current?.sendScreenFrame(jpeg, 640, 360, 1)) {
        setFrameCount((n) => n + 1);
      }
      return;
    }
    try {
      const stream = await navigator.mediaDevices.getDisplayMedia({
        video: { frameRate: { ideal: 2, max: 4 } },
        audio: false,
      });
      setShareStream(stream);
      const track = stream.getVideoTracks()[0];
      track.onended = () => stopScreenShare();

      const video = document.createElement("video");
      video.srcObject = stream;
      video.muted = true;
      await video.play();

      const canvas = document.createElement("canvas");
      const ctx = canvas.getContext("2d");
      shareTimerRef.current = window.setInterval(() => {
        if (!ctx || video.videoWidth === 0) return;
        const scale = Math.min(1, 1280 / Math.max(video.videoWidth, video.videoHeight));
        canvas.width = Math.max(1, Math.round(video.videoWidth * scale));
        canvas.height = Math.max(1, Math.round(video.videoHeight * scale));
        ctx.drawImage(video, 0, 0, canvas.width, canvas.height);
        canvas.toBlob(
          async (blob) => {
            if (!blob) return;
            const bytes = new Uint8Array(await blob.arrayBuffer());
            if (clientRef.current?.sendScreenFrame(bytes, canvas.width, canvas.height, 1)) {
              setFrameCount((n) => n + 1);
            }
          },
          "image/jpeg",
          0.72,
        );
      }, 900);
    } catch {
      // User dismissed share dialog.
    }
  }, [stopScreenShare]);

  useEffect(() => {
    return () => {
      stopScreenShare();
      if (webrtcClientRef.current) {
        webrtcClientRef.current.stop();
        webrtcClientRef.current = null;
      }
      if (audioCtxRef.current) void audioCtxRef.current.close().catch(() => {});
    };
  }, [stopScreenShare]);

  const handleConfirmDecision = useCallback((confirmId: string, approved: boolean) => {
    clientRef.current?.replyConfirm(confirmId, approved);
    dispatch({ type: "clear_confirm" });
  }, []);

  const handleCheckUpdate = useCallback(async () => {
    if (!runtime.supportsCredentialVault) {
      await openReleasesPage();
      return;
    }
    setCheckingUpdate(true);
    setUpdateError(null);
    try {
      const res = await checkForUpdate();
      setUpdateInfo(res);
      setUpdateTokenSaved(res.hasToken);
      if (res.updateAvailable) {
        dispatch({
          type: "set_reply",
          text: `发现新版本 v${res.latestVersion}，可在设置里一键下载并自动安装。`,
        });
      }
    } catch (err) {
      setUpdateError(err instanceof Error ? err.message : String(err));
    } finally {
      setCheckingUpdate(false);
    }
  }, [runtime.supportsCredentialVault]);

  const handleInstallUpdate = useCallback(async () => {
    if (!updateInfo) return;
    const useDelta =
      updateInfo.updateMode === "delta" &&
      Boolean(updateInfo.deltaAssetApiUrl && updateInfo.deltaAssetName);
    const primaryUrl = useDelta ? updateInfo.deltaAssetApiUrl : updateInfo.assetApiUrl;
    const primaryName = useDelta ? updateInfo.deltaAssetName : updateInfo.assetName;
    const primarySha = useDelta ? updateInfo.deltaAssetSha256 : updateInfo.assetSha256;
    const primarySize = useDelta ? updateInfo.deltaAssetSize : updateInfo.assetSize;
    if (!primaryUrl || !primaryName) return;

    setInstallingUpdate(true);
    setUpdateError(null);
    setUpdateProgress({ downloaded: 0, total: primarySize, percent: 0, stage: "connecting" });
    const poll = window.setInterval(() => {
      void getUpdateProgress()
        .then((p) => {
          if (p) setUpdateProgress(p);
        })
        .catch(() => {});
    }, 250);
    try {
      try {
        await downloadAndInstallUpdate(primaryUrl, primaryName, primarySha, useDelta);
      } catch (deltaErr) {
        if (useDelta && updateInfo.assetApiUrl && updateInfo.assetName) {
          setUpdateError("增量更新回退中，正在自动改用完整安装包升级…");
          setUpdateProgress({
            downloaded: 0,
            total: updateInfo.assetSize,
            percent: 0,
            stage: "connecting",
          });
          await downloadAndInstallUpdate(
            updateInfo.assetApiUrl,
            updateInfo.assetName,
            updateInfo.assetSha256,
            false,
          );
        } else {
          throw deltaErr;
        }
      }
    } catch (err) {
      setUpdateError(err instanceof Error ? err.message : String(err));
      setInstallingUpdate(false);
    } finally {
      window.clearInterval(poll);
    }
  }, [updateInfo]);

  const handleSaveUpdateToken = useCallback(async (token: string) => {
    const saved = await saveUpdateToken(token);
    setUpdateTokenSaved(saved);
    setUpdateError(null);
    setCheckingUpdate(true);
    try {
      const res = await checkForUpdate();
      setUpdateInfo(res);
      setUpdateTokenSaved(res.hasToken);
    } catch (err) {
      setUpdateError(err instanceof Error ? err.message : String(err));
    } finally {
      setCheckingUpdate(false);
    }
  }, []);

  const handleDeleteUpdateToken = useCallback(async () => {
    await deleteUpdateToken();
    setUpdateTokenSaved(false);
    setUpdateInfo(null);
    setUpdateError(null);
  }, []);

  return (
    <div className={`sd-shell ${isDesktopTransparent ? "is-desktop-transparent" : ""}`}>
      <div ref={dockAnchorRef} className={`sd-dock-anchor pos-${dockPosition}`}>
        {onboardingOpen ? (
          <SkydiveOnboarding
            connection={state.connection}
            label={state.label}
            lastReply={state.lastReply}
            runtime={runtime}
            brainProcess={brainProcess}
            savedKeys={savedKeys}
            onStartLocalBrain={async (provider) => {
              const st = await startLocalBrain(provider);
              setBrainProcess(st);
              if (st?.running) connect(st.url, state.mode, remoteToken);
            }}
            onSaveKey={async (vendor, secret) => {
              const keys = await saveApiKey(vendor, secret);
              setSavedKeys(keys);
              if (runtime.supportsNativeBrain) {
                const st = await startLocalBrain();
                setBrainProcess(st);
                if (st?.running) {
                  manualDisconnectRef.current = false;
                  connect(st.url, prefsRef.current.mode, remoteToken);
                }
              }
            }}
            onTryCommand={sendCommand}
            onStop={handleEmergencyStop}
            onComplete={() => {
              setOnboardingCompleted(true);
              setOnboardingOpen(false);
            }}
          />
        ) : (
          <>
            <SkydiveDock
              connection={state.connection}
              label={state.label}
              mode={state.mode}
              recording={recording}
              liveOn={state.liveOn || webrtcLiveOn}
              liveReconnecting={state.liveReconnecting}
              replyStyle={replyStyle}
              replySize={replySize}
              replyOpacity={replyOpacity}
              allowedApp={state.preferences.allowed_app ?? ""}
              hasUpdate={Boolean(updateInfo?.updateAvailable)}
              demoState={state.demoState}
              taskProgress={state.taskProgress}
              lastReply={state.lastReply}
              elevatedRequired={state.elevatedRequired}
              isElevated={Boolean(runtime.isElevated)}
              isDesktopTransparent={isDesktopTransparent}
              passThrough={dockForcePassThrough}
              pendingConfirm={state.pendingConfirm}
              onToggleVoice={handleToggleVoice}
              onCycleMode={handleCycleMode}
              onStop={handleEmergencyStop}
              onToggleSettings={() => {
                if (settingsOpen) {
                  setSettingsOpen(false);
                } else {
                  setSettingsSection(updateInfo?.updateAvailable ? "model" : "general");
                  setSettingsOpen(true);
                }
              }}
              onDismissReply={() => {
                dispatch({ type: "set_reply", text: null });
                dispatch({ type: "clear_elevated" });
              }}
              onClearAllowedApp={() => handleUpdatePreferences({ allowed_app: "" })}
              onStopDemo={() => clientRef.current?.stopDemo(undefined, true)}
              onCancelDemo={() => clientRef.current?.cancelDemo()}
              onRelaunchAdmin={runtime.supportsNativeBrain ? handleRelaunchAdmin : undefined}
              onConfirmDecision={handleConfirmDecision}
            />

            {settingsOpen && (
              <SkydiveSettings
                activeSection={settingsSection}
                onSectionChange={setSettingsSection}
                connection={state.connection}
                connectionDetail={state.connectionDetail}
                brainUrl={brainUrl}
                remoteToken={remoteToken}
                preferences={state.preferences}
                dockPosition={dockPosition}
                replyStyle={replyStyle}
                replySize={replySize}
                replyOpacity={replyOpacity}
                captureShield={captureShield}
                theme={theme}
                runtime={runtime}
                brainProcess={brainProcess}
                nativeAgent={nativeAgent}
                savedKeys={savedKeys}
                appNotes={appNotes}
                updateTokenSaved={updateTokenSaved}
                updateInfo={updateInfo}
                checkingUpdate={checkingUpdate}
                installingUpdate={installingUpdate}
                updateProgress={updateProgress}
                updateError={updateError}
                timeline={state.timeline}
                tasks={state.tasks}
                routines={state.routines}
                schedules={state.schedules}
                canSaveLastRoutine={state.canSaveLastRoutine}
                lastRoutineTitle={state.lastRoutineTitle}
                memorySnapshot={state.memorySnapshot}
                workspaceSnapshot={state.workspaceSnapshot}
                demoRecording={Boolean(state.demoState?.recording)}
                onClose={() => setSettingsOpen(false)}
                onUpdatePreferences={handleUpdatePreferences}
                onDockPositionChange={handleDockPositionChange}
                onReplyStyleChange={handleReplyStyleChange}
                onReplySizeChange={handleReplySizeChange}
                onReplyOpacityChange={handleReplyOpacityChange}
                onCaptureShieldChange={handleCaptureShieldChange}
                onLaunchCleanBrowser={handleLaunchCleanBrowser}
                onResetCleanBrowser={handleResetCleanBrowser}
                onSaveLastRoutine={(name) => {
                  clientRef.current?.saveLastAsRoutine(name);
                }}
                onDeleteRoutine={(name) => {
                  clientRef.current?.deleteRoutine(name);
                }}
                onSaveSchedule={(payload) => {
                  clientRef.current?.saveSchedule(payload);
                }}
                onToggleSchedule={(id, enabled) => {
                  clientRef.current?.toggleSchedule(id, enabled);
                }}
                onDeleteSchedule={(id) => {
                  clientRef.current?.deleteSchedule(id);
                }}
                onRunScheduleNow={(id) => {
                  clientRef.current?.runScheduleNow(id);
                  setSettingsOpen(false);
                }}
                onRefreshMemory={() => {
                  clientRef.current?.refreshMemory();
                }}
                onForgetMemory={(app, clearAll) => {
                  clientRef.current?.forgetMemory(app, clearAll);
                }}
                onRefreshWorkspace={() => {
                  clientRef.current?.getWorkspace();
                }}
                onWriteWorkspaceFile={(path, content) => {
                  clientRef.current?.writeWorkspaceFile(path, content);
                }}
                onDeleteWorkspaceFile={(path) => {
                  clientRef.current?.deleteWorkspaceFile(path);
                }}
                onDeleteRecording={(id) => {
                  clientRef.current?.deleteRecording(id);
                }}
                onOpenLocalPath={handleOpenLocalPath}
                onRelaunchAdmin={handleRelaunchAdmin}
                onStartDemo={(name) => {
                  clientRef.current?.startDemo(name);
                  setSettingsOpen(false);
                }}
                onStopDemo={(name) => {
                  clientRef.current?.stopDemo(name, true);
                }}
                onClearTimeline={() => dispatch({ type: "clear_timeline" })}
                onResetMemory={handleResetMemory}
                onToggleTheme={() => setTheme((t) => (t === "light" ? "dark" : "light"))}
                onBrainUrlChange={setBrainUrl}
                onRemoteTokenChange={setRemoteToken}
                onConnectToggle={() => {
                  if (state.connection === "connected") {
                    manualDisconnectRef.current = true;
                    clientRef.current?.disconnect();
                  } else {
                    manualDisconnectRef.current = false;
                    connect(brainUrl, state.mode, remoteToken);
                  }
                }}
                onSendInstant={(text) => void sendCommand(text)}
                onStartLocalBrain={async (provider) => {
                  manualDisconnectRef.current = false;
                  const st = await startLocalBrain(provider);
                  setBrainProcess(st);
                  if (st?.running) connect(st.url, state.mode, remoteToken);
                }}
                onStopLocalBrain={async () => {
                  manualDisconnectRef.current = true;
                  setBrainProcess(await stopLocalBrain());
                  clientRef.current?.disconnect();
                }}
                onStartNativeAgent={async (agentMode, appName) => {
                  setNativeAgent(await startNativeAgent(agentMode, appName));
                }}
                onStopNativeAgent={async () => {
                  setNativeAgent(await stopNativeAgent());
                }}
                onSaveKey={async (vendor, secret) => {
                  const keys = await saveApiKey(vendor, secret);
                  setSavedKeys(keys);
                  if (runtime.supportsNativeBrain) {
                    const st = await startLocalBrain();
                    setBrainProcess(st);
                    if (st?.running) {
                      manualDisconnectRef.current = false;
                      connect(st.url, prefsRef.current.mode, remoteToken);
                    }
                  }
                }}
                onDeleteKey={async (vendor) => {
                  setSavedKeys(await deleteApiKey(vendor));
                }}
                onAddAppNote={async (app, line) => {
                  setAppNotes(await addAppNote(app, line));
                }}
                onRemoveAppNote={async (app) => {
                  setAppNotes(await removeAppNote(app));
                }}
                onOpenReleases={async () => {
                  await openReleasesPage();
                }}
                onOpenTokenPage={async () => {
                  await openTokenCreatePage();
                }}
                onCheckUpdate={handleCheckUpdate}
                onInstallUpdate={handleInstallUpdate}
                onSaveUpdateToken={handleSaveUpdateToken}
                onDeleteUpdateToken={handleDeleteUpdateToken}
                onTaskAction={(kind, taskId) => {
                  clientRef.current?.taskAction(kind, taskId);
                }}
                onReopenOnboarding={() => {
                  setOnboardingCompleted(false);
                  setSettingsOpen(false);
                  setOnboardingOpen(true);
                }}
              />
            )}
          </>
        )}
      </div>

      {/* In Web / Mobile PWA mode, render a clean minimal canvas underneath the floating mic button */}
      {!isDesktopTransparent && (
        <section className="sd-web-canvas" aria-label="实时屏幕与浮层预览">
          <div className="sd-web-toolbar">
            <span>
              VoxPilot · {state.connection === "connected" ? `已连接 (${state.mode === "background" ? "后台" : "代操作"})` : "离线等待连接"}
            </span>
            <div className="sd-inline-group">
              <form
                className="sd-inline-group"
                onSubmit={(e) => {
                  e.preventDefault();
                  const t = webInputText.trim();
                  if (!t) return;
                  setWebInputText("");
                  void sendCommand(t);
                }}
              >
                <input
                  className="sd-field"
                  style={{ width: 180 }}
                  type="text"
                  value={webInputText}
                  onChange={(e) => setWebInputText(e.target.value)}
                  placeholder="网页预览快捷输入…"
                  aria-label="网页预览快捷输入"
                />
              </form>
              {shareStream ? (
                <button type="button" className="sd-btn-ghost" onClick={stopScreenShare}>
                  停止共享画面 ({frameCount})
                </button>
              ) : (
                <button type="button" className="sd-btn-ghost" onClick={() => void startScreenShare()}>
                  共享屏幕画面
                </button>
              )}
              <button
                type="button"
                className="sd-btn-ghost"
                onClick={() => {
                  setSettingsSection("general");
                  setSettingsOpen((o) => !o);
                }}
              >
                设置
              </button>
            </div>
          </div>

          <div className="sd-web-stage">
            {shareStream ? (
              <video ref={videoRef} className="sd-video" autoPlay muted playsInline />
            ) : (
              <div className="sd-empty-stage">
                <h2>点击上方麦克风，VoxPilot 直接帮你操作电脑</h2>
                <p>
                  顶部仅保留极简麦克风小钮（Ctrl+D 开关语音），连按两次 Esc 随时急停；桌面端右键任务栏右下角托盘图标（或右键顶部麦克风）可打开设置与使用指南。
                </p>
                <div className="sd-chip-row" style={{ justifyContent: "center" }}>
                  {INSTANT_PRESETS.slice(0, 6).map((p) => (
                    <button
                      key={p.id}
                      type="button"
                      className="sd-chip"
                      onClick={() => void sendCommand(p.command)}
                    >
                      {p.label}
                    </button>
                  ))}
                </div>
              </div>
            )}

            <OverlayCanvas
              viewWidth={state.overlayFrameSize.width}
              viewHeight={state.overlayFrameSize.height}
              inkShapes={state.inkShapes}
              cursor={state.lastTarget}
              mouseSpeed={state.preferences.mouse_speed}
            />
          </div>
        </section>
      )}
    </div>
  );
};
