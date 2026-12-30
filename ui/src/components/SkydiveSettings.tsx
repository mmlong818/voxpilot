import React, { useState } from "react";
import { buildPairingUrl } from "../bridge/pairing";
import {
  REPLY_OPACITY_STEPS,
  SUPPORTED_VENDORS,
  type AppNoteEntry,
  type BrainProcessStatus,
  type NativeAgentStatus,
  type ReplyBubbleSize,
  type ReplyBubbleStyle,
  type RuntimeInfo,
  type SavedKeyStatus,
  type UpdateCheckResult,
  type UpdateDownloadProgress,
} from "../bridge/platform";
import { INSTANT_PRESETS } from "../data/instantPresets";
import type { ConnectionStatus } from "../protocol/client";
import type {
  DockPosition,
  KeepFocusMode,
  LiveEngine,
  LiveTransport,
  MemorySnapshot,
  ModelSpeed,
  MouseSpeed,
  RoutineItem,
  ScheduledJobItem,
  ScheduleKind,
  ScheduleSaveData,
  SessionMode,
  SessionPreferences,
  TaskUpdatedData,
  WorkspaceSnapshot,
} from "../protocol/types";
import type { TimelineEntry } from "../state/sessionReducer";

export type SettingsSection = "general" | "model" | "advanced";

interface SkydiveSettingsProps {
  activeSection: SettingsSection;
  onSectionChange: (section: SettingsSection) => void;
  connection: ConnectionStatus;
  connectionDetail: string;
  brainUrl: string;
  remoteToken: string;
  preferences: SessionPreferences;
  dockPosition: DockPosition;
  replyStyle: ReplyBubbleStyle;
  replySize: ReplyBubbleSize;
  replyOpacity: number;
  captureShield: boolean;
  theme: "light" | "dark";
  runtime: RuntimeInfo;
  brainProcess: BrainProcessStatus | null;
  nativeAgent: NativeAgentStatus | null;
  savedKeys: SavedKeyStatus[];
  appNotes: AppNoteEntry[];
  updateTokenSaved: boolean;
  updateInfo: UpdateCheckResult | null;
  checkingUpdate: boolean;
  installingUpdate: boolean;
  updateProgress: UpdateDownloadProgress | null;
  updateError: string | null;
  timeline: TimelineEntry[];
  tasks: TaskUpdatedData[];
  routines: RoutineItem[];
  schedules: ScheduledJobItem[];
  canSaveLastRoutine: boolean;
  lastRoutineTitle: string;
  memorySnapshot: MemorySnapshot | null;
  workspaceSnapshot: WorkspaceSnapshot | null;
  demoRecording: boolean;
  onClose: () => void;
  onUpdatePreferences: (patch: Partial<SessionPreferences>) => void;
  onDockPositionChange: (pos: DockPosition) => void;
  onReplyStyleChange: (style: ReplyBubbleStyle) => void;
  onReplySizeChange: (size: ReplyBubbleSize) => void;
  onReplyOpacityChange: (opacity: number) => void;
  onCaptureShieldChange: (enabled: boolean) => void;
  onLaunchCleanBrowser: (url?: string, lockCage?: boolean) => Promise<void>;
  onResetCleanBrowser: () => Promise<void>;
  onSaveLastRoutine: (name?: string) => void;
  onDeleteRoutine: (name: string) => void;
  onSaveSchedule: (data: ScheduleSaveData) => void;
  onToggleSchedule: (id: string, enabled: boolean) => void;
  onDeleteSchedule: (id: string) => void;
  onRunScheduleNow: (id: string) => void;
  onRefreshMemory: () => void;
  onForgetMemory: (app?: string, clearAll?: boolean) => void;
  onRefreshWorkspace: () => void;
  onWriteWorkspaceFile: (path: string, content: string) => void;
  onDeleteWorkspaceFile: (path: string) => void;
  onDeleteRecording: (id: string) => void;
  onOpenLocalPath: (path: string) => Promise<void>;
  onRelaunchAdmin: () => Promise<void>;
  onStartDemo: (name?: string) => void;
  onStopDemo: (name?: string) => void;
  onClearTimeline: () => void;
  onResetMemory: () => void;
  onToggleTheme: () => void;
  onBrainUrlChange: (url: string) => void;
  onRemoteTokenChange: (token: string) => void;
  onConnectToggle: () => void;
  onSendInstant: (text: string) => void;
  onStartLocalBrain: (provider?: string) => Promise<void>;
  onStopLocalBrain: () => Promise<void>;
  onStartNativeAgent: (mode: "dry-run" | "background", privateApp?: string) => Promise<void>;
  onStopNativeAgent: () => Promise<void>;
  onSaveKey: (vendor: string, secret: string) => Promise<void>;
  onDeleteKey: (vendor: string) => Promise<void>;
  onAddAppNote: (app: string, line: string) => Promise<void>;
  onRemoveAppNote: (app: string) => Promise<void>;
  onOpenReleases: () => Promise<void>;
  onOpenTokenPage: () => Promise<void>;
  onCheckUpdate: () => Promise<void>;
  onInstallUpdate: () => Promise<void>;
  onSaveUpdateToken: (token: string) => Promise<void>;
  onDeleteUpdateToken: () => Promise<void>;
  onTaskAction: (kind: "task.activate" | "task.dismiss" | "task.finish", taskId: number | string) => void;
  onReopenOnboarding: () => void;
}

const MODES: ReadonlyArray<{ id: SessionMode; title: string; tag: string; desc: string }> = [
  {
    id: "drive",
    title: "代操作",
    tag: "推荐",
    desc: "AI 看屏后直接点击与输入，高危操作前自动红框审核。",
  },
  {
    id: "background",
    title: "后台模式",
    tag: "不抢鼠标",
    desc: "优先走系统接口操作，尽量不占用你手里的真鼠标。",
  },
];

const MODEL_PRESETS = [
  { id: "openai:gpt-6.1-terra", label: "GPT-6.1 Terra", desc: "默认 · 原生看屏操控" },
  { id: "openai:gpt-6-luna", label: "GPT-6 Luna", desc: "极速响应 · 更省额度" },
  { id: "openai:gpt-6.2-sol", label: "GPT-6.2 Sol", desc: "综合均衡 · 复杂办公" },
  { id: "openai:gpt-6.3-astra", label: "GPT-6.3 Astra", desc: "旗舰深度推理" },
] as const;

const VENDOR_SHORT_LABELS: Record<string, string> = {
  openai: "OpenAI（推荐）",
  gemini: "Google Gemini",
  anthropic: "Claude",
  openrouter: "OpenRouter",
};

const KIND_LABELS: Record<TimelineEntry["kind"], string> = {
  user: "我说",
  say: "回复",
  command: "动作",
  safety: "安全",
  error: "报错",
  system: "系统",
};

function formatTimeShort(tsSec: number): string {
  try {
    const d = new Date(tsSec > 1e11 ? tsSec : tsSec * 1000);
    return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false });
  } catch {
    return "";
  }
}

const ToggleSwitch: React.FC<{
  checked: boolean;
  label: string;
  onChange: (next: boolean) => void;
}> = ({ checked, label, onChange }) => (
  <button
    type="button"
    role="switch"
    aria-checked={checked}
    aria-label={label}
    className={`sd-toggle ${checked ? "is-on" : ""}`}
    onClick={() => onChange(!checked)}
  >
    <span className="sd-toggle-thumb" />
  </button>
);

const DrawerSection: React.FC<{
  title: string;
  badge?: string;
  open: boolean;
  onToggle: () => void;
  children: React.ReactNode;
}> = ({ title, badge, open, onToggle, children }) => (
  <div className="sd-row-col sd-row-divider">
    <button
      type="button"
      className="sd-advanced-toggle"
      aria-expanded={open}
      onClick={onToggle}
    >
      <span className="sd-drawer-title">
        <span>{open ? "▾" : "▸"}</span>
        <span>{title}</span>
        {badge && <span className="sd-badge-optional">{badge}</span>}
      </span>
      <span className="sd-muted">{open ? "收起" : "展开"}</span>
    </button>
    {open && <div className="sd-advanced-panel">{children}</div>}
  </div>
);

