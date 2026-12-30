import React, { useEffect, useState } from "react";
import type { ReplyBubbleSize, ReplyBubbleStyle } from "../bridge/platform";
import type { ConnectionStatus } from "../protocol/client";
import type {
  ConfirmRequestData,
  DemoStateData,
  SessionMode,
  TaskProgressData,
} from "../protocol/types";

interface SkydiveDockProps {
  connection: ConnectionStatus;
  label: string;
  mode: SessionMode;
  recording: boolean;
  liveOn?: boolean;
  liveReconnecting?: string | null;
  replyStyle?: ReplyBubbleStyle;
  replySize?: ReplyBubbleSize;
  replyOpacity?: number;
  allowedApp?: string;
  hasUpdate?: boolean;
  demoState?: DemoStateData | null;
  taskProgress?: TaskProgressData | null;
  lastReply: string | null;
  elevatedRequired?: string | null;
  isElevated?: boolean;
  isDesktopTransparent?: boolean;
  passThrough?: boolean;
  pendingConfirm: ConfirmRequestData | null;
  onToggleVoice: () => void;
  onCycleMode: () => void;
  onStop: () => void;
  onToggleSettings: () => void;
  onDismissReply: () => void;
  onClearAllowedApp?: () => void;
  onStopDemo?: () => void;
  onCancelDemo?: () => void;
  onRelaunchAdmin?: () => Promise<void>;
  onConfirmDecision: (confirmId: string, approved: boolean) => void;
}

