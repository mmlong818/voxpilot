import React, { useEffect, useState } from "react";
import type { ReplyBubbleSize, ReplyBubbleStyle } from "../bridge/platform";
import type { ConnectionStatus } from "../protocol/client";
import type {
  ConfirmRequestData,
  DemoStateData,
  DockPosition,
  SessionMode,
  TaskProgressData,
} from "../protocol/types";

interface SkydiveDockProps {
  connection: ConnectionStatus;
  label: string;
  mode: SessionMode;
  inputText: string;
  recording: boolean;
  liveOn?: boolean;
  liveReconnecting?: string | null;
  dockPosition: DockPosition;
  replyStyle?: ReplyBubbleStyle;
  replySize?: ReplyBubbleSize;
  allowedApp?: string;
  settingsOpen: boolean;
  guideOpen?: boolean;
  hasUpdate?: boolean;
  demoState?: DemoStateData | null;
  taskProgress?: TaskProgressData | null;
  lastReply: string | null;
  elevatedRequired?: string | null;
  isElevated?: boolean;
  pendingConfirm: ConfirmRequestData | null;
  inputRef?: React.RefObject<HTMLInputElement | null>;
  onInputChange: (value: string) => void;
  onSubmitText: (reopenOnComplete?: boolean) => void;
  onToggleVoice: () => void;
  onCycleMode: () => void;
  onStop: () => void;
  onCycleSnap: () => void;
  onOpenGuide: () => void;
  onToggleSettings: () => void;
  onDismissReply: () => void;
  onClearAllowedApp?: () => void;
  onStopDemo?: () => void;
  onCancelDemo?: () => void;
  onRelaunchAdmin?: () => Promise<void>;
  onConfirmDecision: (confirmId: string, approved: boolean) => void;
}

const SPECIAL_MODE_BADGE: Partial<
  Record<SessionMode, { label: string; title: string; style?: React.CSSProperties }>
> = {
  guide: {
    label: "只指路",
    title: "当前为「只指路」教学模式（不动鼠标，仅画圈指引）；点击切换模式",
    style: {
      border: "1px solid rgba(14, 165, 233, 0.45)",
      background: "rgba(224, 242, 254, 0.9)",
      color: "#0369a1",
    },
  },
  background: {
    label: "后台",
    title: "当前为「后台」模式（尽量不抢真鼠标）；点击切换模式",
    style: {
      border: "1px solid rgba(139, 92, 246, 0.45)",
      background: "rgba(237, 233, 254, 0.9)",
      color: "#5b21b6",
    },
  },
  "dry-run": {
    label: "演练",
    title: "当前为「演练」模式（只展示不真实点击）；点击切换模式",
  },
};

const SNAP_TITLES: Record<DockPosition, string> = {
  left: "当前停靠：左上（点击切换停靠位置）",
  center: "当前停靠：顶部居中（点击切换停靠位置）",
  right: "当前停靠：右上（点击切换停靠位置）",
};

