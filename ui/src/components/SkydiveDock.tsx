import React, { useEffect, useState } from "react";
import type { ReplyBubbleSize, ReplyBubbleStyle } from "../bridge/platform";
import type { ConnectionStatus } from "../protocol/client";
import type { ConfirmRequestData, DockPosition, SessionMode } from "../protocol/types";

interface SkydiveDockProps {
  connection: ConnectionStatus;
  label: string;
  mode: SessionMode;
  inputText: string;
  recording: boolean;
  liveOn?: boolean;
  dockPosition: DockPosition;
  replyStyle?: ReplyBubbleStyle;
  replySize?: ReplyBubbleSize;
  allowedApp?: string;
  settingsOpen: boolean;
  lastReply: string | null;
  pendingConfirm: ConfirmRequestData | null;
  inputRef?: React.RefObject<HTMLInputElement | null>;
  onInputChange: (value: string) => void;
  onSubmitText: () => void;
  onToggleVoice: () => void;
  onCycleMode: () => void;
  onStop: () => void;
  onCycleSnap: () => void;
  onToggleSettings: () => void;
  onDismissReply: () => void;
  onClearAllowedApp?: () => void;
  onConfirmDecision: (confirmId: string, approved: boolean) => void;
}

const MODE_BADGE: Record<SessionMode, { label: string; title: string; style?: React.CSSProperties }> = {
  drive: {
    label: "代操作",
    title: "当前：代操作模式（点击切换：代操作 → 只指路 → 后台）",
  },
  guide: {
    label: "只指路",
    title: "当前：只指路教学模式（绝不动鼠标，只在屏幕画圈讲解；点击切换）",
    style: {
      border: "1px solid rgba(14, 165, 233, 0.45)",
      background: "rgba(224, 242, 254, 0.9)",
      color: "#0369a1",
    },
  },
  background: {
    label: "后台",
    title: "当前：后台静默模式（优先 UIA 无感操作不抢鼠标；点击切换）",
    style: {
      border: "1px solid rgba(139, 92, 246, 0.45)",
      background: "rgba(237, 233, 254, 0.9)",
      color: "#5b21b6",
    },
  },
  "dry-run": {
    label: "演练",
    title: "当前：安全演练模式（只展示不点击；点击切换）",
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
  dockPosition,
  replyStyle = "glass",
  replySize = "normal",
  allowedApp = "",
  settingsOpen,
  lastReply,
  pendingConfirm,
  inputRef,
  onInputChange,
  onSubmitText,
  onToggleVoice,
  onCycleMode,
  onStop,
  onCycleSnap,
  onToggleSettings,
  onDismissReply,
  onClearAllowedApp,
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

  const lower = label.toLowerCase();
  const isWorking = lower.includes("work") || lower.includes("think") || lower.includes("wait");
  const isPaused = lower.includes("pause");
  const showStop = recording || liveOn || isWorking || Boolean(pendingConfirm);

  const dotClass =
    connection !== "connected"
      ? "sd-dot sd-dot-offline"
      : recording || liveOn
        ? "sd-dot sd-dot-listening"
        : isWorking
          ? "sd-dot sd-dot-working"
          : isPaused
            ? "sd-dot sd-dot-paused"
            : "sd-dot sd-dot-ready";

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    if (!inputText.trim()) return;
    onSubmitText();
  };

  return (
    <div className="sd-dock-stack">
      {/* Core Skydive Top Floating Pill */}
      <div className="sd-pill" data-tauri-drag-region>
        <button
          type="button"
          className="sd-icon-btn sd-snap-btn"
          title={SNAP_TITLES[dockPosition]}
          aria-label="切换停靠位置"
          onClick={onCycleSnap}
        >
          <span className={dotClass} />
        </button>

        <form className="sd-input-form" onSubmit={handleSubmit}>
          <input
            ref={inputRef}
            className="sd-input"
            type="text"
            value={inputText}
            onChange={(e) => onInputChange(e.target.value)}
            placeholder={
              connection === "connected"
                ? liveOn
                  ? "GPT 实时音视频看屏中…直接说话，或输入文字补充"
                  : "说话或输入指令…（Ctrl+Space 呼出 / Esc×2 急停）"
                : "输入指令或点右侧 ⚙ 连接大脑…"
            }
            aria-label="向 VoxPilot 输入指令"
          />
        </form>

        <button
          type="button"
          className="sd-key-pill"
          style={{
            flexShrink: 0,
            cursor: "pointer",
            fontSize: 11,
            padding: "3px 8px",
            ...(MODE_BADGE[mode]?.style ?? {}),
          }}
          title={MODE_BADGE[mode]?.title ?? "点击切换运行模式"}
          onClick={onCycleMode}
        >
          {MODE_BADGE[mode]?.label ?? mode}
        </button>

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
            title={`软沙箱已锁定仅操作「${allowedApp}」，点击解锁`}
            onClick={() => onClearAllowedApp?.()}
          >
            🔒 {allowedApp} ×
          </button>
        )}

        <button
          type="button"
          className={`sd-voice-btn ${recording || liveOn ? "is-listening" : ""}`}
          title={recording || liveOn ? "点击波形停止实时语音" : "点击开始 GPT 实时音视频控制（Ctrl+D 切换）"}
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
              <span>{liveOn ? "实时看屏中" : "聆听中"}</span>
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
          className={`sd-icon-btn ${settingsOpen ? "is-active" : ""}`}
          title="VoxPilot 设置"
          aria-label="VoxPilot 设置"
          aria-expanded={settingsOpen}
          onClick={onToggleSettings}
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
            涉及对外发送、付款或不可恢复操作。请确认无误后点击“确认并继续”，或直接取消。
          </p>
          <div className="sd-review-actions">
            <button
              type="button"
              className="sd-btn-ghost"
              onClick={() => onConfirmDecision(pendingConfirm.confirm_id, false)}
            >
              取消操作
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
              {confirmReady ? "确认并继续" : "请先核对…"}
            </button>
          </div>
        </div>
      )}

      {/* Fast On-Screen Text Reply Bubble */}
      {lastReply && !pendingConfirm && (
        <div
          className={`sd-reply-bubble is-style-${replyStyle} is-size-${replySize}`}
          role="status"
          aria-live="polite"
        >
          <span className="sd-reply-text">{lastReply}</span>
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