export const SkydiveDock: React.FC<SkydiveDockProps> = ({
  connection,
  label,
  mode,
  recording,
  liveOn = false,
  liveReconnecting = null,
  replyStyle = "glass",
  replySize = "normal",
  replyOpacity = 80,
  allowedApp = "",
  hasUpdate = false,
  demoState = null,
  taskProgress = null,
  lastReply,
  elevatedRequired = null,
  isElevated = false,
  isDesktopTransparent = false,
  passThrough = false,
  pendingConfirm,
  onToggleVoice,
  onCycleMode,
  onStop,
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
  const isWorking =
    lower.includes("work") ||
    lower.includes("think") ||
    lower.includes("wait") ||
    lower.includes("act");
  const isListening = recording || liveOn;
  const showStop = isListening || Boolean(liveReconnecting) || isWorking || Boolean(pendingConfirm);
  const isOffline = connection !== "connected";
  const opacityAlpha = Math.max(0.3, Math.min(1, Math.round(replyOpacity / 10) / 10));
  const bubbleOpacityStyle = { "--sd-reply-alpha": opacityAlpha } as React.CSSProperties;

  return (
    <div className={`sd-dock-stack ${passThrough ? "is-pass-through" : ""}`}>
      {/* Ultra-minimal Skydive-style Top Floating Microphone Orb */}
      <div
        className={`sd-pill is-minimal ${isListening ? "is-listening" : ""} ${isWorking ? "is-working" : ""}`}
        data-vox-interactive="true"
        onContextMenu={(e) => {
          e.preventDefault();
          onToggleSettings();
        }}
      >
        <button
          type="button"
          className={`sd-mic-orb ${isListening ? "is-listening" : ""} ${isWorking && !isListening ? "is-working" : ""} ${isOffline ? "is-offline" : ""}`}
          title={
            isListening
              ? "点击停止语音（右键打开设置）"
              : isOffline
                ? "正在连接内置大脑…（点击开始说话，右键打开设置）"
                : hasUpdate
                  ? "点击开始说话（发现新版本，右键托盘图标或此处可打开设置升级）"
                  : "点击开始语音控制（快捷键 Alt+Space / Ctrl+D · 右键打开设置）"
          }
          aria-label={isListening ? "停止语音" : "开始语音控制"}
          onClick={onToggleVoice}
        >
          {isListening ? (
            <>
              <span className="sd-waveform" aria-hidden="true">
                <span className="sd-wave-bar" />
                <span className="sd-wave-bar" />
                <span className="sd-wave-bar" />
                <span className="sd-wave-bar" />
                <span className="sd-wave-bar" />
              </span>
              <span className="sd-mic-label">{liveOn ? "实时看屏" : "聆听中"}</span>
            </>
          ) : isWorking ? (
            <>
              <span className="sd-spinner is-light" aria-hidden="true" />
              <span className="sd-mic-label">执行中</span>
            </>
          ) : (
            <span className="sd-mic-glyph-wrap" aria-hidden="true">
              <svg
                className="sd-mic-svg"
                viewBox="0 0 24 24"
                fill="none"
                aria-hidden="true"
              >
                <defs>
                  <linearGradient id="voxMicCapsule" x1="12" y1="2.5" x2="12" y2="14.5" gradientUnits="userSpaceOnUse">
                    <stop offset="0%" stopColor="currentColor" stopOpacity="1" />
                    <stop offset="100%" stopColor="currentColor" stopOpacity="0.76" />
                  </linearGradient>
                </defs>
                {/* Sculpted studio condenser capsule */}
                <rect x="8.6" y="2.6" width="6.8" height="11.2" rx="3.4" fill="url(#voxMicCapsule)" />
                {/* Subtle acoustic grille highlight lines */}
                <line x1="10.6" y1="6.4" x2="13.4" y2="6.4" stroke="var(--sd-mic-cutout, #0f172a)" strokeWidth="1.15" strokeLinecap="round" strokeOpacity="0.48" />
                <line x1="10.6" y1="9.1" x2="13.4" y2="9.1" stroke="var(--sd-mic-cutout, #0f172a)" strokeWidth="1.15" strokeLinecap="round" strokeOpacity="0.48" />
                {/* Refined cradle arc & weighted base */}
                <path
                  d="M5.6 10.7a6.4 6.4 0 0 0 12.8 0"
                  stroke="currentColor"
                  strokeWidth="1.95"
                  strokeLinecap="round"
                />
                <line x1="12" y1="17.1" x2="12" y2="20.6" stroke="currentColor" strokeWidth="1.95" strokeLinecap="round" />
                <line x1="8.8" y1="20.8" x2="15.2" y2="20.8" stroke="currentColor" strokeWidth="1.95" strokeLinecap="round" />
              </svg>
              <span
                className={`sd-mic-status-dot ${isOffline ? "is-offline" : "is-ready"}`}
                aria-hidden="true"
              />
            </span>
          )}
          {hasUpdate && !isListening && <span className="sd-badge-dot" aria-hidden="true" />}
        </button>

        {mode === "background" && (
          <button
            type="button"
            className="sd-key-pill"
            style={{
              flexShrink: 0,
              cursor: "pointer",
              fontSize: 11,
              padding: "3px 8px",
              border: "1px solid rgba(139, 92, 246, 0.45)",
              background: "rgba(237, 233, 254, 0.9)",
              color: "#5b21b6",
            }}
            title="当前为「后台」模式（尽量不抢真鼠标）；点击切回「代操作」"
            onClick={onCycleMode}
          >
            后台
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
      </div>

      {/* Inline Consequential Action Review Pill (Skydive-style safety pause) */}
      {pendingConfirm && (
        <div
          className="sd-review-card"
          data-vox-interactive="true"
          role="alertdialog"
          aria-modal="false"
        >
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
          className={`sd-progress-pill is-recovering ${isDesktopTransparent ? "is-click-through" : ""}`}
          role="status"
          aria-live="polite"
          style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 10 }}
        >
          <span className="sd-progress-text">🔄 {liveReconnecting}</span>
          <button
            type="button"
            className="sd-btn-ghost"
            data-vox-interactive={passThrough ? undefined : "true"}
            style={{ fontSize: 11, padding: "2px 8px", flexShrink: 0 }}
            onClick={onStop}
          >
            取消重连 (Esc)
          </button>
        </div>
      )}

      {/* Live Watch-Me-Do Demonstration Recording Bar */}
      {demoState?.recording && !pendingConfirm && (
        <div className="sd-demo-bar" data-vox-interactive="true" role="status" aria-live="polite">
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

      {/* Multi-Step Task Live Progress & Auto Self-Recovery Pill (100% click-through on desktop) */}
      {taskProgress && taskProgress.status !== "done" && !pendingConfirm && !demoState?.recording && (
        <div
          className={`sd-progress-pill ${taskProgress.status === "recovering" ? "is-recovering" : ""} ${isDesktopTransparent ? "is-click-through" : ""}`}
          style={bubbleOpacityStyle}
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

      {/* Translucent On-Screen Speech & Reply Text Box (100% click-through on desktop) */}
      {lastReply && !pendingConfirm && !demoState?.recording && (
        <div
          className={`sd-reply-bubble is-style-${replyStyle} is-size-${replySize} ${isDesktopTransparent ? "is-click-through" : ""}`}
          style={bubbleOpacityStyle}
          role="status"
          aria-live="polite"
        >
          <span className="sd-reply-text">{lastReply}</span>
          {elevatedRequired && !isElevated && onRelaunchAdmin && (
            <button
              type="button"
              className="sd-btn-primary"
              data-vox-interactive={passThrough ? undefined : "true"}
              style={{ fontSize: 11, padding: "3px 9px", flexShrink: 0 }}
              title="当前目标窗口以管理员权限运行，点击触发 UAC 提权重启 VoxPilot"
              onClick={() => void onRelaunchAdmin()}
            >
              以管理员身份重启
            </button>
          )}
          {!isDesktopTransparent && (
            <button
              type="button"
              className="sd-reply-close"
              aria-label="关闭提示"
              onClick={onDismissReply}
            >
              ✕
            </button>
          )}
        </div>
      )}
    </div>
  );
};
