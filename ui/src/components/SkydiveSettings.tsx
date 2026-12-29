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

export type SettingsSection = "guide" | "general" | "model" | "activity";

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

const MODES: ReadonlyArray<{ id: SessionMode; label: string; desc: string }> = [
  {
    id: "drive",
    label: "代操作",
    desc: "默认模式：AI 看懂屏幕后直接帮你点击和打字，高危操作前会自动红框暂停等你确认。",
  },
  {
    id: "background",
    label: "后台",
    desc: "不抢鼠标模式：优先通过系统控件接口在后台操作，尽量不占用你手里的真鼠标。",
  },
];

const MODEL_PRESETS = [
  { id: "openai:gpt-6.1-terra", label: "GPT-6.1 Terra", badge: "默认 · 看屏专属" },
  { id: "openai:gpt-6-luna", label: "GPT-6 Luna", badge: "极速省钱" },
  { id: "openai:gpt-6.2-sol", label: "GPT-6.2 Sol", badge: "均衡通用" },
  { id: "openai:gpt-6.3-astra", label: "GPT-6.3 Astra", badge: "旗舰推理" },
] as const;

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
  tasks,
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
  onTaskAction,
  onReopenOnboarding,
}) => {
  const [showAdvanced, setShowAdvanced] = useState(false);
  const [activityFilter, setActivityFilter] = useState<"all" | "command" | "error">("all");
  const [copyLogNotice, setCopyLogNotice] = useState("");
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
  const currentModeInfo = MODES.find((m) => m.id === preferences.mode) ?? MODES[0];
  const currentProvider = brainProcess?.provider || "openai:gpt-6.1-terra";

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
      if (activeSection === "guide") onClose();
    } catch (err) {
      setSandboxMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setLaunchingBrowser(false);
    }
  };

  return (
    <div className="sd-settings-card" role="dialog" aria-label="VoxPilot 指南与设置">
      {/* Header & 4 plain-Chinese tabs */}
      <div className="sd-settings-head">
        <div className="sd-settings-tabs" role="tablist">
          <button
            type="button"
            role="tab"
            aria-selected={activeSection === "guide"}
            className={`sd-subtab ${activeSection === "guide" ? "is-active" : ""}`}
            onClick={() => onSectionChange("guide")}
          >
            使用指南
          </button>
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
            {updateInfo?.updateAvailable && <span className="sd-tab-dot" aria-hidden="true" />}
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={activeSection === "activity"}
            className={`sd-subtab ${activeSection === "activity" ? "is-active" : ""}`}
            onClick={() => onSectionChange("activity")}
          >
            记录{timeline.length > 0 ? ` (${timeline.length})` : ""}
          </button>
        </div>
        <button type="button" className="sd-text-btn" onClick={onClose}>
          完成
        </button>
      </div>

      {/* Tab 1: Built-in Usage Guide */}
      {activeSection === "guide" && (
        <div className="sd-settings-body">
          {/* Quick Shortcuts */}
          <div className="sd-guide-shortcuts">
            <div className="sd-guide-shortcut-item">
              <kbd className="sd-kbd">顶部麦克风 / Ctrl+D</kbd>
              <span>点击或按键开始 / 停止语音指挥</span>
            </div>
            <div className="sd-guide-shortcut-item">
              <kbd className="sd-kbd">右键托盘图标</kbd>
              <span>打开设置、调透明度或退出</span>
            </div>
            <div className="sd-guide-shortcut-item">
              <kbd className="sd-kbd">Esc × 2</kbd>
              <span>连按两次立即急停（动鼠标也会立刻停手）</span>
            </div>
          </div>

          {/* Try-It Examples */}
          <div className="sd-row-col">
            <div className="sd-group-title">点一下就能试（常用玩法）</div>
            <div className="sd-guide-grid">
              <div className="sd-guide-card">
                <div className="sd-guide-card-head">
                  <strong>🧮 打开计算器算题</strong>
                  <button
                    type="button"
                    className="sd-btn-primary"
                    onClick={() => handleTryExample("打开计算器，帮我计算 123 × 456 等于多少")}
                  >
                    试一下
                  </button>
                </div>
                <p>自动打开 Windows 计算器，并由 AI 看屏按键算出结果。</p>
              </div>

              <div className="sd-guide-card">
                <div className="sd-guide-card-head">
                  <strong>📝 秒开本机软件</strong>
                  <button
                    type="button"
                    className="sd-btn-ghost"
                    onClick={() => handleTryExample("打开记事本")}
                  >
                    试一下
                  </button>
                </div>
                <p>直接说「打开记事本 / 微信 / 浏览器」，本机 0 延迟秒开。</p>
              </div>

              <div className="sd-guide-card">
                <div className="sd-guide-card-head">
                  <strong>🎬 我做一遍你看（示范教它）</strong>
                  <button
                    type="button"
                    className="sd-btn-ghost"
                    disabled={connection !== "connected"}
                    onClick={() => (demoRecording ? onStopDemo() : onStartDemo())}
                  >
                    {demoRecording ? "完成保存" : "开始示范"}
                  </button>
                </div>
                <p>陌生软件自己做一遍，AI 自动记住按钮和快捷键并存为快捷剧本（绝不记密码）。</p>
              </div>

              <div className="sd-guide-card">
                <div className="sd-guide-card-head">
                  <strong>🛡️ 干净浏览器（直连网页）</strong>
                  <button
                    type="button"
                    className="sd-btn-ghost"
                    disabled={launchingBrowser || !runtime.supportsNativeBrain}
                    onClick={() => void handleQuickCleanBrowser()}
                  >
                    {launchingBrowser ? "启动中…" : "一键启动"}
                  </button>
                </div>
                <p>零个人密码/Cookie，支持直读网页文字与按钮，也可直接说「按类型整理下载文件夹」。</p>
              </div>
            </div>
            {sandboxMsg && <div className="sd-hint">{sandboxMsg}</div>}
          </div>

          {/* 2 Modes Explained */}
          <div className="sd-row-col sd-row-divider">
            <div className="sd-group-title">两种工作模式怎么选</div>
            <div className="sd-guide-modes">
              {(["drive", "background"] as const).map((id) => {
                const info = MODES.find((m) => m.id === id)!;
                const active = preferences.mode === id;
                return (
                  <div key={id} className={`sd-guide-mode-row ${active ? "is-active" : ""}`}>
                    <div className="sd-row-label">
                      <strong>{info.label}</strong>
                      <span>{info.desc}</span>
                    </div>
                    {active ? (
                      <span className="sd-key-pill is-saved">使用中</span>
                    ) : (
                      <button
                        type="button"
                        className="sd-btn-ghost"
                        onClick={() => onUpdatePreferences({ mode: id })}
                      >
                        切换
                      </button>
                    )}
                  </div>
                );
              })}
            </div>
          </div>

          {/* Memory & Voice Rules Tips + Footer Actions */}
          <div className="sd-guide-tip">
            <strong>常用口令规则（PDF / 文档 / 网页通用）：</strong>
            「<strong>向下滚动 / 向下翻</strong>」= 鼠标滚轮平滑滚动（绝不跳页；说「向下滚一格 / 滚一点」精确滚 1 格）；「<strong>向下翻页 / 下一页</strong>」= 整页翻（PageDown）；「<strong>关闭 / 退出</strong>」= 秒关当前窗口，「<strong>彻底退出 XX / 把右下角的 XX 关掉</strong>」= 清理后台与托盘驻留。
          </div>
          <div className="sd-guide-tip">
            <strong>越用越懂你的双系统记忆：</strong>
            系统 1 闲时每 3.5 小时自动巡检本机软件、磁盘与备用收藏夹变化；系统 2 自动记住你的常用软件、口语别名与操作经验，优先找本机软件再查网页；密码框与打字正文绝不落盘。
          </div>

          <div className="sd-row sd-row-divider">
            <button type="button" className="sd-btn-ghost" onClick={onReopenOnboarding}>
              重新运行 3 步新手引导
            </button>
            {!hasSavedKey ? (
              <button
                type="button"
                className="sd-btn-primary"
                onClick={() => onSectionChange("model")}
              >
                去填写 API 密钥 →
              </button>
            ) : (
              <button
                type="button"
                className="sd-btn-ghost"
                onClick={() => onSectionChange("general")}
              >
                进入常用设置 →
              </button>
            )}
          </div>
        </div>
      )}

      {/* Tab 2: Common Daily Settings */}
      {activeSection === "general" && (
        <div className="sd-settings-body">
          {/* Group 1: Mode */}
          <div className="sd-row-col">
            <div className="sd-row">
              <div className="sd-row-label">
                <strong>运行模式</strong>
                <span>{currentModeInfo.desc}</span>
              </div>
              <div className="sd-seg">
                {MODES.map((m) => (
                  <button
                    key={m.id}
                    type="button"
                    className={`sd-seg-btn ${preferences.mode === m.id ? "is-active" : ""}`}
                    onClick={() => onUpdatePreferences({ mode: m.id })}
                  >
                    {m.label}
                  </button>
                ))}
              </div>
            </div>

            <div className="sd-row" style={{ marginTop: 8 }}>
              <div className="sd-row-label">
                <strong>多屏操作视野</strong>
                <span>
                  自动跟随当前活动窗口所在屏幕，或锁定指定显示器；4K/带鱼屏自动按比例提升截屏精度（语音也可说「切到副屏 / 切回主屏 / 自动跟随屏幕」）
                </span>
              </div>
              <select
                className="sd-select"
                aria-label="多屏操作视野"
                value={preferences.target_display ?? 0}
                onChange={(e) => onUpdatePreferences({ target_display: Number(e.target.value) || 0 })}
              >
                <option value={0}>
                  自动跟随当前活动屏幕（推荐
                  {memorySnapshot?.display_count && memorySnapshot.display_count > 1
                    ? ` · 已检出 ${memorySnapshot.display_count} 屏`
                    : ""}
                  ）
                </option>
                {(memorySnapshot?.displays && memorySnapshot.displays.length > 0
                  ? memorySnapshot.displays
                  : [
                      {
                        display_id: 1,
                        is_main: true,
                        x: 0,
                        y: 0,
                        width_px: 0,
                        height_px: 0,
                        dpi_scale: 1,
                        aspect_label: "",
                        capture_w: 0,
                        capture_h: 0,
                      },
                      {
                        display_id: 2,
                        is_main: false,
                        x: 0,
                        y: 0,
                        width_px: 0,
                        height_px: 0,
                        dpi_scale: 1,
                        aspect_label: "",
                        capture_w: 0,
                        capture_h: 0,
                      },
                    ]
                ).map((d) => (
                  <option key={d.display_id} value={d.display_id}>
                    {`屏幕 #${d.display_id} (${d.is_main ? "主屏" : "副屏"})${
                      d.width_px > 0
                        ? ` · ${d.width_px}×${d.height_px} ${Math.round((d.dpi_scale || 1) * 100)}%${
                            d.aspect_label ? ` ${d.aspect_label}` : ""
                          }`
                        : ""
                    }`}
                  </option>
                ))}
              </select>
            </div>
          </div>

          {/* Group 2: Safety & Privacy */}
          <div className="sd-row-col sd-row-divider">
            <div className="sd-group-title">安全与隐私</div>

            <div className="sd-row">
              <div className="sd-row-label">
                <strong>高危操作前红框暂停审核</strong>
                <span>发消息、付款、删文件前会在屏幕上画红框并等你点确认</span>
              </div>
              <ToggleSwitch
                checked={preferences.confirmations}
                label="高危操作前红框暂停审核"
                onChange={(next) => onUpdatePreferences({ confirmations: next })}
              />
            </div>

            <div className="sd-row">
              <div className="sd-row-label">
                <strong>截屏自动涂黑密码框</strong>
                <span>发给 AI 前在本地自动遮盖密码输入框与隐私软件</span>
              </div>
              <ToggleSwitch
                checked={preferences.privacy_mask_passwords !== false}
                label="截屏自动涂黑密码框"
                onChange={(next) => onUpdatePreferences({ privacy_mask_passwords: next })}
              />
            </div>

            <form
              className="sd-inline-group"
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
                placeholder="额外涂黑的隐私软件（可选，逗号分隔，如 微信, 1Password）"
              />
              <button type="submit" className="sd-btn-ghost">
                保存
              </button>
            </form>

            <div className="sd-row-head" style={{ marginTop: 4 }}>
              <strong>专注单软件锁笼（软沙箱）</strong>
              <span className={preferences.allowed_app ? "sd-ok" : "sd-muted"}>
                {preferences.allowed_app ? `仅限「${preferences.allowed_app}」` : "不限制"}
              </span>
            </div>
            <div className="sd-hint">
              开启后，AI 只能操作选定的这一个软件，切到其他窗口会自动拦截，绝不乱点。
            </div>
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
                placeholder="或输入其他软件名锁定（如 微信 / excel / wps）"
              />
              <button type="submit" className="sd-btn-ghost">
                锁定
              </button>
            </form>

            <div className="sd-row-head" style={{ marginTop: 4 }}>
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
            {sandboxMsg && <div className="sd-hint">{sandboxMsg}</div>}

            <div className="sd-row-head" style={{ marginTop: 6 }}>
              <strong>防越界与高危确认护盾</strong>
              <span className="sd-ok">已默认开启</span>
            </div>
            <div className="sd-hint">
              点击前自动核对前台窗口（遇弹窗切屏立即拦截重看）· 等待您点“同意”期间若画面变化自动作废授权 · 高危发送/删除出错禁止盲目重发，并在完成后附验证回执。
            </div>

            {runtime.supportsNativeBrain && (
              <div className="sd-row" style={{ marginTop: 6 }}>
                <div className="sd-row-label">
                  <strong>系统运行权限（UIPI 提权支持）</strong>
                  <span>
                    {runtime.isElevated
                      ? "当前已以管理员身份运行，可直接操作任务管理器、安装包、注册表等提权窗口。"
                      : "当前为标准权限；如遇任务管理器或管理员终端点不动，可一键触发 Windows UAC 提权重启。"}
                  </span>
                </div>
                {runtime.isElevated ? (
                  <span className="sd-key-pill is-saved" style={{ flexShrink: 0 }}>
                    管理员权限
                  </span>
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
                    {elevating ? "正在提权重启…" : "以管理员身份重启"}
                  </button>
                )}
              </div>
            )}
          </div>

          {/* Group 3: Habits & Appearance */}
          <div className="sd-row-col sd-row-divider">
            <div className="sd-group-title">操作习惯与外观</div>

            <div className="sd-row-col">
              <div className="sd-row-head">
                <strong>长期偏好指令</strong>
                <span>每次对话都会记住的习惯</span>
              </div>
              <textarea
                className="sd-textarea"
                rows={2}
                value={preferences.custom_instructions}
                onChange={(e) => onUpdatePreferences({ custom_instructions: e.target.value })}
                placeholder="例如：默认用中文简洁回复；发邮件或删文件前必须先问我。"
              />
            </div>

            <div className="sd-row">
              <div className="sd-row-label">
                <strong>思考与鼠标速度</strong>
                <span>思考选极速响应更快；鼠标调慢更容易看清 AI 点哪里</span>
              </div>
              <div className="sd-inline-group">
                <select
                  className="sd-select"
                  value={preferences.model_speed}
                  onChange={(e) => onUpdatePreferences({ model_speed: e.target.value as ModelSpeed })}
                  aria-label="思考速度"
                >
                  <option value="default">标准思考</option>
                  <option value="fastest">极速思考</option>
                </select>
                <select
                  className="sd-select"
                  value={preferences.mouse_speed}
                  onChange={(e) => onUpdatePreferences({ mouse_speed: e.target.value as MouseSpeed })}
                  aria-label="鼠标速度"
                >
                  <option value="deliberate">鼠标慢</option>
                  <option value="balanced">鼠标标准</option>
                  <option value="fast">鼠标快</option>
                </select>
              </div>
            </div>

            <div className="sd-row">
              <div className="sd-row-label">
                <strong>浮条位置与深浅色</strong>
                <span>顶部贴边位置，点击可切换浅色或深色主题</span>
              </div>
              <div className="sd-inline-group">
                <select
                  className="sd-select"
                  value={dockPosition}
                  onChange={(e) => onDockPositionChange(e.target.value as DockPosition)}
                  aria-label="停靠位置"
                >
                  <option value="left">顶部左上</option>
                  <option value="center">顶部居中</option>
                  <option value="right">顶部右上</option>
                </select>
                <button type="button" className="sd-btn-ghost" onClick={onToggleTheme}>
                  {theme === "light" ? "切深色" : "切浅色"}
                </button>
              </div>
            </div>

            <div className="sd-row">
              <div className="sd-row-label">
                <strong>文字显示框样式</strong>
                <span>调整语音识别与回复文字框的配色和字体大小</span>
              </div>
              <div className="sd-inline-group">
                <select
                  className="sd-select"
                  value={replyStyle}
                  onChange={(e) => onReplyStyleChange(e.target.value as ReplyBubbleStyle)}
                  aria-label="文字框配色"
                >
                  <option value="glass">浅色磨砂</option>
                  <option value="dark">深色高对比</option>
                  <option value="accent">琥珀强调</option>
                </select>
                <select
                  className="sd-select"
                  value={replySize}
                  onChange={(e) => onReplySizeChange(e.target.value as ReplyBubbleSize)}
                  aria-label="文字框字号"
                >
                  <option value="normal">标准字号</option>
                  <option value="large">大字号</option>
                </select>
              </div>
            </div>

            <div className="sd-row-col">
              <div className="sd-row-head">
                <strong>文字显示框透明度</strong>
                <span className="sd-ok">{replyOpacity}%（30% 通透 — 100% 实心）</span>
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
                      预览效果：听到「打开计算器」，正在为你执行…
                    </span>
                  </div>
                </div>
              </div>
            </div>
          </div>

          {/* Group 4: Local Routines & Watch-Me-Do */}
          <div className="sd-row-col sd-row-divider">
            <div className="sd-row-head">
              <strong>常用快捷剧本（0 费用本地回放）</strong>
              <div className="sd-inline-group">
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
                <span className="sd-muted">{routines.length} 个</span>
              </div>
            </div>
            <div className="sd-hint">
              把跑通的常用步骤存下来，下次直接瞬间回放，不花模型额度。
            </div>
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
                    : "先让 AI 成功完成一次任务，即可一键存为剧本"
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
                        立即运行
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

          {/* Group 4b: Scheduled / Recurring Local Tasks */}
          <div className="sd-row-col sd-row-divider">
            <div className="sd-row-head">
              <strong>⏰ 定时触发任务</strong>
              <span className="sd-muted">{schedules.length} 个</span>
            </div>
            <div className="sd-hint">
              到点自动帮你执行指定指令或快捷剧本（软件最小化到托盘也可运行，同样受红框审核与双击 Esc 急停保护）。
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
                setSchedMsg("✓ 已添加定时任务，到点后将自动触发。");
              }}
            >
              <input
                className="sd-field"
                type="text"
                value={schedCommandInput}
                onChange={(e) => setSchedCommandInput(e.target.value)}
                placeholder="输入到点要做的事（如：查看剩余额度 / 按类型整理下载文件夹）"
              />
              <div className="sd-inline-group">
                <select
                  className="sd-select"
                  value={schedKind}
                  onChange={(e) => setSchedKind(e.target.value as ScheduleKind)}
                  aria-label="定时频率"
                >
                  <option value="daily">每天定时</option>
                  <option value="interval">每隔几小时</option>
                  <option value="weekly">每周定时</option>
                  <option value="once">单次倒计时</option>
                </select>
                {schedKind === "weekly" && (
                  <select
                    className="sd-select"
                    value={schedWeekday}
                    onChange={(e) => setSchedWeekday(Number(e.target.value))}
                    aria-label="星期几"
                  >
                    <option value={0}>周一</option>
                    <option value={1}>周二</option>
                    <option value={2}>周三</option>
                    <option value={3}>周四</option>
                    <option value={4}>周五</option>
                    <option value={5}>周六</option>
                    <option value={6}>周日</option>
                  </select>
                )}
                {(schedKind === "daily" || schedKind === "weekly") && (
                  <input
                    className="sd-field"
                    style={{ maxWidth: 112 }}
                    type="time"
                    value={schedTime}
                    onChange={(e) => setSchedTime(e.target.value)}
                    aria-label="触发时间"
                  />
                )}
                {schedKind === "interval" && (
                  <select
                    className="sd-select"
                    value={schedIntervalMin}
                    onChange={(e) => setSchedIntervalMin(Number(e.target.value))}
                    aria-label="重复间隔"
                  >
                    <option value={15}>每 15 分钟</option>
                    <option value={30}>每 30 分钟</option>
                    <option value={60}>每 1 小时</option>
                    <option value={120}>每 2 小时</option>
                    <option value={240}>每 4 小时</option>
                    <option value={720}>每 12 小时</option>
                  </select>
                )}
                {schedKind === "once" && (
                  <>
                    <select
                      className="sd-select"
                      value={schedDelayMin}
                      onChange={(e) => setSchedDelayMin(Number(e.target.value))}
                      aria-label="倒计时时长"
                    >
                      <option value={15}>15 分钟后</option>
                      <option value={30}>30 分钟后</option>
                      <option value={60}>1 小时后</option>
                      <option value={120}>2 小时后</option>
                      <option value={0}>指定时刻</option>
                    </select>
                    {schedDelayMin === 0 && (
                      <input
                        className="sd-field"
                        style={{ maxWidth: 112 }}
                        type="time"
                        value={schedTime}
                        onChange={(e) => setSchedTime(e.target.value)}
                        aria-label="单次触发时刻"
                      />
                    )}
                  </>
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
                        {sc.last_note ? ` · ${sc.last_note}` : ""}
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

          {/* Group 5: Two-System Local Intelligence (System 1 Inventory + System 2 Habits & Skills) */}
          <div className="sd-row-col sd-row-divider">
            <div className="sd-row-head">
              <strong>双系统本地记忆（先找本机软件，越用越懂你）</strong>
              <div className="sd-inline-group">
                <button
                  type="button"
                  className="sd-btn-ghost"
                  disabled={connection !== "connected"}
                  onClick={() => {
                    onRefreshMemory();
                    setMemoryMsg("正在重新盘点本机已装软件、浏览器收藏夹与常用目录…");
                  }}
                >
                  立即重新盘点
                </button>
                {memorySnapshot &&
                  (memorySnapshot.learned_apps.length > 0 ||
                    (memorySnapshot.frequent_apps?.length ?? 0) > 0 ||
                    (memorySnapshot.frequent_sites?.length ?? 0) > 0) && (
                    <button
                      type="button"
                      className="sd-btn-danger-link"
                      onClick={() => {
                        onForgetMemory(undefined, true);
                        setExpandedMemApp(null);
                        setMemoryMsg("已清空全部使用习惯与软件经验记忆（不影响本机软件盘点）。");
                      }}
                    >
                      清空习惯与经验
                    </button>
                  )}
              </div>
            </div>

            {/* System 1: Machine Inventory & Change Tracking */}
            <div className="sd-row-col sd-list-item" style={{ gap: 4 }}>
              <div className="sd-list-head">
                <strong>💻 系统 1 · 本机资产与近期变化</strong>
                <span className="sd-muted">
                  闲时每 {memorySnapshot?.auto_refresh_hours ?? 3.5} 小时自动后台巡检
                </span>
              </div>
              <div className="sd-hint">
                {memorySnapshot
                  ? `已盘点 ${memorySnapshot.apps_count} 个本机软件（含中文数字/谐音模糊匹配）· ${
                      memorySnapshot.bookmarks_count ?? 0
                    } 条浏览器备用收藏夹 · ${memorySnapshot.drives.length} 个磁盘（${
                      memorySnapshot.drives.slice(0, 4).join("、") || "扫描中"
                    }）· ${memorySnapshot.folders_count} 个常用目录${
                      typeof memorySnapshot.display_count === "number" && memorySnapshot.display_count > 0
                        ? ` · ${memorySnapshot.display_count} 块显示器`
                        : ""
                    }`
                  : "连接大脑后自动盘点本机已装软件、显示器分辨率/DPI 拓扑、浏览器备用收藏夹与磁盘目录（收藏夹仅在本地无软件时按需检索，不占额度）。"}
              </div>
              {memorySnapshot?.displays && memorySnapshot.displays.length > 0 && (
                <div className="sd-hint" style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
                  {memorySnapshot.displays.map((d) => (
                    <span
                      key={d.display_id}
                      style={{
                        display: "inline-flex",
                        alignItems: "center",
                        gap: 4,
                        padding: "2px 7px",
                        borderRadius: 6,
                        background: "rgba(99, 102, 241, 0.10)",
                        fontSize: 11,
                      }}
                    >
                      {`🖥️ 屏#${d.display_id}${d.is_main ? "(主)" : "(副)"} ${d.width_px}×${d.height_px} ${Math.round(
                        (d.dpi_scale || 1) * 100,
                      )}% ${d.aspect_label}${d.is_4k ? " · 4K" : ""} → 视觉 ${d.capture_w}×${d.capture_h}`}
                    </span>
                  ))}
                </div>
              )}
              {memorySnapshot?.display_changes && memorySnapshot.display_changes.length > 0 && (
                <div className="sd-hint">
                  近期显示器变化：{memorySnapshot.display_changes.slice(0, 4).join("；")}
                </div>
              )}
              {memorySnapshot &&
                ((memorySnapshot.recent_added_apps?.length ?? 0) > 0 ||
                  (memorySnapshot.recent_removed_apps?.length ?? 0) > 0) && (
                  <div className="sd-hint">
                    近期软件变化：
                    {(memorySnapshot.recent_added_apps?.length ?? 0) > 0 &&
                      `新装 ${memorySnapshot.recent_added_apps!.slice(0, 5).join("、")}`}
                    {(memorySnapshot.recent_added_apps?.length ?? 0) > 0 &&
                      (memorySnapshot.recent_removed_apps?.length ?? 0) > 0 &&
                      "；"}
                    {(memorySnapshot.recent_removed_apps?.length ?? 0) > 0 &&
                      `卸载 ${memorySnapshot.recent_removed_apps!.slice(0, 5).join("、")}`}
                  </div>
                )}
            </div>

            {memoryMsg && <div className="sd-hint">{memoryMsg}</div>}

            {/* System 2: Personal Habit & Usage Memory */}
            <div className="sd-row-col sd-list-item" style={{ gap: 6 }}>
              <div className="sd-list-head">
                <strong>⭐ 系统 2 · 我的常用习惯与口语别名</strong>
                <span className="sd-muted">
                  {memorySnapshot
                    ? `${memorySnapshot.frequent_apps?.length ?? 0} 常用软件 · ${
                        memorySnapshot.frequent_sites?.length ?? 0
                      } 常用网站`
                    : "自动记录"}
                </span>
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
                          ? `（你常说：${item.aliases.slice(0, 3).join(" / ")}）`
                          : ""}
                      </span>
                      <button
                        type="button"
                        className="sd-btn-danger-link"
                        onClick={() => {
                          onForgetMemory(item.name, false);
                          setMemoryMsg(`已忘掉常用软件「${item.name}」的习惯记录。`);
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
                        {item.aliases && item.aliases.length > 0
                          ? `（${item.aliases.slice(0, 2).join(" / ")}）`
                          : ""}
                      </span>
                      <button
                        type="button"
                        className="sd-btn-danger-link"
                        onClick={() => {
                          onForgetMemory(item.name, false);
                          setMemoryMsg(`已忘掉常用网站「${item.name}」的习惯记录。`);
                        }}
                      >
                        忘掉
                      </button>
                    </div>
                  ))}
                </div>
              ) : (
                <div className="sd-hint">
                  每次你让我打开软件或网站，这里都会自动记住你最常用的目标和口语叫法（例如把「网龙九十九游」直接对应到「网龙99U」），下次开口秒定位；绝不记录密码与打字正文。
                </div>
              )}
            </div>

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
                            {item.controls_count} 按键 · {item.worked_count} 有效 · {item.pitfalls_count} 避雷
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
                            <div className="sd-hint">
                              已探索控件：{item.top_controls.join("、")}
                            </div>
                          )}
                          {item.top_worked && item.top_worked.length > 0 && (
                            <div className="sd-hint">
                              亲测有效：{item.top_worked.join("；")}
                            </div>
                          )}
                          {item.top_pitfalls && item.top_pitfalls.length > 0 && (
                            <div className="sd-hint">
                              历史避雷：{item.top_pitfalls.join("；")}
                            </div>
                          )}
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        </div>
      )}

      {/* Tab 3: Model, API Key, Auto-Update + Collapsible Advanced Drawer */}
      {activeSection === "model" && (
        <div className="sd-settings-body">
          {/* 1. Model Picker */}
          {runtime.supportsNativeBrain && (
            <div className="sd-row-col">
              <div className="sd-row-head">
                <strong>AI 模型选择</strong>
                <span className={connection === "connected" ? "sd-ok" : "sd-muted"}>
                  {connection === "connected" ? "内置大脑已就绪" : connectionDetail || "未连接"}
                </span>
              </div>
              <div className="sd-chip-row">
                {MODEL_PRESETS.map((m) => {
                  const active = currentProvider === m.id;
                  return (
                    <button
                      key={m.id}
                      type="button"
                      className={`sd-chip ${active ? "is-active" : ""}`}
                      onClick={() => {
                        setProviderInput(m.id);
                        void onStartLocalBrain(m.id);
                      }}
                    >
                      {m.label}（{m.badge}）
                    </button>
                  );
                })}
              </div>
              <div className="sd-row" style={{ marginTop: 8 }}>
                <div className="sd-row-label">
                  <strong>实时语音引擎（GPT-Live）</strong>
                  <span>优先使用 GPT-Live-1.2 全双工实时语音；若账号暂未开通将自动回退 GPT-Realtime-2.1，连续 5 分钟无对话自动暂停省额度</span>
                </div>
                <select
                  className="sd-select"
                  aria-label="实时语音引擎"
                  value={preferences.live_engine ?? "auto"}
                  onChange={(e) =>
                    onUpdatePreferences({ live_engine: e.target.value as LiveEngine })
                  }
                >
                  <option value="auto">自动（优先 GPT-Live-1.2）</option>
                  <option value="gpt-live-1.2">GPT-Live-1.2（全双工新架构）</option>
                  <option value="gpt-realtime-2.1">GPT-Realtime-2.1（经典实时语音）</option>
                </select>
              </div>
              <div className="sd-row" style={{ marginTop: 8 }}>
                <div className="sd-row-label">
                  <strong>实时音视频通道（WebRTC）</strong>
                  <span>优先使用原生 WebRTC 低延迟直连（Opus 音频 + 画面流），若网络受限自动回退 WebSocket 通道</span>
                </div>
                <select
                  className="sd-select"
                  aria-label="实时音视频通道"
                  value={preferences.live_transport ?? "auto"}
                  onChange={(e) =>
                    onUpdatePreferences({ live_transport: e.target.value as LiveTransport })
                  }
                >
                  <option value="auto">自动（WebRTC 优先 · 失败自动回退）</option>
                  <option value="webrtc">仅 WebRTC 直连（最低延迟）</option>
                  <option value="websocket">仅 WebSocket 代理（兼容企业代理）</option>
                </select>
              </div>
            </div>
          )}

          {/* 2. API Key Vault */}
          <div className={`sd-row-col ${runtime.supportsNativeBrain ? "sd-row-divider" : ""}`}>
            <div className="sd-row-head">
              <strong>API 密钥库</strong>
              <span className="sd-muted">加密存于本机凭据库 · 不回显</span>
            </div>
            <form className="sd-inline-group" onSubmit={handleSaveVaultKey}>
              <select
                className="sd-select"
                value={keyVendor}
                onChange={(e) => setKeyVendor(e.target.value)}
                aria-label="模型服务商"
              >
                {SUPPORTED_VENDORS.map((v) => (
                  <option key={v.vendor} value={v.vendor}>
                    {v.label}
                  </option>
                ))}
              </select>
              <input
                className="sd-field"
                type="password"
                value={keySecret}
                onChange={(e) => setKeySecret(e.target.value)}
                placeholder="粘贴官方 API Key"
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

          {/* 3. Version & Auto-Update */}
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
                      <strong>
                        {updateInfo.releaseName || `VoxPilot v${updateInfo.latestVersion}`}
                      </strong>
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
                                ? updateInfo.updateMode === "delta"
                                  ? "校验通过，正在秒速应用增量补丁并重启 VoxPilot…"
                                  : "校验通过，正在自动安装并重启 VoxPilot…"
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
                    当前遇到 GitHub 匿名限流，可展开下方「高级与开发者选项」填入只读更新令牌。
                  </div>
                )}
                {updateError && <div className="sd-hint">{updateError}</div>}
              </div>
            )}
          </div>

          {/* 4. Collapsible Advanced & Developer Options (hidden by default!) */}
          <div className="sd-row-col sd-row-divider">
            <button
              type="button"
              className="sd-advanced-toggle"
              aria-expanded={showAdvanced}
              onClick={() => setShowAdvanced((v) => !v)}
            >
              <span>{showAdvanced ? "▾" : "▸"} 高级与开发者选项（一般无需修改）</span>
              <span className="sd-muted">{showAdvanced ? "收起" : "展开"}</span>
            </button>

            {showAdvanced && (
              <div className="sd-advanced-panel">
                <div className="sd-row">
                  <div className="sd-row-label">
                    <strong>截屏隐身护盾</strong>
                    <span>AI 截屏时自动隐藏浮条防误看（用远程桌面录屏时可关闭）</span>
                  </div>
                  <ToggleSwitch
                    checked={captureShield}
                    label="截屏隐身护盾"
                    onChange={onCaptureShieldChange}
                  />
                </div>

                <div className="sd-row">
                  <div className="sd-row-label">
                    <strong>静音自动过滤（省额度）</strong>
                    <span>实时语音时自动过滤安静和风扇噪音，不说话不上传音频</span>
                  </div>
                  <ToggleSwitch
                    checked={preferences.smart_vad !== false}
                    label="静音自动过滤"
                    onChange={(next) => onUpdatePreferences({ smart_vad: next })}
                  />
                </div>

                <div className="sd-row">
                  <div className="sd-row-label">
                    <strong>操作时保持输入框焦点</strong>
                    <span>操作其他软件时仍可直接打字纠偏</span>
                  </div>
                  <select
                    className="sd-select"
                    value={preferences.keep_focus}
                    onChange={(e) =>
                      onUpdatePreferences({ keep_focus: e.target.value as KeepFocusMode })
                    }
                  >
                    <option value="automatic">自动</option>
                    <option value="always">始终保持</option>
                    <option value="never">关闭</option>
                  </select>
                </div>

                {/* Per-app notes */}
                <div className="sd-row-col sd-row-divider">
                  <div className="sd-row-head">
                    <strong>分软件专属规则</strong>
                    <span className="sd-muted">仅在该软件生效</span>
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
                    <button
                      type="submit"
                      className="sd-btn-ghost"
                      disabled={!runtime.supportsNativeBrain}
                    >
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

                {/* Custom provider & local brain process */}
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
                        {brainProcess?.running ? "应用/重启" : "启动"}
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

                {/* WebSocket & Mobile PWA Pairing */}
                <div className="sd-row-col sd-row-divider">
                  <div className="sd-row-head">
                    <strong>大脑连接地址（WebSocket）</strong>
                    <span className={connection === "connected" ? "sd-ok" : "sd-muted"}>
                      {connection === "connected" ? "已连接" : connectionDetail || "未连接"}
                    </span>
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
                  <div className="sd-row-head" style={{ marginTop: 4 }}>
                    <strong>手机网页遥控配对</strong>
                    <button type="button" className="sd-text-btn" onClick={handleCopyPairing}>
                      复制配对链接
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

                {/* Native Rust Agent */}
                {runtime.supportsNativeAgent && (
                  <div className="sd-row-col sd-row-divider">
                    <div className="sd-row-head">
                      <strong>Windows 原生键鼠与抓屏引擎</strong>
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
                          启动后台引擎
                        </button>
                      )}
                    </div>
                  </div>
                )}

                {/* Optional GitHub Read-only Update Token */}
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
                            setUpdateTokenMsg("已加密保存并检查了最新版本。");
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
                          placeholder="仅限匿名限流或私有 Fork 使用（github_pat_...）"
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

                {/* Instant Command Chips + Reset Memory */}
                <div className="sd-row-col sd-row-divider">
                  <div className="sd-row-head">
                    <strong>免模型快捷测试</strong>
                    <button type="button" className="sd-btn-danger-link" onClick={onResetMemory}>
                      重置会话记忆
                    </button>
                  </div>
                  <div className="sd-chip-row">
                    {INSTANT_PRESETS.map((p) => (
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
              </div>
            )}
          </div>
        </div>
      )}

      {/* Tab 4: Compact Activity & Diagnostics Drawer */}
      {activeSection === "activity" && (
        <div className="sd-settings-body">
          {tasks.length > 0 && (
            <div className="sd-row-col">
              <div className="sd-row-head">
                <strong>任务 ({tasks.length})</strong>
              </div>
              <div className="sd-list">
                {tasks.slice(0, 6).map((t) => (
                  <div key={String(t.task_id)} className="sd-list-item">
                    <div className="sd-list-head">
                      <span className="sd-list-title">{t.title}</span>
                      <span className="sd-muted">{t.state}</span>
                    </div>
                    <div className="sd-inline-group">
                      <button
                        type="button"
                        className="sd-btn-ghost"
                        onClick={() => onTaskAction("task.activate", t.task_id)}
                      >
                        重跑
                      </button>
                      {t.state !== "done" && (
                        <button
                          type="button"
                          className="sd-btn-ghost"
                          onClick={() => onTaskAction("task.finish", t.task_id)}
                        >
                          完成
                        </button>
                      )}
                      <button
                        type="button"
                        className="sd-btn-ghost"
                        onClick={() => onTaskAction("task.dismiss", t.task_id)}
                      >
                        移除
                      </button>
                    </div>
                  </div>
                ))}
              </div>
            </div>
          )}

          {/* Encrypted Local Task Workspace & Task Session Recordings */}
          <div className="sd-row-col">
            <div className="sd-row-head">
              <strong>加密任务工作区与过程录像</strong>
              <div className="sd-inline-group">
                <span className="sd-key-pill is-saved" style={{ fontSize: 11 }}>
                  {workspaceSnapshot?.dpapi_backed ? "SQLite · Windows DPAPI 加密" : "SQLite 本地加密"}
                </span>
                <button
                  type="button"
                  className="sd-btn-ghost"
                  onClick={() => {
                    onRefreshWorkspace();
                    setWsMsg("已刷新工作区与录像索引。");
                  }}
                >
                  刷新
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
            </div>

            <div className="sd-row" style={{ marginTop: 4 }}>
              <div className="sd-row-label">
                <strong>自动保存任务过程录像</strong>
                <span>每次多步操作自动录制（隐私框已提前涂黑），保存为离线 HTML5 交互回放（装有 ffmpeg 时同步导出 MP4）</span>
              </div>
              <ToggleSwitch
                checked={preferences.save_recordings !== false}
                label="自动保存任务过程录像"
                onChange={(next) => onUpdatePreferences({ save_recordings: next })}
              />
            </div>

            {wsMsg && <div className="sd-hint">{wsMsg}</div>}

            {/* Saved Session Recordings */}
            <div className="sd-row-head" style={{ marginTop: 6 }}>
              <strong>任务过程回放 ({workspaceSnapshot?.recordings?.length ?? 0})</strong>
              <span className="sd-muted">仅存本机 · 可随时一键删除</span>
            </div>
            {workspaceSnapshot && workspaceSnapshot.recordings.length > 0 ? (
              <div className="sd-list">
                {workspaceSnapshot.recordings.slice(0, 10).map((rec) => (
                  <div key={rec.id} className="sd-list-item">
                    <div className="sd-list-head">
                      <span className="sd-list-title">{rec.title || "任务回放"}</span>
                      <span className="sd-muted">
                        {rec.frame_count} 帧 · {rec.duration_s.toFixed(1)}s · {formatTimeShort(rec.created_at)}
                      </span>
                    </div>
                    <div className="sd-inline-group">
                      {runtime.supportsNativeBrain && (rec.mp4_path || rec.file_path) && (
                        <button
                          type="button"
                          className="sd-btn-primary"
                          style={{ fontSize: 11, padding: "2px 9px" }}
                          onClick={async () => {
                            try {
                              await onOpenLocalPath(rec.mp4_path || rec.file_path);
                            } catch (err) {
                              setWsMsg(err instanceof Error ? err.message : String(err));
                            }
                          }}
                        >
                          {rec.mp4_path ? "播放 MP4" : "打开回放"}
                        </button>
                      )}
                      {runtime.supportsNativeBrain && rec.mp4_path && rec.file_path && (
                        <button
                          type="button"
                          className="sd-btn-ghost"
                          style={{ fontSize: 11, padding: "2px 8px" }}
                          onClick={async () => {
                            try {
                              await onOpenLocalPath(rec.file_path);
                            } catch (err) {
                              setWsMsg(err instanceof Error ? err.message : String(err));
                            }
                          }}
                        >
                          HTML5 回放
                        </button>
                      )}
                      <button
                        type="button"
                        className="sd-btn-ghost"
                        style={{ fontSize: 11, padding: "2px 8px" }}
                        onClick={() => {
                          onDeleteRecording(rec.id);
                          setWsMsg(`已删除录像：${rec.title}`);
                        }}
                      >
                        删除
                      </button>
                    </div>
                  </div>
                ))}
              </div>
            ) : (
              <div className="sd-muted">暂无已保存的任务录像；开启上方开关并执行多步任务后自动生成。</div>
            )}

            {/* Virtual Task Scratchpad Files (VFS) */}
            <div className="sd-row-head" style={{ marginTop: 8 }}>
              <strong>虚拟草稿本（任务共享加密文件 · {workspaceSnapshot?.files?.length ?? 0}）</strong>
              <span className="sd-muted">数据经加密存入本地 SQLite</span>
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
                setWsMsg(`已加密保存虚拟文件：${p}`);
              }}
            >
              <div className="sd-inline-group">
                <input
                  className="sd-field"
                  type="text"
                  value={wsFilePath}
                  onChange={(e) => setWsFilePath(e.target.value)}
                  placeholder="虚拟路径（如 notes/todo.md）"
                />
                <button type="submit" className="sd-btn-ghost" disabled={!wsFilePath.trim()}>
                  保存文件
                </button>
              </div>
              <textarea
                className="sd-textarea"
                rows={2}
                value={wsFileContent}
                onChange={(e) => setWsFileContent(e.target.value)}
                placeholder="输入给 AI 参考或暂存的任务草稿内容（如清单、模板、核对项）…"
              />
            </form>
            {workspaceSnapshot && workspaceSnapshot.files.length > 0 && (
              <div className="sd-list">
                {workspaceSnapshot.files.slice(0, 8).map((f) => (
                  <div key={f.id || f.path} className="sd-list-item">
                    <div className="sd-list-head">
                      <span className="sd-list-title">{f.path}</span>
                      <span className="sd-muted">
                        v{f.revision} · {f.byte_count}B
                      </span>
                    </div>
                    {f.preview && <div className="sd-hint">{f.preview}</div>}
                    <div className="sd-inline-group">
                      <button
                        type="button"
                        className="sd-btn-ghost"
                        style={{ fontSize: 11, padding: "2px 8px" }}
                        onClick={() => {
                          setWsFilePath(f.path);
                          setWsFileContent(f.content ?? f.preview ?? "");
                        }}
                      >
                        编辑
                      </button>
                      <button
                        type="button"
                        className="sd-btn-ghost"
                        style={{ fontSize: 11, padding: "2px 8px" }}
                        onClick={() => {
                          onDeleteWorkspaceFile(f.path);
                          setWsMsg(`已删除虚拟文件：${f.path}`);
                        }}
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
              <strong>最近执行记录</strong>
              <div className="sd-inline-group">
                <button
                  type="button"
                  className="sd-btn-ghost"
                  onClick={async () => {
                    const displayInfo =
                      memorySnapshot?.displays && memorySnapshot.displays.length > 0
                        ? ` · 显示器=${memorySnapshot.displays.length}块[${memorySnapshot.displays
                            .map(
                              (d) =>
                                `#${d.display_id}${d.is_main ? "主" : "副"}:${d.width_px}x${d.height_px}@${Math.round(
                                  (d.dpi_scale || 1) * 100,
                                )}%(${d.aspect_label}->${d.capture_w}x${d.capture_h})`,
                            )
                            .join(", ")}] · 目标屏=${preferences.target_display || "自动"}`
                        : "";
                    const lines = [
                      `VoxPilot v${runtime.appVersion} (${runtime.os}) · 模式=${preferences.mode} · 连接=${connection}${displayInfo}`,
                      ...timeline.slice(-40).map((item) => {
                        const t = formatTimeShort(item.ts);
                        const lbl = KIND_LABELS[item.kind] ?? item.kind;
                        return `[${t}] [${lbl}] ${item.title}${item.detail ? ` (${item.detail})` : ""}`;
                      }),
                    ].join("\n");
                    try {
                      await navigator.clipboard.writeText(lines);
                      setCopyLogNotice("已复制最近 40 条诊断日志。");
                    } catch {
                      setCopyLogNotice("无法自动写入剪贴板，请手动选中复制。");
                    }
                  }}
                  disabled={timeline.length === 0}
                >
                  复制日志
                </button>
                <button
                  type="button"
                  className="sd-btn-ghost"
                  onClick={() => {
                    onClearTimeline();
                    setCopyLogNotice("已清空本地记录。");
                  }}
                  disabled={timeline.length === 0}
                >
                  清空
                </button>
              </div>
            </div>
            <div className="sd-inline-group" style={{ marginBottom: 4 }}>
              {(
                [
                  ["all", `全部 (${timeline.length})`],
                  ["command", `动作 (${timeline.filter((x) => x.kind === "command").length})`],
                  ["error", `报错 (${timeline.filter((x) => x.kind === "error").length})`],
                ] as const
              ).map(([id, label]) => (
                <button
                  key={id}
                  type="button"
                  className={`sd-subtab ${activityFilter === id ? "is-active" : ""}`}
                  onClick={() => setActivityFilter(id)}
                >
                  {label}
                </button>
              ))}
            </div>
            {copyLogNotice && <div className="sd-hint">{copyLogNotice}</div>}
            {(() => {
              const filtered =
                activityFilter === "all"
                  ? timeline
                  : timeline.filter((x) => x.kind === activityFilter);
              if (filtered.length === 0) {
                return (
                  <div className="sd-muted">
                    {activityFilter === "error" ? "暂无报错记录，一切顺畅。" : "尚无执行记录。"}
                  </div>
                );
              }
              return (
                <div className="sd-list">
                  {filtered
                    .slice(-30)
                    .reverse()
                    .map((item) => (
                      <div key={item.id} className="sd-list-item">
                        <div className="sd-list-head">
                          <span
                            className="sd-list-title"
                            style={item.kind === "error" ? { color: "var(--sd-err)" } : undefined}
                          >
                            {item.title}
                          </span>
                          <span className="sd-muted">
                            {KIND_LABELS[item.kind] ?? item.kind} · {formatTimeShort(item.ts)}
                          </span>
                        </div>
                        {item.detail && <div className="sd-hint">{item.detail}</div>}
                      </div>
                    ))}
                </div>
              );
            })()}
          </div>
        </div>
      )}
    </div>
  );
};