export const SkydiveSettings: React.FC<SkydiveSettingsProps> = ({
  activeSection,
  onSectionChange,
  connection,
  connectionDetail,
  brainUrl,
  remoteToken,
  preferences,
  dockPosition,
  replyStyle,
  replySize,
  replyOpacity,
  captureShield,
  theme,
  runtime,
  brainProcess,
  nativeAgent,
  savedKeys,
  appNotes,
  updateTokenSaved,
  updateInfo,
  checkingUpdate,
  installingUpdate,
  updateProgress,
  updateError,
  timeline,
  routines,
  schedules,
  canSaveLastRoutine,
  lastRoutineTitle,
  memorySnapshot,
  workspaceSnapshot,
  demoRecording,
  onClose,
  onUpdatePreferences,
  onDockPositionChange,
  onReplyStyleChange,
  onReplySizeChange,
  onReplyOpacityChange,
  onCaptureShieldChange,
  onLaunchCleanBrowser,
  onResetCleanBrowser,
  onSaveLastRoutine,
  onDeleteRoutine,
  onSaveSchedule,
  onToggleSchedule,
  onDeleteSchedule,
  onRunScheduleNow,
  onRefreshMemory,
  onForgetMemory,
  onRefreshWorkspace,
  onWriteWorkspaceFile,
  onDeleteWorkspaceFile,
  onDeleteRecording,
  onOpenLocalPath,
  onRelaunchAdmin,
  onStartDemo,
  onStopDemo,
  onClearTimeline,
  onResetMemory,
  onToggleTheme,
  onBrainUrlChange,
  onRemoteTokenChange,
  onConnectToggle,
  onSendInstant,
  onStartLocalBrain,
  onStopLocalBrain,
  onStartNativeAgent,
  onStopNativeAgent,
  onSaveKey,
  onDeleteKey,
  onAddAppNote,
  onRemoveAppNote,
  onOpenReleases,
  onOpenTokenPage,
  onCheckUpdate,
  onInstallUpdate,
  onSaveUpdateToken,
  onDeleteUpdateToken,
  onReopenOnboarding,
}) => {
  // Collapsible drawers — all non-essential / advanced panels start collapsed by default!
  const [openHabits, setOpenHabits] = useState(false);
  const [openAutomation, setOpenAutomation] = useState(false);
  const [openMemory, setOpenMemory] = useState(false);
  const [openVoiceTune, setOpenVoiceTune] = useState(false);
  const [openSandbox, setOpenSandbox] = useState(false);
  const [openWorkspace, setOpenWorkspace] = useState(false);
  const [openDeveloper, setOpenDeveloper] = useState(false);

  const [logNotice, setLogNotice] = useState("");
  const [customCageInput, setCustomCageInput] = useState("");
  const [cleanBrowserUrl, setCleanBrowserUrl] = useState("");
  const [sandboxMsg, setSandboxMsg] = useState("");
  const [launchingBrowser, setLaunchingBrowser] = useState(false);
  const [maskedAppsInput, setMaskedAppsInput] = useState(preferences.privacy_masked_apps ?? "");
  const [routineNameInput, setRoutineNameInput] = useState("");
  const [routineMsg, setRoutineMsg] = useState("");
  const [schedCommandInput, setSchedCommandInput] = useState("");
  const [schedKind, setSchedKind] = useState<ScheduleKind>("daily");
  const [schedTime, setSchedTime] = useState("09:00");
  const [schedIntervalMin, setSchedIntervalMin] = useState(60);
  const [schedWeekday, setSchedWeekday] = useState(0);
  const [schedDelayMin, setSchedDelayMin] = useState(30);
  const [schedMsg, setSchedMsg] = useState("");
  const [memoryMsg, setMemoryMsg] = useState("");
  const [expandedMemApp, setExpandedMemApp] = useState<string | null>(null);
  const [wsFilePath, setWsFilePath] = useState("");
  const [wsFileContent, setWsFileContent] = useState("");
  const [wsMsg, setWsMsg] = useState("");
  const [elevating, setElevating] = useState(false);
  const [pairNotice, setPairNotice] = useState("");
  const [providerInput, setProviderInput] = useState("");
  const [privateApp, setPrivateApp] = useState("");
  const [keyVendor, setKeyVendor] = useState(SUPPORTED_VENDORS[0].vendor);
  const [keySecret, setKeySecret] = useState("");
  const [vaultMessage, setVaultMessage] = useState("");
  const [noteApp, setNoteApp] = useState("");
  const [noteLine, setNoteLine] = useState("");
  const [noteMsg, setNoteMsg] = useState("");
  const [updateTokenInput, setUpdateTokenInput] = useState("");
  const [showTokenForm, setShowTokenForm] = useState(false);
  const [updateTokenMsg, setUpdateTokenMsg] = useState("");

  const hasSavedKey = savedKeys.some((k) => k.saved);
  const currentProvider = brainProcess?.provider || "openai:gpt-6.1-terra";
  const displayList =
    memorySnapshot?.displays && memorySnapshot.displays.length > 0 ? memorySnapshot.displays : [];

  const handleCopyPairing = async () => {
    if (!remoteToken.trim()) {
      setPairNotice("请先填入远程访问令牌（启动时加 --generate-token）");
      return;
    }
    const origin =
      typeof window !== "undefined" && window.location.origin.startsWith("http")
        ? window.location.origin
        : "http://127.0.0.1:5173";
    const link = buildPairingUrl(origin, brainUrl, remoteToken);
    try {
      await navigator.clipboard.writeText(link);
      setPairNotice("已复制手机配对链接");
    } catch {
      setPairNotice(link);
    }
  };

  const handleSaveVaultKey = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!keySecret.trim()) return;
    setVaultMessage("");
    try {
      await onSaveKey(keyVendor, keySecret.trim());
      setKeySecret("");
      setVaultMessage("已加密存入本机 Windows 凭据管理器（界面不保留明文）");
    } catch (err) {
      setVaultMessage(err instanceof Error ? err.message : String(err));
    }
  };

  const handleTryExample = (command: string) => {
    onSendInstant(command);
    onClose();
  };

  const handleQuickCleanBrowser = async () => {
    setLaunchingBrowser(true);
    setSandboxMsg("");
    try {
      await onLaunchCleanBrowser(cleanBrowserUrl.trim() || undefined, true);
      setSandboxMsg("已启动干净浏览器分身，并自动开启单软件锁笼。");
    } catch (err) {
      setSandboxMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setLaunchingBrowser(false);
    }
  };

  const handleExportLogs = async () => {
    const displayInfo =
      displayList.length > 0
        ? ` · 显示器=${displayList.length}块[${displayList
            .map(
              (d) =>
                `#${d.display_id}${d.is_main ? "主" : "副"}:${d.width_px}x${d.height_px}@${Math.round(
                  (d.dpi_scale || 1) * 100,
                )}%(${d.aspect_label}->${d.capture_w}x${d.capture_h})`,
            )
            .join(", ")}] · 目标屏=${preferences.target_display || "自动"}`
        : "";
    const header = `VoxPilot v${runtime.appVersion} (${runtime.os}) · 模式=${preferences.mode} · 模型=${currentProvider} · 连接=${connection}${displayInfo}`;
    const body = [
      header,
      `导出时间：${new Date().toISOString()}`,
      `本机盘点：软件 ${memorySnapshot?.apps_count ?? 0} 个 · 磁盘 ${memorySnapshot?.drives?.length ?? 0} 个`,
      "--- 运行记录（已脱敏）---",
      ...(timeline.length > 0
        ? timeline.slice(-120).map((item) => {
            const t = formatTimeShort(item.ts);
            const lbl = KIND_LABELS[item.kind] ?? item.kind;
            return `[${t}] [${lbl}] ${item.title}${item.detail ? ` (${item.detail})` : ""}`;
          })
        : ["(暂无运行记录)"]),
    ].join("\n");

    let downloaded = false;
    try {
      const blob = new Blob([body], { type: "text/plain;charset=utf-8" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      const stamp = new Date().toISOString().replace(/[:T]/g, "-").slice(0, 16);
      a.href = url;
      a.download = `voxpilot-diagnostics-${stamp}.txt`;
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      URL.revokeObjectURL(url);
      downloaded = true;
    } catch {
      downloaded = false;
    }

    let copied = false;
    try {
      await navigator.clipboard.writeText(body);
      copied = true;
    } catch {
      copied = false;
    }

    if (downloaded && copied) {
      setLogNotice("已导出诊断日志文件并同步复制到剪贴板，可直接发送给研发方排查。");
    } else if (copied) {
      setLogNotice("已复制完整诊断日志到剪贴板，可直接粘贴发给研发方排查。");
    } else if (downloaded) {
      setLogNotice("已导出诊断日志文件（.txt），可直接发给研发方排查。");
    } else {
      setLogNotice("导出失败，请检查剪贴板或下载权限。");
    }
  };

  const recentAppsAdded = memorySnapshot?.recent_added_apps ?? [];
  const recentAppsRemoved = memorySnapshot?.recent_removed_apps ?? [];
  const recentDisplayChanges = memorySnapshot?.display_changes ?? [];
  const hasRecentAssetChange =
    recentAppsAdded.length > 0 || recentAppsRemoved.length > 0 || recentDisplayChanges.length > 0;

  return (
    <div className="sd-settings-card" role="dialog" aria-label="VoxPilot 设置">
      {/* Header: 3 streamlined tabs */}
      <div className="sd-settings-head">
        <div className="sd-settings-tabs" role="tablist">
          <button
            type="button"
            role="tab"
            aria-selected={activeSection === "general"}
            className={`sd-subtab ${activeSection === "general" ? "is-active" : ""}`}
            onClick={() => onSectionChange("general")}
          >
            常用设置
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={activeSection === "model"}
            className={`sd-subtab ${activeSection === "model" ? "is-active" : ""}`}
            onClick={() => onSectionChange("model")}
          >
            模型与更新
            {(updateInfo?.updateAvailable || !hasSavedKey) && (
              <span className="sd-tab-dot" aria-hidden="true" />
            )}
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={activeSection === "advanced"}
            className={`sd-subtab ${activeSection === "advanced" ? "is-active" : ""}`}
            onClick={() => onSectionChange("advanced")}
          >
            高级与支持
          </button>
        </div>
        <button type="button" className="sd-text-btn" onClick={onClose}>
          完成
        </button>
      </div>

      {/* ================================================================= */}
      {/* TAB 1: 常用设置 (Daily Essentials + Machine Assets + Folded Extras) */}
      {/* ================================================================= */}
      {activeSection === "general" && (
        <div className="sd-settings-body">
          {/* Mandatory setup prompt when no API key is configured yet */}
          {!hasSavedKey && runtime.supportsCredentialVault && (
            <div className="sd-required-banner">
              <div className="sd-row-label">
                <div className="sd-inline-group">
                  <span className="sd-badge-required">必选</span>
                  <strong>尚未填写 OpenAI API 密钥</strong>
                </div>
                <span>保存密钥后即可开启语音看屏与自动操作</span>
              </div>
              <button
                type="button"
                className="sd-btn-primary"
                onClick={() => onSectionChange("model")}
              >
                去填写 →
              </button>
            </div>
          )}

          {/* Prominent Card: Local Machine Assets & Recent Changes */}
          <div className="sd-asset-card">
            <div className="sd-row-head">
              <div className="sd-inline-group">
                <strong>💻 本机资产与近期变化</strong>
                <span className="sd-muted">
                  闲时每 {memorySnapshot?.auto_refresh_hours ?? 3.5}h 自动巡检
                </span>
              </div>
              <button
                type="button"
                className="sd-btn-ghost"
                style={{ padding: "3px 9px", fontSize: 11.5 }}
                disabled={connection !== "connected"}
                onClick={() => {
                  onRefreshMemory();
                  setMemoryMsg("正在重新盘点本机软件、显示器拓扑与磁盘目录…");
                }}
              >
                重新盘点
              </button>
            </div>
            <div className="sd-asset-stats">
              <span className="sd-asset-pill">
                软件 <strong>{memorySnapshot?.apps_count ?? 0}</strong>
              </span>
              <span className="sd-asset-pill">
                显示器 <strong>{memorySnapshot?.display_count ?? (displayList.length || 1)}</strong>
              </span>
              <span className="sd-asset-pill">
                磁盘 <strong>{memorySnapshot?.drives?.length ?? 0}</strong>
              </span>
              <span className="sd-asset-pill">
                备用收藏夹 <strong>{memorySnapshot?.bookmarks_count ?? 0}</strong>
              </span>
            </div>
            {displayList.length > 0 && (
              <div className="sd-chip-row">
                {displayList.map((d) => (
                  <span key={d.display_id} className="sd-display-tag">
                    {`屏#${d.display_id}${d.is_main ? "主" : "副"} · ${d.width_px}×${d.height_px} ${Math.round(
                      (d.dpi_scale || 1) * 100,
                    )}%${d.is_4k ? " 4K" : ""}${d.aspect_label ? ` ${d.aspect_label}` : ""}`}
                  </span>
                ))}
              </div>
            )}
            {hasRecentAssetChange ? (
              <div className="sd-asset-changes">
                {(recentAppsAdded.length > 0 || recentAppsRemoved.length > 0) && (
                  <div>
                    近期软件变化：
                    {recentAppsAdded.length > 0 && `新装 ${recentAppsAdded.slice(0, 5).join("、")}`}
                    {recentAppsAdded.length > 0 && recentAppsRemoved.length > 0 && "；"}
                    {recentAppsRemoved.length > 0 && `卸载 ${recentAppsRemoved.slice(0, 5).join("、")}`}
                  </div>
                )}
                {recentDisplayChanges.length > 0 && (
                  <div>近期屏幕变化：{recentDisplayChanges.slice(0, 3).join("；")}</div>
                )}
              </div>
            ) : (
              <div className="sd-hint">
                近期无软硬件增减变动（语音点名时优先匹配本机已装软件，未安装再查网页）。
              </div>
            )}
            {memoryMsg && <div className="sd-hint">{memoryMsg}</div>}
          </div>

          {/* 1. Operating Mode: Clear A/B Choice Cards */}
          <div className="sd-row-col">
            <div className="sd-row-head">
              <strong>运行模式</strong>
              <span className="sd-muted">二选一 · 随时可切</span>
            </div>
            <div className="sd-choice-grid cols-2" role="radiogroup" aria-label="运行模式">
              {MODES.map((m) => {
                const active = preferences.mode === m.id;
                return (
                  <button
                    key={m.id}
                    type="button"
                    role="radio"
                    aria-checked={active}
                    className={`sd-choice-card ${active ? "is-active" : ""}`}
                    onClick={() => onUpdatePreferences({ mode: m.id })}
                  >
                    <div className="sd-choice-card-head">
                      <strong>{m.title}</strong>
                      <span className="sd-choice-tag">{active ? "当前" : m.tag}</span>
                    </div>
                    <span className="sd-choice-desc">{m.desc}</span>
                  </button>
                );
              })}
            </div>
          </div>

          {/* 2. Multi-Monitor Field of View: Visible Options (no dropdown!) */}
          <div className="sd-row-col sd-row-divider">
            <div className="sd-row-head">
              <strong>操作屏幕视野</strong>
              <span className="sd-muted">语音也可说「切到副屏 / 自动跟随屏幕」</span>
            </div>
            <div className="sd-chip-row" role="radiogroup" aria-label="多屏操作视野">
              <button
                type="button"
                role="radio"
                aria-checked={(preferences.target_display ?? 0) === 0}
                className={`sd-chip ${(preferences.target_display ?? 0) === 0 ? "is-active" : ""}`}
                onClick={() => onUpdatePreferences({ target_display: 0 })}
              >
                自动跟随活动屏（推荐）
              </button>
              {(displayList.length > 0
                ? displayList
                : [
                    { display_id: 1, is_main: true, width_px: 0, height_px: 0, dpi_scale: 1, aspect_label: "", capture_w: 0, capture_h: 0, x: 0, y: 0 },
                    { display_id: 2, is_main: false, width_px: 0, height_px: 0, dpi_scale: 1, aspect_label: "", capture_w: 0, capture_h: 0, x: 0, y: 0 },
                  ]
              ).map((d) => {
                const active = (preferences.target_display ?? 0) === d.display_id;
                return (
                  <button
                    key={d.display_id}
                    type="button"
                    role="radio"
                    aria-checked={active}
                    className={`sd-chip ${active ? "is-active" : ""}`}
                    onClick={() => onUpdatePreferences({ target_display: d.display_id })}
                  >
                    {`屏幕 #${d.display_id}（${d.is_main ? "主屏" : "副屏"}）${
                      d.width_px > 0 ? ` ${d.width_px}×${d.height_px}` : ""
                    }`}
                  </button>
                );
              })}
            </div>
          </div>

          {/* 3. Appearance & Reply Text Box (all visible A/B/C pills, ZERO dropdowns) */}
          <div className="sd-row-col sd-row-divider">
            <div className="sd-group-title">外观与悬浮文字框</div>

            <div className="sd-row">
              <div className="sd-row-label">
                <strong>顶部悬浮位置</strong>
              </div>
              <div className="sd-seg" role="radiogroup" aria-label="顶部悬浮位置">
                {(
                  [
                    ["left", "左上"],
                    ["center", "居中"],
                    ["right", "右上"],
                  ] as const
                ).map(([val, label]) => (
                  <button
                    key={val}
                    type="button"
                    role="radio"
                    aria-checked={dockPosition === val}
                    className={`sd-seg-btn ${dockPosition === val ? "is-active" : ""}`}
                    onClick={() => onDockPositionChange(val)}
                  >
                    {label}
                  </button>
                ))}
              </div>
            </div>

            <div className="sd-row">
              <div className="sd-row-label">
                <strong>界面主题</strong>
              </div>
              <div className="sd-seg" role="radiogroup" aria-label="界面主题">
                <button
                  type="button"
                  role="radio"
                  aria-checked={theme === "light"}
                  className={`sd-seg-btn ${theme === "light" ? "is-active" : ""}`}
                  onClick={() => {
                    if (theme !== "light") onToggleTheme();
                  }}
                >
                  浅色
                </button>
                <button
                  type="button"
                  role="radio"
                  aria-checked={theme === "dark"}
                  className={`sd-seg-btn ${theme === "dark" ? "is-active" : ""}`}
                  onClick={() => {
                    if (theme !== "dark") onToggleTheme();
                  }}
                >
                  深色
                </button>
              </div>
            </div>

            <div className="sd-row">
              <div className="sd-row-label">
                <strong>文字框配色</strong>
              </div>
              <div className="sd-seg" role="radiogroup" aria-label="文字框配色">
                {(
                  [
                    ["glass", "浅色磨砂"],
                    ["dark", "深色高对比"],
                    ["accent", "琥珀强调"],
                  ] as const
                ).map(([val, label]) => (
                  <button
                    key={val}
                    type="button"
                    role="radio"
                    aria-checked={replyStyle === val}
                    className={`sd-seg-btn ${replyStyle === val ? "is-active" : ""}`}
                    onClick={() => onReplyStyleChange(val)}
                  >
                    {label}
                  </button>
                ))}
              </div>
            </div>

            <div className="sd-row">
              <div className="sd-row-label">
                <strong>文字框字号</strong>
              </div>
              <div className="sd-seg" role="radiogroup" aria-label="文字框字号">
                {(
                  [
                    ["normal", "标准"],
                    ["large", "大字号"],
                  ] as const
                ).map(([val, label]) => (
                  <button
                    key={val}
                    type="button"
                    role="radio"
                    aria-checked={replySize === val}
                    className={`sd-seg-btn ${replySize === val ? "is-active" : ""}`}
                    onClick={() => onReplySizeChange(val)}
                  >
                    {label}
                  </button>
                ))}
              </div>
            </div>

            <div className="sd-row-col" style={{ marginTop: 2 }}>
              <div className="sd-row-head">
                <strong>文字框透明度</strong>
                <span className="sd-ok">{replyOpacity}%（30% 通透 — 100% 实心 · 鼠标可穿透）</span>
              </div>
              <div className="sd-opacity-wrap">
                <div className="sd-opacity-slider-row">
                  <span className="sd-muted">30%</span>
                  <input
                    className="sd-opacity-slider"
                    type="range"
                    min={30}
                    max={100}
                    step={10}
                    value={replyOpacity}
                    aria-label="文字显示框透明度"
                    onChange={(e) => onReplyOpacityChange(Number(e.target.value))}
                  />
                  <span className="sd-muted">100%</span>
                </div>
                <div className="sd-opacity-steps" role="group" aria-label="透明度快捷档位">
                  {REPLY_OPACITY_STEPS.map((pct) => (
                    <button
                      key={pct}
                      type="button"
                      className={`sd-opacity-step ${replyOpacity === pct ? "is-active" : ""}`}
                      onClick={() => onReplyOpacityChange(pct)}
                    >
                      {pct}%
                    </button>
                  ))}
                </div>
                <div className="sd-opacity-preview-bg">
                  <div
                    className={`sd-reply-bubble is-style-${replyStyle} is-size-${replySize}`}
                    style={{ "--sd-reply-alpha": replyOpacity / 100 } as React.CSSProperties}
                  >
                    <span className="sd-reply-text">
                      预览效果：听到「在桌面新建一个 txt 文档」，正在为你执行…
                    </span>
                  </div>
                </div>
              </div>
            </div>
          </div>

          {/* 4. Mandatory Non-Disableable Safety Shield Banner */}
          <div className="sd-shield-banner">
            <div className="sd-row-head">
              <strong>🛡️ 安全与隐私护盾</strong>
              <span className="sd-key-pill is-saved">强制开启 · 不可关闭</span>
            </div>
            <div className="sd-hint">
              发消息 / 付款 / 删文件前红框暂停审核 · 密码框发给 AI 前本地自动涂黑 · 窗口切屏防越界保护与自动鼠标穿透，默认始终生效。
            </div>
          </div>

          {/* 5. Folded Optional Drawer: Habits & Speed */}
          <DrawerSection
            title="操作习惯与速度"
            badge="可选 · 默认即可"
            open={openHabits}
            onToggle={() => setOpenHabits((v) => !v)}
          >
            <div className="sd-row">
              <div className="sd-row-label">
                <strong>思考速度</strong>
                <span>标准更稳准，极速响应更快</span>
              </div>
              <div className="sd-seg" role="radiogroup" aria-label="思考速度">
                {(
                  [
                    ["default", "标准思考"],
                    ["fastest", "极速思考"],
                  ] as const
                ).map(([val, label]) => (
                  <button
                    key={val}
                    type="button"
                    role="radio"
                    aria-checked={preferences.model_speed === val}
                    className={`sd-seg-btn ${preferences.model_speed === val ? "is-active" : ""}`}
                    onClick={() => onUpdatePreferences({ model_speed: val as ModelSpeed })}
                  >
                    {label}
                  </button>
                ))}
              </div>
            </div>

            <div className="sd-row">
              <div className="sd-row-label">
                <strong>鼠标移动速度</strong>
                <span>调慢更容易看清 AI 点哪里</span>
              </div>
              <div className="sd-seg" role="radiogroup" aria-label="鼠标速度">
                {(
                  [
                    ["deliberate", "慢速"],
                    ["balanced", "标准"],
                    ["fast", "快速"],
                  ] as const
                ).map(([val, label]) => (
                  <button
                    key={val}
                    type="button"
                    role="radio"
                    aria-checked={preferences.mouse_speed === val}
                    className={`sd-seg-btn ${preferences.mouse_speed === val ? "is-active" : ""}`}
                    onClick={() => onUpdatePreferences({ mouse_speed: val as MouseSpeed })}
                  >
                    {label}
                  </button>
                ))}
              </div>
            </div>

            <div className="sd-row-col">
              <div className="sd-row-head">
                <strong>长期偏好指令</strong>
                <span className="sd-muted">可选 · 每次对话都遵循</span>
              </div>
              <textarea
                className="sd-textarea"
                rows={2}
                value={preferences.custom_instructions}
                onChange={(e) => onUpdatePreferences({ custom_instructions: e.target.value })}
                placeholder="例如：默认用中文简洁回复；优先用 Edge 打开网页。"
              />
            </div>

            <div className="sd-row-col sd-row-divider">
              <div className="sd-row-head">
                <strong>分软件专属规则</strong>
                <span className="sd-muted">仅在该软件内生效</span>
              </div>
              <form
                className="sd-inline-group"
                onSubmit={async (e) => {
                  e.preventDefault();
                  if (!noteApp.trim() || !noteLine.trim()) return;
                  try {
                    await onAddAppNote(noteApp.trim(), noteLine.trim());
                    setNoteLine("");
                    setNoteMsg(`已为「${noteApp.trim()}」添加专属规则`);
                  } catch (err) {
                    setNoteMsg(err instanceof Error ? err.message : String(err));
                  }
                }}
              >
                <input
                  className="sd-field"
                  style={{ maxWidth: 100 }}
                  type="text"
                  value={noteApp}
                  onChange={(e) => setNoteApp(e.target.value)}
                  placeholder="软件名"
                />
                <input
                  className="sd-field"
                  type="text"
                  value={noteLine}
                  onChange={(e) => setNoteLine(e.target.value)}
                  placeholder="规则（如 发消息前先暂停问我）"
                />
                <button type="submit" className="sd-btn-ghost" disabled={!runtime.supportsNativeBrain}>
                  添加
                </button>
              </form>
              {noteMsg && <div className="sd-hint">{noteMsg}</div>}
              {appNotes.length > 0 && (
                <div className="sd-chip-row">
                  {appNotes.map((entry) => (
                    <span key={entry.app} className="sd-key-pill is-saved">
                      {entry.app}：{entry.lines.join("；")}
                      <button
                        type="button"
                        className="sd-key-del"
                        title={`删除 ${entry.app} 的全部规则`}
                        onClick={() => void onRemoveAppNote(entry.app)}
                      >
                        ×
                      </button>
                    </span>
                  ))}
                </div>
              )}
            </div>
          </DrawerSection>

          {/* 6. Folded Optional Drawer: Saved Routines & Scheduled Tasks */}
          <DrawerSection
            title="快捷剧本与定时任务"
            badge={`可选 · ${routines.length} 剧本 · ${schedules.length} 定时`}
            open={openAutomation}
            onToggle={() => setOpenAutomation((v) => !v)}
          >
            <div className="sd-row-col">
              <div className="sd-row-head">
                <strong>常用快捷剧本（0 费用本地回放）</strong>
                <button
                  type="button"
                  className={demoRecording ? "sd-btn-danger" : "sd-btn-ghost"}
                  disabled={connection !== "connected"}
                  onClick={() =>
                    demoRecording
                      ? onStopDemo(routineNameInput.trim() || undefined)
                      : onStartDemo(routineNameInput.trim() || undefined)
                  }
                >
                  {demoRecording ? "停止并保存示范" : "🎬 我做一遍你看"}
                </button>
              </div>
              <div className="sd-hint">日常对话中自动积累的快捷步骤可在此按需试跑或删除。</div>
              <form
                className="sd-inline-group"
                onSubmit={(e) => {
                  e.preventDefault();
                  onSaveLastRoutine(routineNameInput.trim() || undefined);
                  setRoutineNameInput("");
                  setRoutineMsg("已将最近一次成功任务保存为本地快捷剧本！");
                }}
              >
                <input
                  className="sd-field"
                  type="text"
                  value={routineNameInput}
                  onChange={(e) => setRoutineNameInput(e.target.value)}
                  placeholder={
                    canSaveLastRoutine
                      ? `剧本名（默认：${lastRoutineTitle || "最近任务"}）`
                      : "完成一次任务后可一键存为剧本"
                  }
                  disabled={!canSaveLastRoutine}
                />
                <button type="submit" className="sd-btn-primary" disabled={!canSaveLastRoutine}>
                  存上次任务
                </button>
              </form>
              {routineMsg && <div className="sd-hint">{routineMsg}</div>}
              {routines.length > 0 && (
                <div className="sd-routine-list">
                  {routines.map((rt) => (
                    <div key={rt.name} className="sd-routine-item">
                      <div className="sd-row-label">
                        <strong>⚡ {rt.name}</strong>
                        <span>
                          共 {rt.steps.length} 步 · 已回放 {rt.run_count ?? 0} 次
                        </span>
                      </div>
                      <div className="sd-inline-group">
                        <button
                          type="button"
                          className="sd-btn-ghost"
                          onClick={() => {
                            onSendInstant(rt.triggers[0] || rt.name);
                            onClose();
                          }}
                        >
                          运行
                        </button>
                        <button
                          type="button"
                          className="sd-btn-danger-link"
                          onClick={() => onDeleteRoutine(rt.name)}
                        >
                          删除
                        </button>
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>

            <div className="sd-row-col sd-row-divider">
              <div className="sd-row-head">
                <strong>⏰ 定时触发任务</strong>
                <span className="sd-muted">{schedules.length} 个</span>
              </div>
              <form
                className="sd-row-col"
                style={{ gap: 8 }}
                onSubmit={(e) => {
                  e.preventDefault();
                  const cmd = schedCommandInput.trim();
                  if (!cmd) {
                    setSchedMsg("请先填写到点后要执行的指令。");
                    return;
                  }
                  onSaveSchedule({
                    command: cmd,
                    kind: schedKind,
                    time_hhmm: schedTime || "09:00",
                    interval_min: schedIntervalMin,
                    weekday: schedWeekday,
                    delay_min: schedKind === "once" ? schedDelayMin : 0,
                    enabled: true,
                  });
                  setSchedCommandInput("");
                  setSchedMsg("✓ 已添加定时任务，到点后自动触发。");
                }}
              >
                <input
                  className="sd-field"
                  type="text"
                  value={schedCommandInput}
                  onChange={(e) => setSchedCommandInput(e.target.value)}
                  placeholder="到点执行的指令（如：查看剩余额度 / 整理下载文件夹）"
                />
                {/* Frequency choice pills (no dropdown) */}
                <div className="sd-chip-row" role="radiogroup" aria-label="定时频率">
                  {(
                    [
                      ["daily", "每天定时"],
                      ["interval", "间隔循环"],
                      ["weekly", "每周定时"],
                      ["once", "单次倒计时"],
                    ] as const
                  ).map(([val, label]) => (
                    <button
                      key={val}
                      type="button"
                      role="radio"
                      aria-checked={schedKind === val}
                      className={`sd-chip ${schedKind === val ? "is-active" : ""}`}
                      onClick={() => setSchedKind(val)}
                    >
                      {label}
                    </button>
                  ))}
                </div>
                {schedKind === "weekly" && (
                  <div className="sd-chip-row" role="radiogroup" aria-label="星期几">
                    {["周一", "周二", "周三", "周四", "周五", "周六", "周日"].map((label, idx) => (
                      <button
                        key={label}
                        type="button"
                        role="radio"
                        aria-checked={schedWeekday === idx}
                        className={`sd-chip ${schedWeekday === idx ? "is-active" : ""}`}
                        onClick={() => setSchedWeekday(idx)}
                      >
                        {label}
                      </button>
                    ))}
                  </div>
                )}
                {schedKind === "interval" && (
                  <div className="sd-chip-row" role="radiogroup" aria-label="重复间隔">
                    {(
                      [
                        [15, "15分"],
                        [30, "30分"],
                        [60, "1小时"],
                        [120, "2小时"],
                        [240, "4小时"],
                        [720, "12小时"],
                      ] as const
                    ).map(([mins, label]) => (
                      <button
                        key={mins}
                        type="button"
                        role="radio"
                        aria-checked={schedIntervalMin === mins}
                        className={`sd-chip ${schedIntervalMin === mins ? "is-active" : ""}`}
                        onClick={() => setSchedIntervalMin(mins)}
                      >
                        每 {label}
                      </button>
                    ))}
                  </div>
                )}
                {schedKind === "once" && (
                  <div className="sd-chip-row" role="radiogroup" aria-label="倒计时时长">
                    {(
                      [
                        [15, "15分钟后"],
                        [30, "30分钟后"],
                        [60, "1小时后"],
                        [120, "2小时后"],
                        [0, "指定时刻"],
                      ] as const
                    ).map(([mins, label]) => (
                      <button
                        key={mins}
                        type="button"
                        role="radio"
                        aria-checked={schedDelayMin === mins}
                        className={`sd-chip ${schedDelayMin === mins ? "is-active" : ""}`}
                        onClick={() => setSchedDelayMin(mins)}
                      >
                        {label}
                      </button>
                    ))}
                  </div>
                )}
                <div className="sd-inline-group">
                  {(schedKind === "daily" || schedKind === "weekly" || (schedKind === "once" && schedDelayMin === 0)) && (
                    <input
                      className="sd-field"
                      style={{ maxWidth: 120 }}
                      type="time"
                      value={schedTime}
                      onChange={(e) => setSchedTime(e.target.value)}
                      aria-label="触发时间"
                    />
                  )}
                  <button
                    type="submit"
                    className="sd-btn-primary"
                    disabled={connection !== "connected" || !schedCommandInput.trim()}
                  >
                    添加定时
                  </button>
                </div>
              </form>
              {schedMsg && <div className="sd-hint">{schedMsg}</div>}
              {schedules.length > 0 && (
                <div className="sd-routine-list">
                  {schedules.map((sc) => (
                    <div key={sc.id} className="sd-routine-item">
                      <div className="sd-row-label">
                        <strong>
                          ⏰ {sc.name} · {sc.schedule_label || sc.kind}
                        </strong>
                        <span>
                          {sc.enabled ? `下次：${sc.next_run_text || "即将"}` : "已暂停"}
                          {sc.run_count > 0 ? ` · 已运行 ${sc.run_count} 次` : ""}
                        </span>
                      </div>
                      <div className="sd-inline-group">
                        <ToggleSwitch
                          checked={sc.enabled}
                          label={`启用定时任务 ${sc.name}`}
                          onChange={(next) => onToggleSchedule(sc.id, next)}
                        />
                        <button
                          type="button"
                          className="sd-btn-ghost"
                          disabled={connection !== "connected"}
                          onClick={() => onRunScheduleNow(sc.id)}
                        >
                          试跑
                        </button>
                        <button
                          type="button"
                          className="sd-btn-danger-link"
                          onClick={() => onDeleteSchedule(sc.id)}
                        >
                          删除
                        </button>
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </DrawerSection>

          {/* 7. Folded Drawer: Local Habit & Learned Experience Memory */}
          <DrawerSection
            title="本地习惯与软件经验记忆"
            badge={`自动学习 · ${(memorySnapshot?.frequent_apps?.length ?? 0) + (memorySnapshot?.learned_apps?.length ?? 0)} 条`}
            open={openMemory}
            onToggle={() => setOpenMemory((v) => !v)}
          >
            <div className="sd-row-head">
              <span className="sd-hint" style={{ margin: 0 }}>
                自动记住你的常用软件、口语别名与按钮经验（绝不记录密码与打字正文）。
              </span>
              {memorySnapshot &&
                (memorySnapshot.learned_apps.length > 0 ||
                  (memorySnapshot.frequent_apps?.length ?? 0) > 0 ||
                  (memorySnapshot.frequent_sites?.length ?? 0) > 0) && (
                  <button
                    type="button"
                    className="sd-btn-danger-link"
                    style={{ flexShrink: 0 }}
                    onClick={() => {
                      onForgetMemory(undefined, true);
                      setExpandedMemApp(null);
                      setMemoryMsg("已清空全部使用习惯与软件经验记忆。");
                    }}
                  >
                    清空全部
                  </button>
                )}
            </div>

            {memorySnapshot &&
            ((memorySnapshot.frequent_apps?.length ?? 0) > 0 ||
              (memorySnapshot.frequent_sites?.length ?? 0) > 0) ? (
              <div className="sd-row-col" style={{ gap: 4 }}>
                {(memorySnapshot.frequent_apps ?? []).slice(0, 8).map((item) => (
                  <div key={`app:${item.name}`} className="sd-list-head">
                    <span className="sd-hint" style={{ margin: 0 }}>
                      <strong style={{ color: "inherit" }}>📱 {item.name}</strong>
                      {` ×${item.use_count}次`}
                      {item.aliases && item.aliases.length > 0
                        ? `（${item.aliases.slice(0, 3).join(" / ")}）`
                        : ""}
                    </span>
                    <button
                      type="button"
                      className="sd-btn-danger-link"
                      onClick={() => {
                        onForgetMemory(item.name, false);
                        setMemoryMsg(`已忘掉「${item.name}」的习惯记录。`);
                      }}
                    >
                      忘掉
                    </button>
                  </div>
                ))}
                {(memorySnapshot.frequent_sites ?? []).slice(0, 5).map((item) => (
                  <div key={`site:${item.name}`} className="sd-list-head">
                    <span className="sd-hint" style={{ margin: 0 }}>
                      <strong style={{ color: "inherit" }}>🌐 {item.name}</strong>
                      {` ×${item.use_count}次`}
                    </span>
                    <button
                      type="button"
                      className="sd-btn-danger-link"
                      onClick={() => {
                        onForgetMemory(item.name, false);
                        setMemoryMsg(`已忘掉「${item.name}」的网站记录。`);
                      }}
                    >
                      忘掉
                    </button>
                  </div>
                ))}
              </div>
            ) : (
              <div className="sd-muted">尚无习惯记录，正常语音使用后会自动沉淀。</div>
            )}

            {memorySnapshot && memorySnapshot.learned_apps.length > 0 && (
              <div className="sd-routine-list">
                {memorySnapshot.learned_apps.slice(0, 10).map((item) => {
                  const open = expandedMemApp === item.app;
                  return (
                    <div key={item.app} className="sd-row-col sd-list-item">
                      <div className="sd-list-head">
                        <button
                          type="button"
                          className="sd-text-btn"
                          style={{ padding: 0, textAlign: "left" }}
                          onClick={() => setExpandedMemApp(open ? null : item.app)}
                        >
                          {open ? "▾" : "▸"} {item.display_name}
                        </button>
                        <div className="sd-inline-group">
                          <span className="sd-muted">
                            {item.controls_count} 控件 · {item.worked_count} 有效
                          </span>
                          <button
                            type="button"
                            className="sd-btn-danger-link"
                            onClick={() => {
                              onForgetMemory(item.app, false);
                              if (open) setExpandedMemApp(null);
                              setMemoryMsg(`已遗忘「${item.display_name}」的历史经验。`);
                            }}
                          >
                            忘掉
                          </button>
                        </div>
                      </div>
                      {open && (
                        <div className="sd-row-col" style={{ gap: 4, paddingTop: 4 }}>
                          {item.top_controls && item.top_controls.length > 0 && (
                            <div className="sd-hint">已探索控件：{item.top_controls.join("、")}</div>
                          )}
                          {item.top_worked && item.top_worked.length > 0 && (
                            <div className="sd-hint">亲测有效：{item.top_worked.join("；")}</div>
                          )}
                          {item.top_pitfalls && item.top_pitfalls.length > 0 && (
                            <div className="sd-hint">历史避雷：{item.top_pitfalls.join("；")}</div>
                          )}
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>
            )}
          </DrawerSection>
        </div>
      )}

      {/* ================================================================= */}
      {/* TAB 2: 模型与更新 (Mandatory API Key + Model Cards + Auto-Update)  */}
      {/* ================================================================= */}
      {activeSection === "model" && (
        <div className="sd-settings-body">
          {/* 1. Mandatory API Key */}
          <div className="sd-row-col">
            <div className="sd-row-head">
              <div className="sd-inline-group">
                <strong>API 密钥</strong>
                <span className={hasSavedKey ? "sd-key-pill is-saved" : "sd-badge-required"}>
                  {hasSavedKey ? "已配置" : "必选"}
                </span>
              </div>
              <span className="sd-muted">加密存于本机凭据库 · 不回显</span>
            </div>

            {/* Vendor A/B/C/D choice pills (no dropdown) */}
            <div className="sd-chip-row" role="radiogroup" aria-label="模型服务商">
              {SUPPORTED_VENDORS.map((v) => (
                <button
                  key={v.vendor}
                  type="button"
                  role="radio"
                  aria-checked={keyVendor === v.vendor}
                  className={`sd-chip ${keyVendor === v.vendor ? "is-active" : ""}`}
                  onClick={() => setKeyVendor(v.vendor)}
                >
                  {VENDOR_SHORT_LABELS[v.vendor] ?? v.label}
                </button>
              ))}
            </div>

            <form className="sd-inline-group" onSubmit={handleSaveVaultKey}>
              <input
                className="sd-field"
                type="password"
                value={keySecret}
                onChange={(e) => setKeySecret(e.target.value)}
                placeholder={`粘贴 ${VENDOR_SHORT_LABELS[keyVendor] ?? keyVendor} 官方 API Key`}
              />
              <button type="submit" className="sd-btn-primary" disabled={!runtime.supportsCredentialVault}>
                保存
              </button>
            </form>
            <div className="sd-chip-row">
              {savedKeys.map((k) => (
                <span key={k.vendor} className={`sd-key-pill ${k.saved ? "is-saved" : ""}`}>
                  {k.vendor}: {k.saved ? "已保存" : "未配置"}
                  {k.saved && runtime.supportsCredentialVault && (
                    <button
                      type="button"
                      className="sd-key-del"
                      onClick={() => void onDeleteKey(k.vendor)}
                      title={`删除 ${k.vendor} 密钥`}
                    >
                      ×
                    </button>
                  )}
                </span>
              ))}
            </div>
            {vaultMessage && <div className="sd-hint">{vaultMessage}</div>}
          </div>

          {/* 2. Primary Model Selection (Visible 2x2 Choice Cards) */}
          {runtime.supportsNativeBrain && (
            <div className="sd-row-col sd-row-divider">
              <div className="sd-row-head">
                <strong>主力视觉操控模型</strong>
                <span className={connection === "connected" ? "sd-ok" : "sd-muted"}>
                  {connection === "connected" ? "内置大脑已就绪" : connectionDetail || "未连接"}
                </span>
              </div>
              <div className="sd-choice-grid cols-2" role="radiogroup" aria-label="主力模型选择">
                {MODEL_PRESETS.map((m) => {
                  const active = currentProvider === m.id;
                  return (
                    <button
                      key={m.id}
                      type="button"
                      role="radio"
                      aria-checked={active}
                      className={`sd-choice-card ${active ? "is-active" : ""}`}
                      onClick={() => {
                        setProviderInput(m.id);
                        void onStartLocalBrain(m.id);
                      }}
                    >
                      <div className="sd-choice-card-head">
                        <strong>{m.label}</strong>
                        {active && <span className="sd-choice-tag">当前</span>}
                      </div>
                      <span className="sd-choice-desc">{m.desc}</span>
                    </button>
                  );
                })}
              </div>
            </div>
          )}

          {/* 3. Software Version & One-Click Incremental Update */}
          <div className="sd-row-col sd-row-divider">
            <div className="sd-row-head">
              <div className="sd-inline-group">
                <strong>软件版本 v{runtime.appVersion}</strong>
                {updateInfo?.updateAvailable && (
                  <span className="sd-update-badge">发现新版 v{updateInfo.latestVersion}</span>
                )}
              </div>
              <div className="sd-inline-group">
                <button
                  type="button"
                  className="sd-btn-ghost"
                  disabled={checkingUpdate || installingUpdate}
                  onClick={() => void onCheckUpdate()}
                >
                  {checkingUpdate ? "检查中…" : "检查更新"}
                </button>
                <button type="button" className="sd-btn-ghost" onClick={() => void onOpenReleases()}>
                  发布页
                </button>
              </div>
            </div>

            {runtime.supportsCredentialVault && (
              <div className={`sd-update-box ${updateInfo?.updateAvailable ? "is-available" : ""}`}>
                {updateInfo?.updateAvailable ? (
                  <>
                    <div className="sd-row-head">
                      <strong>{updateInfo.releaseName || `VoxPilot v${updateInfo.latestVersion}`}</strong>
                      {updateInfo.updateMode === "delta" ? (
                        <span className="sd-key-pill is-saved">
                          增量包{" "}
                          {updateInfo.deltaAssetSize >= 1024 * 1024
                            ? `${(updateInfo.deltaAssetSize / (1024 * 1024)).toFixed(1)} MB`
                            : `${Math.max(1, Math.round(updateInfo.deltaAssetSize / 1024))} KB`}
                        </span>
                      ) : (
                        updateInfo.assetSize > 0 && (
                          <span className="sd-muted">
                            完整包 {(updateInfo.assetSize / (1024 * 1024)).toFixed(1)} MB
                          </span>
                        )
                      )}
                    </div>
                    {updateInfo.message && <div className="sd-hint">{updateInfo.message}</div>}
                    {updateInfo.releaseNotes && (
                      <div className="sd-update-notes">{updateInfo.releaseNotes}</div>
                    )}
                    {installingUpdate && updateProgress && (
                      <>
                        <div className="sd-update-bar">
                          <div
                            className="sd-update-bar-fill"
                            style={{ width: `${Math.max(4, updateProgress.percent)}%` }}
                          />
                        </div>
                        <div className="sd-hint">
                          {updateProgress.stage === "connecting"
                            ? "正在连接安全下载通道…"
                            : updateProgress.stage === "verifying"
                              ? "下载完成，正在校验文件完整性…"
                              : updateProgress.stage === "installing"
                                ? "校验通过，正在自动应用更新并重启 VoxPilot…"
                                : `正在下载 ${updateProgress.percent}%（${(
                                    updateProgress.downloaded /
                                    (1024 * 1024)
                                  ).toFixed(1)} / ${(
                                    Math.max(updateProgress.total, updateProgress.downloaded) /
                                    (1024 * 1024)
                                  ).toFixed(1)} MB）`}
                        </div>
                      </>
                    )}
                    <div className="sd-inline-group">
                      <button
                        type="button"
                        className="sd-btn-primary"
                        disabled={
                          installingUpdate ||
                          !(updateInfo.deltaAssetApiUrl || updateInfo.assetApiUrl)
                        }
                        onClick={() => void onInstallUpdate()}
                      >
                        {installingUpdate
                          ? "正在自动升级…"
                          : updateInfo.updateMode === "delta"
                            ? `一键增量升级 v${updateInfo.latestVersion}`
                            : `一键下载并安装 v${updateInfo.latestVersion}`}
                      </button>
                    </div>
                  </>
                ) : (
                  <div className="sd-muted">
                    {updateInfo?.message || "已是最新或等待检测；启动时会自动静默检查新版本。"}
                  </div>
                )}

                {updateInfo?.needsToken && (
                  <div className="sd-hint">
                    遇到 GitHub 匿名限流，可在「高级与支持 → 开发者与远程连接」填入只读更新令牌。
                  </div>
                )}
                {updateError && <div className="sd-hint">{updateError}</div>}
              </div>
            )}
          </div>

          {/* 4. Folded Optional Drawer: Voice Engine & Transport Fine-Tuning */}
          {runtime.supportsNativeBrain && (
            <DrawerSection
              title="语音引擎与传输微调"
              badge="可选 · 默认自动"
              open={openVoiceTune}
              onToggle={() => setOpenVoiceTune((v) => !v)}
            >
              <div className="sd-row-col">
                <div className="sd-row-head">
                  <strong>实时语音引擎</strong>
                  <span className="sd-muted">自动模式失败时自动回退</span>
                </div>
                <div className="sd-chip-row" role="radiogroup" aria-label="实时语音引擎">
                  {(
                    [
                      ["auto", "自动（推荐）"],
                      ["gpt-live-1.2", "GPT-Live-1.2"],
                      ["gpt-realtime-2.1", "GPT-Realtime-2.1"],
                    ] as const
                  ).map(([val, label]) => (
                    <button
                      key={val}
                      type="button"
                      role="radio"
                      aria-checked={(preferences.live_engine ?? "auto") === val}
                      className={`sd-chip ${(preferences.live_engine ?? "auto") === val ? "is-active" : ""}`}
                      onClick={() => onUpdatePreferences({ live_engine: val as LiveEngine })}
                    >
                      {label}
                    </button>
                  ))}
                </div>
              </div>

              <div className="sd-row-col">
                <div className="sd-row-head">
                  <strong>实时音视频通道</strong>
                  <span className="sd-muted">企业代理网络可选 WebSocket</span>
                </div>
                <div className="sd-chip-row" role="radiogroup" aria-label="实时音视频通道">
                  {(
                    [
                      ["auto", "自动优选（推荐）"],
                      ["webrtc", "仅 WebRTC 直连"],
                      ["websocket", "仅 WebSocket 代理"],
                    ] as const
                  ).map(([val, label]) => (
                    <button
                      key={val}
                      type="button"
                      role="radio"
                      aria-checked={(preferences.live_transport ?? "auto") === val}
                      className={`sd-chip ${(preferences.live_transport ?? "auto") === val ? "is-active" : ""}`}
                      onClick={() => onUpdatePreferences({ live_transport: val as LiveTransport })}
                    >
                      {label}
                    </button>
                  ))}
                </div>
              </div>

              <div className="sd-row">
                <div className="sd-row-label">
                  <strong>静音自动过滤（省额度）</strong>
                  <span>不说话时不上传背景噪音音频</span>
                </div>
                <ToggleSwitch
                  checked={preferences.smart_vad !== false}
                  label="静音自动过滤"
                  onChange={(next) => onUpdatePreferences({ smart_vad: next })}
                />
              </div>
            </DrawerSection>
          )}
        </div>
      )}

      {/* ================================================================= */}
      {/* TAB 3: 高级与支持 (Quick Ref + 2-Button Diagnostics + Folded Tools) */}
      {/* ================================================================= */}
      {activeSection === "advanced" && (
        <div className="sd-settings-body">
          {/* 1. Rebuilt Compact Quick-Reference (replaces bloated Usage Guide) */}
          <div className="sd-row-col">
            <div className="sd-row-head">
              <strong>⚡ 极简速查</strong>
              <button type="button" className="sd-text-btn" onClick={onReopenOnboarding}>
                重新运行新手引导
              </button>
            </div>
            <div className="sd-quick-keys">
              <div className="sd-quick-key-item">
                <kbd className="sd-kbd">顶部麦克风 / Ctrl+D</kbd>
                <span>开始 / 停止语音</span>
              </div>
              <div className="sd-quick-key-item">
                <kbd className="sd-kbd">双击 Esc</kbd>
                <span>随时立即急停</span>
              </div>
              <div className="sd-quick-key-item">
                <kbd className="sd-kbd">鼠标穿透</kbd>
                <span>运行中不挡点击</span>
              </div>
            </div>
            <div className="sd-chip-row">
              {(
                [
                  ["桌面建 txt 文档", "在桌面建立一个 txt 文档"],
                  ["打开计算器算题", "打开计算器，帮我计算 123 × 456 等于多少"],
                  ["秒开本机记事本", "打开记事本"],
                  ["向下滚动", "向下滚动"],
                ] as const
              ).map(([label, cmd]) => (
                <button
                  key={label}
                  type="button"
                  className="sd-chip"
                  onClick={() => handleTryExample(cmd)}
                >
                  试说：「{label}」
                </button>
              ))}
            </div>
            <div className="sd-hint">
              口令小贴士：「向下滚动」= 滚轮平滑滚、「向下翻页」= 整页翻；任务中途可直接开口插话改要求。
            </div>
          </div>

          {/* 2. Streamlined Diagnostics Log Card — ONLY 2 buttons: Export & Clear */}
          <div className="sd-row-col sd-row-divider">
            <div className="sd-row">
              <div className="sd-row-label">
                <div className="sd-inline-group">
                  <strong>📋 运行诊断记录</strong>
                  <span className="sd-badge-optional">高级 · 已存 {timeline.length} 条</span>
                </div>
                <span>已自动脱敏；仅在遇到异常时导出发给研发方排查，日常无需操作</span>
              </div>
            </div>
            <div className="sd-inline-group">
              <button
                type="button"
                className="sd-btn-primary"
                onClick={() => void handleExportLogs()}
              >
                导出诊断日志
              </button>
              <button
                type="button"
                className="sd-btn-ghost"
                disabled={timeline.length === 0}
                onClick={() => {
                  onClearTimeline();
                  setLogNotice("已清除全部本地运行记录。");
                }}
              >
                清除记录
              </button>
            </div>
            {logNotice && <div className="sd-hint">{logNotice}</div>}
          </div>

          {/* 3. Folded Advanced Drawer: App Cage, Clean Browser, Extra Masking & UAC */}
          <DrawerSection
            title="单软件锁笼、干净浏览器与提权"
            badge="高级用户"
            open={openSandbox}
            onToggle={() => setOpenSandbox((v) => !v)}
          >
            <div className="sd-row-head">
              <strong>专注单软件锁笼（软沙箱）</strong>
              <span className={preferences.allowed_app ? "sd-ok" : "sd-muted"}>
                {preferences.allowed_app ? `仅限「${preferences.allowed_app}」` : "不限制"}
              </span>
            </div>
            <div className="sd-hint">开启后 AI 仅能操作选定软件，切到其他窗口自动拦截。</div>
            <div className="sd-chip-row">
              {(
                [
                  ["", "不限制"],
                  ["Edge", "仅限 Edge"],
                  ["Chrome", "仅限 Chrome"],
                  ["记事本", "仅限 记事本"],
                  ["计算器", "仅限 计算器"],
                ] as const
              ).map(([val, label]) => (
                <button
                  key={label}
                  type="button"
                  className={`sd-chip ${(preferences.allowed_app || "") === val ? "is-active" : ""}`}
                  onClick={() => {
                    onUpdatePreferences({ allowed_app: val });
                    setSandboxMsg(val ? `已锁定：AI 仅允许操作「${val}」` : "已解除单软件限制");
                  }}
                >
                  {label}
                </button>
              ))}
            </div>
            <form
              className="sd-inline-group"
              onSubmit={(e) => {
                e.preventDefault();
                const target = customCageInput.trim();
                onUpdatePreferences({ allowed_app: target });
                setSandboxMsg(target ? `已锁定：AI 仅允许操作「${target}」` : "已解除单软件限制");
              }}
            >
              <input
                className="sd-field"
                type="text"
                value={customCageInput}
                onChange={(e) => setCustomCageInput(e.target.value)}
                placeholder="自定义锁定软件名（如 微信 / excel / wps）"
              />
              <button type="submit" className="sd-btn-ghost">
                锁定
              </button>
            </form>

            <div className="sd-row-head" style={{ marginTop: 6 }}>
              <strong>AI 干净浏览器分身</strong>
              <span className="sd-muted">零个人密码 · 零主号 Cookie</span>
            </div>
            <div className="sd-inline-group">
              <input
                className="sd-field"
                type="text"
                value={cleanBrowserUrl}
                onChange={(e) => setCleanBrowserUrl(e.target.value)}
                placeholder="可选起始网址（留空开空白页）"
              />
              <button
                type="button"
                className="sd-btn-primary"
                disabled={launchingBrowser || !runtime.supportsNativeBrain}
                onClick={() => void handleQuickCleanBrowser()}
              >
                {launchingBrowser ? "启动中…" : "启动并锁笼"}
              </button>
              <button
                type="button"
                className="sd-btn-ghost"
                disabled={launchingBrowser || !runtime.supportsNativeBrain}
                onClick={async () => {
                  try {
                    await onResetCleanBrowser();
                    setSandboxMsg("已清空干净浏览器分身的全部 Cookie 与缓存。");
                  } catch (err) {
                    setSandboxMsg(err instanceof Error ? err.message : String(err));
                  }
                }}
              >
                清空分身
              </button>
            </div>

            <form
              className="sd-inline-group"
              style={{ marginTop: 4 }}
              onSubmit={(e) => {
                e.preventDefault();
                onUpdatePreferences({ privacy_masked_apps: maskedAppsInput.trim() });
                setSandboxMsg(
                  maskedAppsInput.trim()
                    ? `已开启额外隐私软件涂黑：${maskedAppsInput.trim()}`
                    : "已清空额外涂黑软件列表",
                );
              }}
            >
              <input
                className="sd-field"
                type="text"
                value={maskedAppsInput}
                onChange={(e) => setMaskedAppsInput(e.target.value)}
                placeholder="额外涂黑的隐私软件（逗号分隔，如 微信, 1Password）"
              />
              <button type="submit" className="sd-btn-ghost">
                保存
              </button>
            </form>

            {runtime.supportsNativeBrain && (
              <div className="sd-row" style={{ marginTop: 4 }}>
                <div className="sd-row-label">
                  <strong>Windows 管理员权限（UIPI）</strong>
                  <span>
                    {runtime.isElevated
                      ? "当前已是管理员权限，可操作任务管理器等提权窗口。"
                      : "如遇管理员权限窗口点不动，可一键提权重启。"}
                  </span>
                </div>
                {runtime.isElevated ? (
                  <span className="sd-key-pill is-saved">管理员权限</span>
                ) : (
                  <button
                    type="button"
                    className="sd-btn-ghost"
                    disabled={elevating}
                    onClick={async () => {
                      setElevating(true);
                      try {
                        await onRelaunchAdmin();
                      } catch (err) {
                        setSandboxMsg(err instanceof Error ? err.message : String(err));
                        setElevating(false);
                      }
                    }}
                  >
                    {elevating ? "提权重启中…" : "管理员重启"}
                  </button>
                )}
              </div>
            )}
            {sandboxMsg && <div className="sd-hint">{sandboxMsg}</div>}
          </DrawerSection>

          {/* 4. Folded Advanced Drawer: Recordings & Encrypted Scratchpad */}
          <DrawerSection
            title="任务过程录像与加密草稿本"
            badge={`高级 · ${workspaceSnapshot?.recordings?.length ?? 0} 录像`}
            open={openWorkspace}
            onToggle={() => setOpenWorkspace((v) => !v)}
          >
            <div className="sd-row">
              <div className="sd-row-label">
                <strong>自动保存任务过程录像</strong>
                <span>仅存本机 · 密码框已提前涂黑</span>
              </div>
              <ToggleSwitch
                checked={preferences.save_recordings !== false}
                label="自动保存任务过程录像"
                onChange={(next) => onUpdatePreferences({ save_recordings: next })}
              />
            </div>
            <div className="sd-inline-group">
              <button
                type="button"
                className="sd-btn-ghost"
                onClick={() => {
                  onRefreshWorkspace();
                  setWsMsg("已刷新录像与工作区。");
                }}
              >
                刷新列表
              </button>
              {workspaceSnapshot?.recordings_dir && runtime.supportsNativeBrain && (
                <button
                  type="button"
                  className="sd-btn-ghost"
                  onClick={async () => {
                    try {
                      await onOpenLocalPath(workspaceSnapshot.recordings_dir!);
                    } catch (err) {
                      setWsMsg(err instanceof Error ? err.message : String(err));
                    }
                  }}
                >
                  打开录像目录
                </button>
              )}
            </div>
            {wsMsg && <div className="sd-hint">{wsMsg}</div>}
            {workspaceSnapshot && workspaceSnapshot.recordings.length > 0 && (
              <div className="sd-list">
                {workspaceSnapshot.recordings.slice(0, 6).map((rec) => (
                  <div key={rec.id} className="sd-list-item">
                    <div className="sd-list-head">
                      <span className="sd-list-title">{rec.title || "任务回放"}</span>
                      <span className="sd-muted">
                        {rec.frame_count} 帧 · {formatTimeShort(rec.created_at)}
                      </span>
                    </div>
                    <div className="sd-inline-group">
                      {runtime.supportsNativeBrain && (rec.mp4_path || rec.file_path) && (
                        <button
                          type="button"
                          className="sd-btn-ghost"
                          style={{ fontSize: 11, padding: "2px 8px" }}
                          onClick={() => void onOpenLocalPath(rec.mp4_path || rec.file_path)}
                        >
                          打开回放
                        </button>
                      )}
                      <button
                        type="button"
                        className="sd-btn-danger-link"
                        onClick={() => onDeleteRecording(rec.id)}
                      >
                        删除
                      </button>
                    </div>
                  </div>
                ))}
              </div>
            )}

            <div className="sd-row-col sd-row-divider">
              <div className="sd-row-head">
                <strong>加密草稿本（{workspaceSnapshot?.files?.length ?? 0}）</strong>
                <span className="sd-muted">供 AI 跨任务参考</span>
              </div>
              <form
                className="sd-row-col"
                style={{ gap: 6 }}
                onSubmit={(e) => {
                  e.preventDefault();
                  const p = wsFilePath.trim();
                  if (!p) return;
                  onWriteWorkspaceFile(p, wsFileContent);
                  setWsFilePath("");
                  setWsFileContent("");
                  setWsMsg(`已保存虚拟文件：${p}`);
                }}
              >
                <div className="sd-inline-group">
                  <input
                    className="sd-field"
                    type="text"
                    value={wsFilePath}
                    onChange={(e) => setWsFilePath(e.target.value)}
                    placeholder="路径（如 notes/todo.md）"
                  />
                  <button type="submit" className="sd-btn-ghost" disabled={!wsFilePath.trim()}>
                    保存
                  </button>
                </div>
                <textarea
                  className="sd-textarea"
                  rows={2}
                  value={wsFileContent}
                  onChange={(e) => setWsFileContent(e.target.value)}
                  placeholder="草稿内容…"
                />
              </form>
              {workspaceSnapshot && workspaceSnapshot.files.length > 0 && (
                <div className="sd-chip-row">
                  {workspaceSnapshot.files.slice(0, 6).map((f) => (
                    <span key={f.id || f.path} className="sd-key-pill is-saved">
                      {f.path}
                      <button
                        type="button"
                        className="sd-key-del"
                        onClick={() => onDeleteWorkspaceFile(f.path)}
                      >
                        ×
                      </button>
                    </span>
                  ))}
                </div>
              )}
            </div>
          </DrawerSection>

          {/* 5. Folded Developer Drawer */}
          <DrawerSection
            title="开发者与远程连接"
            badge="一般无需修改"
            open={openDeveloper}
            onToggle={() => setOpenDeveloper((v) => !v)}
          >
            <div className="sd-row">
              <div className="sd-row-label">
                <strong>截屏隐身护盾</strong>
                <span>AI 截屏时自动隐藏自身浮条（远程录屏时可关闭）</span>
              </div>
              <ToggleSwitch
                checked={captureShield}
                label="截屏隐身护盾"
                onChange={onCaptureShieldChange}
              />
            </div>

            <div className="sd-row">
              <div className="sd-row-label">
                <strong>焦点保持策略</strong>
              </div>
              <div className="sd-seg" role="radiogroup" aria-label="焦点保持策略">
                {(
                  [
                    ["automatic", "自动"],
                    ["always", "始终"],
                    ["never", "关闭"],
                  ] as const
                ).map(([val, label]) => (
                  <button
                    key={val}
                    type="button"
                    role="radio"
                    aria-checked={preferences.keep_focus === val}
                    className={`sd-seg-btn ${preferences.keep_focus === val ? "is-active" : ""}`}
                    onClick={() => onUpdatePreferences({ keep_focus: val as KeepFocusMode })}
                  >
                    {label}
                  </button>
                ))}
              </div>
            </div>

            {runtime.supportsNativeBrain && (
              <div className="sd-row-col sd-row-divider">
                <div className="sd-row-head">
                  <strong>自定义模型与本地大脑进程</strong>
                  <span className={brainProcess?.running ? "sd-ok" : "sd-muted"}>
                    {brainProcess?.running ? `运行中 (PID ${brainProcess.pid})` : "未启动"}
                  </span>
                </div>
                <div className="sd-inline-group">
                  <input
                    className="sd-field"
                    type="text"
                    value={providerInput}
                    onChange={(e) => setProviderInput(e.target.value)}
                    placeholder={currentProvider}
                  />
                  <button
                    type="button"
                    className="sd-btn-ghost"
                    onClick={() => void onStartLocalBrain(providerInput.trim() || undefined)}
                  >
                    {brainProcess?.running ? "重启" : "启动"}
                  </button>
                  {brainProcess?.running && (
                    <button
                      type="button"
                      className="sd-btn-ghost"
                      onClick={() => void onStopLocalBrain()}
                    >
                      停止
                    </button>
                  )}
                </div>
              </div>
            )}

            <div className="sd-row-col sd-row-divider">
              <div className="sd-row-head">
                <strong>大脑连接（WebSocket）与手机配对</strong>
                <button type="button" className="sd-text-btn" onClick={handleCopyPairing}>
                  复制配对链接
                </button>
              </div>
              <div className="sd-inline-group">
                <input
                  className="sd-field"
                  type="text"
                  value={brainUrl}
                  onChange={(e) => onBrainUrlChange(e.target.value)}
                  placeholder="ws://127.0.0.1:8765/v1/session"
                />
                <button type="button" className="sd-btn-ghost" onClick={onConnectToggle}>
                  {connection === "connected" ? "断开" : "连接"}
                </button>
              </div>
              <input
                className="sd-field"
                type="password"
                value={remoteToken}
                onChange={(e) => onRemoteTokenChange(e.target.value)}
                placeholder="远程令牌（--generate-token）"
              />
              {pairNotice && <div className="sd-hint">{pairNotice}</div>}
            </div>

            {runtime.supportsNativeAgent && (
              <div className="sd-row-col sd-row-divider">
                <div className="sd-row-head">
                  <strong>Windows 原生后台引擎</strong>
                  <span className={nativeAgent?.running ? "sd-ok" : "sd-muted"}>
                    {nativeAgent?.running ? `${nativeAgent.backend} · 运行中` : "未启动"}
                  </span>
                </div>
                <div className="sd-inline-group">
                  <input
                    className="sd-field"
                    type="text"
                    value={privateApp}
                    onChange={(e) => setPrivateApp(e.target.value)}
                    placeholder="后台绑定软件名（如 Chrome）"
                  />
                  {nativeAgent?.running ? (
                    <button
                      type="button"
                      className="sd-btn-ghost"
                      onClick={() => void onStopNativeAgent()}
                    >
                      停止
                    </button>
                  ) : (
                    <button
                      type="button"
                      className="sd-btn-ghost"
                      onClick={() => void onStartNativeAgent("background", privateApp)}
                    >
                      启动
                    </button>
                  )}
                </div>
              </div>
            )}

            {runtime.supportsCredentialVault && (
              <div className="sd-row-col sd-row-divider">
                <div className="sd-row-head">
                  <strong>GitHub 只读更新令牌（可选）</strong>
                  <div className="sd-inline-group">
                    {updateTokenSaved && (
                      <button
                        type="button"
                        className="sd-text-btn"
                        onClick={() => {
                          void onDeleteUpdateToken();
                          setUpdateTokenMsg("已删除更新令牌");
                        }}
                      >
                        删除
                      </button>
                    )}
                    <button
                      type="button"
                      className="sd-text-btn"
                      onClick={() => setShowTokenForm((v) => !v)}
                    >
                      {showTokenForm ? "收起" : updateTokenSaved ? "更换" : "配置"}
                    </button>
                  </div>
                </div>
                {(showTokenForm || updateInfo?.needsToken) && (
                  <form
                    className="sd-inline-group"
                    onSubmit={async (e) => {
                      e.preventDefault();
                      if (!updateTokenInput.trim()) return;
                      setUpdateTokenMsg("");
                      try {
                        await onSaveUpdateToken(updateTokenInput.trim());
                        setUpdateTokenInput("");
                        setShowTokenForm(false);
                        setUpdateTokenMsg("已保存并检查最新版本。");
                      } catch (err) {
                        setUpdateTokenMsg(err instanceof Error ? err.message : String(err));
                      }
                    }}
                  >
                    <input
                      className="sd-field"
                      type="password"
                      value={updateTokenInput}
                      onChange={(e) => setUpdateTokenInput(e.target.value)}
                      placeholder="github_pat_..."
                    />
                    <button type="submit" className="sd-btn-ghost">
                      保存
                    </button>
                    <button
                      type="button"
                      className="sd-btn-ghost"
                      onClick={() => void onOpenTokenPage()}
                    >
                      去生成
                    </button>
                  </form>
                )}
                {updateTokenMsg && <div className="sd-hint">{updateTokenMsg}</div>}
              </div>
            )}

            <div className="sd-row-col sd-row-divider">
              <div className="sd-row-head">
                <strong>免模型快捷测试</strong>
                <button type="button" className="sd-btn-danger-link" onClick={onResetMemory}>
                  重置会话记忆
                </button>
              </div>
              <div className="sd-chip-row">
                {INSTANT_PRESETS.slice(0, 8).map((p) => (
                  <button
                    key={p.id}
                    type="button"
                    className="sd-chip"
                    onClick={() => handleTryExample(p.command)}
                  >
                    {p.label}
                  </button>
                ))}
              </div>
            </div>
          </DrawerSection>
        </div>
      )}
    </div>
  );
};
