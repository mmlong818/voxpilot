import React, { useState } from "react";
import { buildPairingUrl } from "../bridge/pairing";
import {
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
  ModelSpeed,
  MouseSpeed,
  RoutineItem,
  SessionMode,
  SessionPreferences,
  TaskUpdatedData,
} from "../protocol/types";
import type { TimelineEntry } from "../state/sessionReducer";

interface SkydiveSettingsProps {
  connection: ConnectionStatus;
  connectionDetail: string;
  brainUrl: string;
  remoteToken: string;
  preferences: SessionPreferences;
  dockPosition: DockPosition;
  replyStyle: ReplyBubbleStyle;
  replySize: ReplyBubbleSize;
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
  canSaveLastRoutine: boolean;
  lastRoutineTitle: string;
  onClose: () => void;
  onUpdatePreferences: (patch: Partial<SessionPreferences>) => void;
  onDockPositionChange: (pos: DockPosition) => void;
  onReplyStyleChange: (style: ReplyBubbleStyle) => void;
  onReplySizeChange: (size: ReplyBubbleSize) => void;
  onCaptureShieldChange: (enabled: boolean) => void;
  onLaunchCleanBrowser: (url?: string, lockCage?: boolean) => Promise<void>;
  onResetCleanBrowser: () => Promise<void>;
  onSaveLastRoutine: (name?: string) => void;
  onDeleteRoutine: (name: string) => void;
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

const MODES: ReadonlyArray<{ id: SessionMode; label: string }> = [
  { id: "dry-run", label: "演练" },
  { id: "background", label: "后台" },
  { id: "drive", label: "代操作" },
  { id: "guide", label: "只指路" },
];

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

export const SkydiveSettings: React.FC<SkydiveSettingsProps> = ({
  connection,
  connectionDetail,
  brainUrl,
  remoteToken,
  preferences,
  dockPosition,
  replyStyle,
  replySize,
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
  canSaveLastRoutine,
  lastRoutineTitle,
  onClose,
  onUpdatePreferences,
  onDockPositionChange,
  onReplyStyleChange,
  onReplySizeChange,
  onCaptureShieldChange,
  onLaunchCleanBrowser,
  onResetCleanBrowser,
  onSaveLastRoutine,
  onDeleteRoutine,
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
  const [section, setSection] = useState<"skydive" | "advanced" | "activity">("skydive");
  const [activityFilter, setActivityFilter] = useState<"all" | "command" | "error">("all");
  const [copyLogNotice, setCopyLogNotice] = useState("");
  const [customCageInput, setCustomCageInput] = useState("");
  const [cleanBrowserUrl, setCleanBrowserUrl] = useState("");
  const [sandboxMsg, setSandboxMsg] = useState("");
  const [launchingBrowser, setLaunchingBrowser] = useState(false);
  const [maskedAppsInput, setMaskedAppsInput] = useState(preferences.privacy_masked_apps ?? "");
  const [routineNameInput, setRoutineNameInput] = useState("");
  const [routineMsg, setRoutineMsg] = useState("");
  const [pairNotice, setPairNotice] = useState("");
  const [providerInput, setProviderInput] = useState("");
  const [nativeMode, setNativeMode] = useState<"dry-run" | "background">("background");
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

  const handleCopyPairing = async () => {
    if (!remoteToken.trim()) {
      setPairNotice("请先填入远程访问 Token（启动时加 --generate-token）");
      return;
    }
    const origin =
      typeof window !== "undefined" && window.location.origin.startsWith("http")
        ? window.location.origin
        : "http://127.0.0.1:5173";
    const link = buildPairingUrl(origin, brainUrl, remoteToken);
    try {
      await navigator.clipboard.writeText(link);
      setPairNotice("已复制手机配对链接（含 #token 加密片段）");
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
      setVaultMessage("已安全写入 Windows 凭据管理器（不回显明文）");
    } catch (err) {
      setVaultMessage(err instanceof Error ? err.message : String(err));
    }
  };

  return (
    <div className="sd-settings-card" role="dialog" aria-label="VoxPilot 设置">
      {/* Header & 3 clean sub-tabs */}
      <div className="sd-settings-head">
        <div className="sd-settings-tabs">
          <button
            type="button"
            className={`sd-subtab ${section === "skydive" ? "is-active" : ""}`}
            onClick={() => setSection("skydive")}
          >
            常规设置
          </button>
          <button
            type="button"
            className={`sd-subtab ${section === "advanced" ? "is-active" : ""}`}
            onClick={() => setSection("advanced")}
          >
            连接与引擎
          </button>
          <button
            type="button"
            className={`sd-subtab ${section === "activity" ? "is-active" : ""}`}
            onClick={() => setSection("activity")}
          >
            记录 ({timeline.length})
          </button>
        </div>
        <button type="button" className="sd-text-btn" onClick={onClose}>
          完成
        </button>
      </div>

      {/* Section 1: Exact Skydive Settings */}
      {section === "skydive" && (
        <div className="sd-settings-body">
          <div className="sd-row">
            <div className="sd-row-label">
              <strong>呼出快捷键</strong>
              <span>在任意软件里按下即可唤起或隐藏</span>
            </div>
            <kbd className="sd-kbd">Ctrl + Space</kbd>
          </div>

          <div className="sd-row-col">
            <div className="sd-row-head">
              <strong>自定义指令 (Custom instructions)</strong>
              <span>长期生效的偏好规则</span>
            </div>
            <textarea
              className="sd-textarea"
              rows={2}
              value={preferences.custom_instructions}
              onChange={(e) => onUpdatePreferences({ custom_instructions: e.target.value })}
              placeholder="例如：默认用中文回复；发邮件或删除文件前必须先暂停问我。"
            />
          </div>

          <div className="sd-row">
            <div className="sd-row-label">
              <strong>模型速度 (Model speed)</strong>
              <span>标准=轻量思考，极速=关闭思考（GPT-6.1 Terra 响应更快）</span>
            </div>
            <select
              className="sd-select"
              value={preferences.model_speed}
              onChange={(e) => onUpdatePreferences({ model_speed: e.target.value as ModelSpeed })}
            >
              <option value="default">标准 (Default)</option>
              <option value="fastest">极速 (Fastest)</option>
            </select>
          </div>

          <div className="sd-row">
            <div className="sd-row-label">
              <strong>鼠标速度 (Mouse speed)</strong>
              <span>调慢更容易跟看操作位置</span>
            </div>
            <select
              className="sd-select"
              value={preferences.mouse_speed}
              onChange={(e) => onUpdatePreferences({ mouse_speed: e.target.value as MouseSpeed })}
            >
              <option value="deliberate">细致 (Deliberate)</option>
              <option value="balanced">均衡 (Balanced)</option>
              <option value="fast">极速 (Fast)</option>
            </select>
          </div>

          <div className="sd-row">
            <div className="sd-row-label">
              <strong>保持输入框焦点 (Keep focus)</strong>
              <span>操作其他软件时仍可直接打字纠偏</span>
            </div>
            <select
              className="sd-select"
              value={preferences.keep_focus}
              onChange={(e) => onUpdatePreferences({ keep_focus: e.target.value as KeepFocusMode })}
            >
              <option value="automatic">自动 (Automatic)</option>
              <option value="always">始终保持</option>
              <option value="never">不自动聚焦</option>
            </select>
          </div>

          <div className="sd-row">
            <div className="sd-row-label">
              <strong>停靠位置与外观</strong>
              <span>顶部贴边摆放，随时切换深浅色</span>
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
                {theme === "light" ? "深色" : "浅色"}
              </button>
            </div>
          </div>

          <div className="sd-row">
            <div className="sd-row-label">
              <strong>屏幕文字气泡样式</strong>
              <span>自定义 VoxPilot 在屏幕上显示回复气泡的配色与字号</span>
            </div>
            <div className="sd-inline-group">
              <select
                className="sd-select"
                value={replyStyle}
                onChange={(e) => onReplyStyleChange(e.target.value as ReplyBubbleStyle)}
                aria-label="气泡配色"
              >
                <option value="glass">浅色磨砂</option>
                <option value="dark">深色高对比</option>
                <option value="accent">琥珀强调</option>
              </select>
              <select
                className="sd-select"
                value={replySize}
                onChange={(e) => onReplySizeChange(e.target.value as ReplyBubbleSize)}
                aria-label="气泡字号"
              >
                <option value="normal">标准字号</option>
                <option value="large">大字号</option>
              </select>
            </div>
          </div>

          <div className="sd-row sd-row-divider">
            <div className="sd-row-label">
              <strong>运行模式</strong>
              <span>引导模式只画圈指引，不动鼠标</span>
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

          <div className="sd-row">
            <div className="sd-row-label">
              <strong>高危操作前暂停审核</strong>
              <span>对外发送、付款或删除前等你确认</span>
            </div>
            <label className="sd-switch-label">
              <input
                type="checkbox"
                checked={preferences.confirmations}
                onChange={(e) => onUpdatePreferences({ confirmations: e.target.checked })}
              />
              <span>{preferences.confirmations ? "已开启" : "已关闭"}</span>
            </label>
          </div>

          <div className="sd-row">
            <div className="sd-row-label">
              <strong>截屏隐身护盾（防 AI 误看浮条）</strong>
              <span>AI 截屏时自动隐藏本浮条与标注层，你仍清晰可见（远程桌面可关）</span>
            </div>
            <label className="sd-switch-label">
              <input
                type="checkbox"
                checked={captureShield}
                onChange={(e) => onCaptureShieldChange(e.target.checked)}
              />
              <span>{captureShield ? "已开启" : "已关闭"}</span>
            </label>
          </div>

          <div className="sd-row-col sd-row-divider">
            <div className="sd-row-head">
              <strong>轻量软沙箱：专注单软件锁笼</strong>
              <span className="sd-muted">
                {preferences.allowed_app ? `已锁定：仅限「${preferences.allowed_app}」` : "未限制（可操作任意窗口）"}
              </span>
            </div>
            <div className="sd-hint">
              开启后，AI 只能操作你选定的这一个软件，切到微信或桌面其他窗口时会自动拦截并停手，绝不越界。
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
                  style={
                    (preferences.allowed_app || "") === val
                      ? { background: "var(--sd-accent)", color: "var(--sd-accent-fg)" }
                      : undefined
                  }
                  onClick={() => {
                    onUpdatePreferences({ allowed_app: val });
                    setSandboxMsg(val ? `软沙箱已锁定：仅允许操作「${val}」` : "已解除单软件锁笼限制");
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
                setSandboxMsg(target ? `软沙箱已锁定：仅允许操作「${target}」` : "已解除单软件锁笼限制");
              }}
            >
              <input
                className="sd-field"
                type="text"
                value={customCageInput}
                onChange={(e) => setCustomCageInput(e.target.value)}
                placeholder="或输入自定义软件名（如 微信 / excel / wps）"
              />
              <button type="submit" className="sd-btn-ghost">
                锁定
              </button>
            </form>

            <div className="sd-row-head" style={{ marginTop: 8 }}>
              <strong>AI 专属干净浏览器分身</strong>
              <span className="sd-muted">零个人密码 · 零主号 Cookie</span>
            </div>
            <div className="sd-inline-group">
              <input
                className="sd-field"
                type="text"
                value={cleanBrowserUrl}
                onChange={(e) => setCleanBrowserUrl(e.target.value)}
                placeholder="可选起始网址（如 https://example.com，留空开空白页）"
              />
              <button
                type="button"
                className="sd-btn-primary"
                disabled={launchingBrowser || !runtime.supportsNativeBrain}
                onClick={async () => {
                  setLaunchingBrowser(true);
                  setSandboxMsg("");
                  try {
                    await onLaunchCleanBrowser(cleanBrowserUrl.trim() || undefined, true);
                    setSandboxMsg("已拉起独立干净浏览器分身，并自动开启专注单软件锁笼！");
                  } catch (err) {
                    setSandboxMsg(err instanceof Error ? err.message : String(err));
                  } finally {
                    setLaunchingBrowser(false);
                  }
                }}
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
                    setSandboxMsg("已清空干净浏览器分身的全部 Cookie 与缓存数据。");
                  } catch (err) {
                    setSandboxMsg(err instanceof Error ? err.message : String(err));
                  }
                }}
              >
                清空分身
              </button>
            </div>
            {sandboxMsg && <div className="sd-hint">{sandboxMsg}</div>}
          </div>

          <div className="sd-row-col sd-row-divider">
            <div className="sd-row">
              <div className="sd-row-label">
                <strong>截屏自动隐私打码（密码框涂黑）</strong>
                <span>上传截屏给模型前，在本地自动涂黑密码输入框与隐私窗口</span>
              </div>
              <button
                type="button"
                className={`sd-switch ${preferences.privacy_mask_passwords !== false ? "is-on" : ""}`}
                role="switch"
                aria-checked={preferences.privacy_mask_passwords !== false}
                onClick={() =>
                  onUpdatePreferences({ privacy_mask_passwords: preferences.privacy_mask_passwords === false })
                }
              />
            </div>
            <form
              className="sd-inline-group"
              onSubmit={(e) => {
                e.preventDefault();
                onUpdatePreferences({ privacy_masked_apps: maskedAppsInput.trim() });
                setSandboxMsg(
                  maskedAppsInput.trim()
                    ? `已开启隐私窗口涂黑：${maskedAppsInput.trim()}`
                    : "已清空额外隐私打码软件列表",
                );
              }}
            >
              <input
                className="sd-field"
                type="text"
                value={maskedAppsInput}
                onChange={(e) => setMaskedAppsInput(e.target.value)}
                placeholder="额外涂黑软件（逗号分隔，如 1Password, KeePass, 微信）"
              />
              <button type="submit" className="sd-btn-ghost">
                保存
              </button>
            </form>

            <div className="sd-row" style={{ marginTop: 6 }}>
              <div className="sd-row-label">
                <strong>省钱静音监听（Smart VAD）</strong>
                <span>实时语音时自动过滤静音和风扇噪音，不说话不上传音频省额度</span>
              </div>
              <button
                type="button"
                className={`sd-switch ${preferences.smart_vad !== false ? "is-on" : ""}`}
                role="switch"
                aria-checked={preferences.smart_vad !== false}
                onClick={() => onUpdatePreferences({ smart_vad: preferences.smart_vad === false })}
              />
            </div>
          </div>

          <div className="sd-row-col sd-row-divider">
            <div className="sd-row-head">
              <strong>常用快捷剧本（Routine · 0 费用本地回放）</strong>
              <span className="sd-muted">{routines.length} 个已保存</span>
            </div>
            <div className="sd-hint">
              把跑通的常用步骤存成快捷剧本，下次说相同口令直接本地 0ms 回放（依然经过安全闸门和软沙箱保护）。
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
                    ? `剧本名称（默认：${lastRoutineTitle || "最近任务"}）`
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
              <div className="sd-note-list">
                {routines.map((rt) => (
                  <div key={rt.name} className="sd-note-item">
                    <div>
                      <strong>⚡ {rt.name}</strong>
                      <div className="sd-muted">
                        共 {rt.steps.length} 步 · 已本地回放 {rt.run_count ?? 0} 次
                      </div>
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

          <div className="sd-row-col sd-row-divider">
            <div className="sd-row-head">
              <strong>分软件专属规则 (Per-app notes)</strong>
              <span className="sd-muted">仅在该软件里生效，不串台</span>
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
                style={{ maxWidth: 110 }}
                type="text"
                value={noteApp}
                onChange={(e) => setNoteApp(e.target.value)}
                placeholder="软件（如 微信）"
              />
              <input
                className="sd-field"
                type="text"
                value={noteLine}
                onChange={(e) => setNoteLine(e.target.value)}
                placeholder="规则（如 发消息前必须暂停问我）"
              />
              <button type="submit" className="sd-btn-primary" disabled={!runtime.supportsNativeBrain}>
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

          <div className="sd-row-col sd-row-divider">
            <div className="sd-row-head">
              <div className="sd-inline-group">
                <strong>版本 v{runtime.appVersion}</strong>
                {updateInfo?.updateAvailable && (
                  <span className="sd-update-badge">发现新版 v{updateInfo.latestVersion}</span>
                )}
                {!updateInfo?.updateAvailable && updateTokenSaved && (
                  <span className="sd-key-pill is-saved">已配只读 Token</span>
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
                <button type="button" className="sd-btn-ghost" onClick={onReopenOnboarding}>
                  3 步引导
                </button>
                <button type="button" className="sd-btn-danger-link" onClick={onResetMemory}>
                  重置记忆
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
                      <div className="sd-inline-group">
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
                            ? "正在连接 GitHub Release 安全下载通道…"
                            : updateProgress.stage === "verifying"
                              ? "下载完成，正在逐文件校验 SHA-256 完整性…"
                              : updateProgress.stage === "installing"
                                ? updateInfo.updateMode === "delta"
                                  ? "校验通过，正在秒速应用增量补丁并自动重启 VoxPilot…"
                                  : "校验通过，正在静默安装并自动重启 VoxPilot…"
                                : `正在下载${updateInfo.updateMode === "delta" ? "增量补丁" : "安装包"} ${updateProgress.percent}%（${(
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
                      <button
                        type="button"
                        className="sd-btn-ghost"
                        disabled={installingUpdate}
                        onClick={() => void onOpenReleases()}
                      >
                        打开发布页
                      </button>
                    </div>
                  </>
                ) : (
                  <div className="sd-row-head">
                    <span className="sd-muted">
                      {updateInfo?.message ||
                        "支持免 Token 一键增量升级，启动时会自动静默检测 GitHub Releases 新版本。"}
                    </span>
                    <div className="sd-inline-group">
                      <button
                        type="button"
                        className="sd-text-btn"
                        onClick={() => setShowTokenForm((v) => !v)}
                      >
                        {showTokenForm ? "收起 Token" : updateTokenSaved ? "更换 Token" : "可选 Token"}
                      </button>
                      {updateTokenSaved && (
                        <button
                          type="button"
                          className="sd-text-btn"
                          onClick={() => {
                            void onDeleteUpdateToken();
                            setUpdateTokenMsg("已删除已保存的更新 Token");
                          }}
                        >
                          删除
                        </button>
                      )}
                      <button
                        type="button"
                        className="sd-text-btn"
                        onClick={() => void onOpenReleases()}
                      >
                        发布页
                      </button>
                    </div>
                  </div>
                )}

                {(updateInfo?.needsToken || showTokenForm) && (
                  <>
                    <div className="sd-hint">
                      公开仓库默认免填；若遇到匿名限流或使用私有 Fork，可生成仅含{" "}
                      <strong>Contents: Read-only</strong> 的只读 Token 粘贴保存：
                    </div>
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
                          setUpdateTokenMsg("已加密存入 Windows 凭据管理器，并已检查最新版本。");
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
                        placeholder="粘贴 github_pat_... 只读 Token"
                      />
                      <button type="submit" className="sd-btn-primary">
                        保存
                      </button>
                      <button
                        type="button"
                        className="sd-btn-ghost"
                        onClick={() => void onOpenTokenPage()}
                      >
                        去 GitHub 生成
                      </button>
                    </form>
                  </>
                )}

                {updateTokenMsg && <div className="sd-hint">{updateTokenMsg}</div>}
                {updateError && <div className="sd-hint">{updateError}</div>}
              </div>
            )}
          </div>
        </div>
      )}

      {/* Section 2: Brain connection, Mobile Pairing, Native Windows Engine, Key Vault */}
      {section === "advanced" && (
        <div className="sd-settings-body">
          <div className="sd-row-col">
            <div className="sd-row-head">
              <strong>大脑服务连接 (WebSocket)</strong>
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
              <button type="button" className="sd-btn-primary" onClick={onConnectToggle}>
                {connection === "connected" ? "断开" : "连接"}
              </button>
            </div>
          </div>

          <div className="sd-row-col">
            <div className="sd-row-head">
              <strong>远程令牌与手机遥控配对 (PWA)</strong>
              <button type="button" className="sd-text-btn" onClick={handleCopyPairing}>
                复制手机配对链接
              </button>
            </div>
            <input
              className="sd-field"
              type="password"
              value={remoteToken}
              onChange={(e) => onRemoteTokenChange(e.target.value)}
              placeholder="填入 --remote-token / --generate-token 令牌"
            />
            {pairNotice && <div className="sd-hint">{pairNotice}</div>}
          </div>

          {/* Native Tauri Brain + Windows WGC/UIA Engine */}
          {runtime.supportsNativeBrain && (
            <div className="sd-row-col sd-row-divider">
              <div className="sd-row-head">
                <strong>本地大脑守护进程</strong>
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
                  placeholder="默认 openai:gpt-6.1-terra（可改模型）"
                />
                <button
                  type="button"
                  className="sd-btn-primary"
                  onClick={() => void onStartLocalBrain(providerInput.trim() || undefined)}
                >
                  {brainProcess?.running ? "应用/重启" : "启动大脑"}
                </button>
                {brainProcess?.running && (
                  <button type="button" className="sd-btn-ghost" onClick={() => void onStopLocalBrain()}>
                    停止
                  </button>
                )}
              </div>
              <div className="sd-chip-row">
                {[
                  { id: "openai:gpt-6.1-terra", label: "GPT-6.1 Terra (默认·看屏专属)" },
                  { id: "openai:gpt-6-luna", label: "GPT-6 Luna (极速省钱)" },
                  { id: "openai:gpt-6.2-sol", label: "GPT-6.2 Sol (均衡)" },
                  { id: "openai:gpt-6.3-astra", label: "GPT-6.3 Astra (旗舰)" },
                ].map((m) => (
                  <button
                    key={m.id}
                    type="button"
                    className={`sd-key-pill ${brainProcess?.provider === m.id ? "is-saved" : ""}`}
                    onClick={() => {
                      setProviderInput(m.id);
                      void onStartLocalBrain(m.id);
                    }}
                  >
                    {m.label}
                  </button>
                ))}
              </div>
            </div>
          )}

          {runtime.supportsNativeAgent && (
            <div className="sd-row-col sd-row-divider">
              <div className="sd-row-head">
                <strong>Windows 原生键鼠与抓屏引擎 (Rust)</strong>
                <span className={nativeAgent?.running ? "sd-ok" : "sd-muted"}>
                  {nativeAgent?.running ? `${nativeAgent.backend} · 运行中` : "未启动"}
                </span>
              </div>
              <div className="sd-inline-group">
                <select
                  className="sd-select"
                  value={nativeMode}
                  onChange={(e) => setNativeMode(e.target.value as "dry-run" | "background")}
                >
                  <option value="background">后台绑定模式</option>
                  <option value="dry-run">安全演练模式</option>
                </select>
                <input
                  className="sd-field"
                  type="text"
                  value={privateApp}
                  onChange={(e) => setPrivateApp(e.target.value)}
                  placeholder="隐私锁定软件名（如 Chrome）"
                />
                {nativeAgent?.running ? (
                  <button type="button" className="sd-btn-ghost" onClick={() => void onStopNativeAgent()}>
                    停止
                  </button>
                ) : (
                  <button
                    type="button"
                    className="sd-btn-primary"
                    onClick={() => void onStartNativeAgent(nativeMode, privateApp)}
                  >
                    启动
                  </button>
                )}
              </div>
            </div>
          )}

          {/* Windows Credential Manager Vault */}
          <div className="sd-row-col sd-row-divider">
            <div className="sd-row-head">
              <strong>模型密钥库 (Windows 凭据管理器)</strong>
              <span className="sd-muted">只写不回显</span>
            </div>
            <form className="sd-inline-group" onSubmit={handleSaveVaultKey}>
              <select
                className="sd-select"
                value={keyVendor}
                onChange={(e) => setKeyVendor(e.target.value)}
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
                placeholder="粘贴 API Key"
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

          {/* Zero-model Chinese instant chips for quick testing */}
          <div className="sd-row-col sd-row-divider">
            <div className="sd-row-head">
              <strong>中文免模型即时指令（0ms 响应）</strong>
            </div>
            <div className="sd-chip-row">
              {INSTANT_PRESETS.map((p) => (
                <button
                  key={p.id}
                  type="button"
                  className="sd-chip"
                  onClick={() => onSendInstant(p.command)}
                >
                  {p.label}
                </button>
              ))}
            </div>
          </div>
        </div>
      )}

      {/* Section 3: Compact Activity & Tasks Drawer */}
      {section === "activity" && (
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

          <div className="sd-row-col">
            <div className="sd-row-head">
              <strong>最近任务与动作小账本</strong>
              <div className="sd-inline-group">
                <button
                  type="button"
                  className="sd-btn-ghost"
                  onClick={async () => {
                    const lines = [
                      `VoxPilot v${runtime.appVersion} (${runtime.os}) · 模式=${preferences.mode} · 连接=${connection}`,
                      ...timeline.slice(-40).map((item) => {
                        const t = formatTimeShort(item.ts);
                        const lbl = KIND_LABELS[item.kind] ?? item.kind;
                        return `[${t}] [${lbl}] ${item.title}${item.detail ? ` (${item.detail})` : ""}`;
                      }),
                    ].join("\n");
                    try {
                      await navigator.clipboard.writeText(lines);
                      setCopyLogNotice("已复制最近 40 条诊断日志，可直接发给我排查问题。");
                    } catch {
                      setCopyLogNotice("无法自动写入剪贴板，请手动选中复制。");
                    }
                  }}
                  disabled={timeline.length === 0}
                >
                  复制诊断日志
                </button>
                <button
                  type="button"
                  className="sd-btn-ghost"
                  onClick={() => {
                    onClearTimeline();
                    setCopyLogNotice("已清空本地动作记录。");
                  }}
                  disabled={timeline.length === 0}
                >
                  清空
                </button>
              </div>
            </div>
            <div className="sd-inline-group" style={{ marginBottom: 6 }}>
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
                            style={item.kind === "error" ? { color: "#dc2626" } : undefined}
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