export const SkydiveDock: React.FC<SkydiveDockProps> = ({
  connection,
  label,
  mode,
  inputText,
  recording,
  liveOn = false,
  liveReconnecting = null,
  dockPosition,
  replyStyle = "glass",
  replySize = "normal",
  allowedApp = "",
  settingsOpen,
  guideOpen = false,
  hasUpdate = false,
  demoState = null,
  taskProgress = null,
  lastReply,
  elevatedRequired = null,
  isElevated = false,
  pendingConfirm,
  inputRef,
  onInputChange,
  onSubmitText,
  onToggleVoice,
  onCycleMode,
  onStop,
  onCycleSnap,
  onOpenGuide,
  onToggleSettings,
  onDismissReply,
  onClearAllowedApp,
  onStopDemo,
  onCancelDemo,
  onRelaunchAdmin,
  onConfirmDecision,
}) => {
  const [countdown, setCountdown] = useState<number>(pendingConfirm?.countdown_s ?? 15);
  const [confirmReady, setConfirmReady] = useState<boolean>(false);

  useEffect(() => {
    if (!pendingConfirm) {
      setConfirmReady(false);
      return;
    }
    setConfirmReady(false);
    // Anti-typeahead guard: prevent a stray Enter/Space pressed right as the card pops up
    // from accidentally approving a high-risk action.
    const readyTimer = window.setTimeout(() => setConfirmReady(true), 450);
    setCountdown(Math.max(1, Math.round(pendingConfirm.countdown_s)));
    const timer = window.setInterval(() => {
      setCountdown((prev) => {
        if (prev <= 1) {
          window.clearInterval(timer);
          onConfirmDecision(pendingConfirm.confirm_id, false);
          return 0;
        }
        return prev - 1;
      });
    }, 1000);
    return () => {
      window.clearTimeout(readyTimer);
      window.clearInterval(timer);
    };
  }, [pendingConfirm, onConfirmDecision]);

  // Skydive ClickPacing: press Tab to approve a pending safety review immediately, Esc to cancel.
  useEffect(() => {
    if (!pendingConfirm) return;
    const onConfirmKey = (e: KeyboardEvent) => {
      if (e.key === "Tab" && confirmReady) {
        e.preventDefault();
        onConfirmDecision(pendingConfirm.confirm_id, true);
      } else if (e.key === "Escape") {
        e.preventDefault();
        onConfirmDecision(pendingConfirm.confirm_id, false);
      }
    };
    window.addEventListener("keydown", onConfirmKey, true);
    return () => window.removeEventListener("keydown", onConfirmKey, true);
  }, [pendingConfirm, confirmReady, onConfirmDecision]);

  const lower = label.toLowerCase();
  const isWorking = lower.includes("work") || lower.includes("think") || lower.includes("wait");
  const showStop = recording || liveOn || Boolean(liveReconnecting) || isWorking || Boolean(pendingConfirm);
  const specialModeBadge = SPECIAL_MODE_BADGE[mode];
  const isOffline = connection !== "connected";

  const snapBarX = dockPosition === "left" ? 5 : dockPosition === "right" ? 13 : 9;

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    if (!inputText.trim()) return;
    onSubmitText(false);
  };

  return (
    <div className="sd-dock-stack">
      {/* Core Skydive Top Floating Pill */}
      <div className="sd-pill" data-tauri-drag-region>
        <button
          type="button"
          className={`sd-icon-btn sd-snap-btn ${isOffline ? "is-offline" : ""}`}
          title={
            isOffline
              ? "正在连接内置大脑…（点击可切换停靠位置）"
              : isWorking
                ? "AI 正在处理中…（点击可切换停靠位置）"
                : SNAP_TITLES[dockPosition]
          }
          aria-label="切换停靠位置"
          onClick={onCycleSnap}
        >
          {isWorking ? (
            <span className="sd-spinner" aria-hidden="true" />
          ) : (
            <svg
              className="sd-svg-icon"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="1.9"
              strokeLinecap="round"
              strokeLinejoin="round"
              aria-hidden="true"
            >
              <rect x="3" y="4.5" width="18" height="15" rx="3" />
              <line x1={snapBarX} y1="8.5" x2={snapBarX + 6} y2="8.5" strokeWidth="2.4" />
            </svg>
          )}
        </button>

        <form className="sd-input-form" onSubmit={handleSubmit}>
          <input
            ref={inputRef}
            className="sd-input"
            type="text"
            value={inputText}
            onChange={(e) => onInputChange(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
                e.preventDefault();
                if (inputText.trim()) onSubmitText(true);
              } else if (e.key === "Escape" && !pendingConfirm) {
                if (inputText) {
                  e.preventDefault();
                  onInputChange("");
                } else {
                  e.currentTarget.blur();
                }
              }
            }}
            placeholder={
              connection === "connected"
                ? liveReconnecting
                  ? `${liveReconnecting}（也可直接输入指令排队）`
                  : liveOn
                    ? "正在听你说话… 也可直接打字补充"
                    : "说话或输入指令，回车执行（Ctrl+回车完成后自动聚焦）…"
                : "正在连接内置大脑，也可点右侧 ⚙ 查看…"
            }
            aria-label="向 VoxPilot 输入指令"
          />
        </form>

        {specialModeBadge && (
          <button
            type="button"
            className="sd-key-pill"
            style={{
              flexShrink: 0,
              cursor: "pointer",
              fontSize: 11,
              padding: "3px 8px",
              ...(specialModeBadge.style ?? {}),
            }}
            title={specialModeBadge.title}
            onClick={onCycleMode}
          >
            {specialModeBadge.label}
          </button>
        )}

        {allowedApp.trim() && (
          <button
            type="button"
            className="sd-key-pill is-saved"
            style={{
              flexShrink: 0,
              cursor: "pointer",
              fontSize: 11,
              padding: "3px 8px",
              border: "1px solid rgba(217, 119, 6, 0.35)",
              background: "rgba(254, 243, 199, 0.85)",
              color: "#92400e",
            }}
            title={`当前仅限操作「${allowedApp}」，点击解除锁定`}
            onClick={() => onClearAllowedApp?.()}
          >
            🔒 {allowedApp} ×
          </button>
        )}

        <button
          type="button"
          className={`sd-voice-btn ${recording || liveOn ? "is-listening" : ""}`}
          title={recording || liveOn ? "点击停止语音" : "点击开始语音控制（快捷键 Ctrl+D）"}
          onClick={onToggleVoice}
        >
          {recording || liveOn ? (
            <>
              <span className="sd-waveform" aria-hidden="true">
                <span className="sd-wave-bar" />
                <span className="sd-wave-bar" />
                <span className="sd-wave-bar" />
                <span className="sd-wave-bar" />
                <span className="sd-wave-bar" />
              </span>
              <span>{liveOn ? "实时看屏" : "聆听中"}</span>
            </>
          ) : (
            <>
              <svg
                className="sd-svg-icon"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                strokeWidth="2.2"
                strokeLinecap="round"
                strokeLinejoin="round"
                aria-hidden="true"
              >
                <rect x="9" y="2" width="6" height="12" rx="3" />
                <path d="M5 10a7 7 0 0 0 14 0" />
                <line x1="12" y1="19" x2="12" y2="22" />
              </svg>
              <span>{isWorking ? "插话" : "说话"}</span>
            </>
          )}
        </button>

        {showStop && (
          <button
            type="button"
            className="sd-stop-btn"
            title="立即停止（双击 Esc）"
            onClick={onStop}
          >
            <span className="sd-stop-square" />
            <span>停止</span>
          </button>
        )}

        <button
          type="button"
          className={`sd-icon-btn ${guideOpen ? "is-active" : ""}`}
          title="使用指南与常用示例"
          aria-label="使用指南"
          aria-expanded={guideOpen}
          onClick={onOpenGuide}
        >
          <svg
            className="sd-svg-icon"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            strokeWidth="2.1"
            strokeLinecap="round"
            strokeLinejoin="round"
            aria-hidden="true"
          >
            <circle cx="12" cy="12" r="9.5" />
            <path d="M9.4 9.5a2.7 2.7 0 0 1 5.1 1c0 1.7-2.5 2.1-2.5 3.7" />
            <circle cx="12" cy="17.2" r="0.6" fill="currentColor" stroke="none" />
          </svg>
        </button>

        <button
          type="button"
          className={`sd-icon-btn ${settingsOpen && !guideOpen ? "is-active" : ""}`}
          title={hasUpdate ? "设置（发现新版本可升级）" : "VoxPilot 设置"}
          aria-label="VoxPilot 设置"
          aria-expanded={settingsOpen && !guideOpen}
          onClick={onToggleSettings}
          style={{ position: "relative" }}
        >
          <svg
            className="sd-svg-icon"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            strokeWidth="2"
            strokeLinecap="round"
            strokeLinejoin="round"
            aria-hidden="true"
          >
            <circle cx="12" cy="12" r="3" />
            <path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09a1.65 1.65 0 0 0-1-1.51 1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09a1.65 1.65 0 0 0 1.51-1 1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33h.09a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51h.09a1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82v.09a1.65 1.65 0 0 0 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z" />
          </svg>
          {hasUpdate && <span className="sd-badge-dot" aria-hidden="true" />}
        </button>
      </div>

      {/* Inline Consequential Action Review Pill (Skydive-style safety pause) */}
      {pendingConfirm && (
        <div className="sd-review-card" role="alertdialog" aria-modal="false">
          <div className="sd-review-head">
            <div className="sd-review-title-wrap">
              <span className="sd-badge-warn">暂停审核</span>
              <span className="sd-review-title">{pendingConfirm.summary}</span>
            </div>
            <span className="sd-review-timer">{countdown}s 后自动取消</span>
          </div>
          <p className="sd-review-desc">
            涉及对外发送、付款或不可恢复操作。核对无误后可按 Tab 一键继续，或按 Esc 取消。
          </p>
          <div className="sd-review-actions">
            <button
              type="button"
              className="sd-btn-ghost"
              onClick={() => onConfirmDecision(pendingConfirm.confirm_id, false)}
            >
              取消操作 (Esc)
            </button>
            <button
              type="button"
              className="sd-btn-primary"
              disabled={!confirmReady}
              onClick={() => {
                if (!confirmReady) return;
                onConfirmDecision(pendingConfirm.confirm_id, true);
              }}
            >
              {confirmReady ? "确认并继续 (Tab)" : "请先核对…"}
            </button>
          </div>
        </div>
      )}

      {/* Live Voice Auto-Reconnect Status Banner (Skydive-style SessionRecovery) */}
      {liveReconnecting && !pendingConfirm && !demoState?.recording && (
        <div
          className="sd-progress-pill is-recovering"
          role="status"
          aria-live="polite"
          style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 10 }}
        >
          <span className="sd-progress-text">🔄 {liveReconnecting}</span>
          <button
            type="button"
            className="sd-btn-ghost"
            style={{ fontSize: 11, padding: "2px 8px", flexShrink: 0 }}
            onClick={onStop}
          >
            取消重连 (Esc)
          </button>
        </div>
      )}

      {/* Live Watch-Me-Do Demonstration Recording Bar */}
      {demoState?.recording && !pendingConfirm && (
        <div className="sd-demo-bar" role="status" aria-live="polite">
          <div className="sd-demo-bar-text">
            <span className="sd-demo-pulse" aria-hidden="true" />
            <strong>
              示范录制中 · 已记录 {demoState.steps_count} 步
              {demoState.apps && demoState.apps.length > 0 ? `（${demoState.apps[0]}）` : ""}
            </strong>
          </div>
          <div className="sd-inline-group">
            <button
              type="button"
              className="sd-btn-primary"
              onClick={() => onStopDemo?.()}
            >
              完成保存
            </button>
            <button
              type="button"
              className="sd-btn-ghost"
              onClick={() => onCancelDemo?.()}
            >
              取消
            </button>
          </div>
        </div>
      )}

      {/* Multi-Step Task Live Progress & Auto Self-Recovery Pill */}
      {taskProgress && taskProgress.status !== "done" && !pendingConfirm && !demoState?.recording && (
        <div
          className={`sd-progress-pill ${taskProgress.status === "recovering" ? "is-recovering" : ""}`}
          role="status"
          aria-live="polite"
        >
          <div className="sd-progress-head">
            <span className="sd-progress-text">
              {taskProgress.status === "recovering" ? "🔄 自动换招 · " : ""}
              {taskProgress.summary || `第 ${taskProgress.step} 步执行中…`}
            </span>
            <span className="sd-progress-meta">
              {taskProgress.step}/{taskProgress.max_steps}
            </span>
          </div>
          <div className="sd-progress-track">
            <div
              className="sd-progress-fill"
              style={{
                width: `${Math.min(100, Math.max(12, Math.round((taskProgress.step / Math.max(1, taskProgress.max_steps)) * 100)))}%`,
              }}
            />
          </div>
        </div>
      )}

      {/* Fast On-Screen Text Reply Bubble */}
      {lastReply && !pendingConfirm && !demoState?.recording && (
        <div
          className={`sd-reply-bubble is-style-${replyStyle} is-size-${replySize}`}
          role="status"
          aria-live="polite"
        >
          <span className="sd-reply-text">{lastReply}</span>
          {elevatedRequired && !isElevated && onRelaunchAdmin && (
            <button
              type="button"
              className="sd-btn-primary"
              style={{ fontSize: 11, padding: "3px 9px", flexShrink: 0 }}
              title="当前目标窗口以管理员权限运行，点击触发 UAC 提权重启 VoxPilot"
              onClick={() => void onRelaunchAdmin()}
            >
              以管理员身份重启
            </button>
          )}
          <button
            type="button"
            className="sd-reply-close"
            aria-label="关闭提示"
            onClick={onDismissReply}
          >
            ✕
          </button>
        </div>
      )}
    </div>
  );
};
