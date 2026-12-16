import React, { useState } from "react";
import {
  SUPPORTED_VENDORS,
  type BrainProcessStatus,
  type RuntimeInfo,
  type SavedKeyStatus,
} from "../bridge/platform";
import type { ConnectionStatus } from "../protocol/client";

const CALC_PRESETS = ["123 × 456", "88 + 99", "2026 ÷ 2"] as const;

interface SkydiveOnboardingProps {
  connection: ConnectionStatus;
  label: string;
  lastReply: string | null;
  runtime: RuntimeInfo;
  brainProcess: BrainProcessStatus | null;
  savedKeys: SavedKeyStatus[];
  onStartLocalBrain: (provider?: string) => Promise<void>;
  onSaveKey: (vendor: string, secret: string) => Promise<void>;
  onTryCommand: (text: string) => Promise<void>;
  onStop: () => void;
  onComplete: () => void;
}

export const SkydiveOnboarding: React.FC<SkydiveOnboardingProps> = ({
  connection,
  label,
  lastReply,
  runtime,
  brainProcess,
  savedKeys,
  onStartLocalBrain,
  onSaveKey,
  onTryCommand,
  onStop,
  onComplete,
}) => {
  const [step, setStep] = useState<1 | 2 | 3>(1);
  const [micStatus, setMicStatus] = useState<"idle" | "ok" | "denied">("idle");
  const [vendor, setVendor] = useState<string>("openai");
  const [secret, setSecret] = useState<string>("");
  const [keyMsg, setKeyMsg] = useState<string>("");
  const [savingKey, setSavingKey] = useState(false);
  const [startingBrain, setStartingBrain] = useState(false);
  const [calcExpr, setCalcExpr] = useState<string>(CALC_PRESETS[0]);
  const [triedCalc, setTriedCalc] = useState(false);

  const hasSavedKey = savedKeys.some((k) => k.saved);
  const isBusy = label === "Thinking" || label === "Working";

  const handleTestMic = async () => {
    if (!navigator.mediaDevices?.getUserMedia) {
      setMicStatus("denied");
      return;
    }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      for (const track of stream.getTracks()) track.stop();
      setMicStatus("ok");
    } catch {
      setMicStatus("denied");
    }
  };

  const handleSaveAndContinue = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!secret.trim()) {
      setStep(3);
      return;
    }
    setSavingKey(true);
    setKeyMsg("");
    try {
      await onSaveKey(vendor, secret.trim());
      setSecret("");
      setKeyMsg("已加密写入 Windows 凭据管理器（界面不保留明文）");
      if (runtime.supportsNativeBrain && !brainProcess?.running) {
        await onStartLocalBrain();
      }
      setStep(3);
    } catch (err) {
      setKeyMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setSavingKey(false);
    }
  };

  const handleSkipKeyDemo = async () => {
    if (runtime.supportsNativeBrain && !brainProcess?.running) {
      setStartingBrain(true);
      try {
        await onStartLocalBrain("fake:demo");
      } catch {
        // User can still proceed even if local Python is not installed yet.
      } finally {
        setStartingBrain(false);
      }
    }
    setStep(3);
  };

  return (
    <section className="sd-onboard-card" aria-label="VoxPilot 首次使用引导">
      {/* Header & 3-step indicator */}
      <div className="sd-onboard-head">
        <div className="sd-onboard-brand">
          <span className="sd-onboard-logo">VP</span>
          <div>
            <h1 className="sd-onboard-title">欢迎使用 VoxPilot</h1>
            <p className="sd-onboard-sub">3 步完成准备，说话或打字即可让 AI 帮你操作电脑</p>
          </div>
        </div>
        <button type="button" className="sd-text-btn" onClick={onComplete}>
          先跳过
        </button>
      </div>

      <div className="sd-step-pills" role="tablist" aria-label="引导步骤">
        {[
          { id: 1 as const, label: "1. 权限与安全" },
          { id: 2 as const, label: "2. 模型与密钥" },
          { id: 3 as const, label: "3. 计算器实战" },
        ].map((item) => (
          <button
            key={item.id}
            type="button"
            role="tab"
            aria-selected={step === item.id}
            className={`sd-step-pill ${step === item.id ? "is-active" : step > item.id ? "is-done" : ""}`}
            onClick={() => setStep(item.id)}
          >
            {step > item.id ? `✓ ${item.label}` : item.label}
          </button>
        ))}
      </div>

      {/* Step 1: Permissions & Safety guarantees */}
      {step === 1 && (
        <div className="sd-onboard-body">
          <div className="sd-onboard-list">
            <div className="sd-onboard-item">
              <strong>屏幕感知，绝不留存录像</strong>
              <span>仅在你主动发起指令时读取当前画面，不会保存视频或音频。</span>
            </div>
            <div className="sd-onboard-item">
              <strong>高危操作先暂停，你随时可接管</strong>
              <span>发邮件、付款、永久删除前都会先暂停等你点确认；你一动鼠标它立刻让路。</span>
            </div>
            <div className="sd-onboard-item">
              <div className="sd-row">
                <div className="sd-row-label">
                  <strong>麦克风语音（可选）</strong>
                  <span>
                    {micStatus === "ok"
                      ? "麦克风已就绪，可以直接说话指挥"
                      : micStatus === "denied"
                        ? "未开启麦克风权限，你依然可以全程打字使用"
                        : "授权后可按住说话，不授权也能直接打字"}
                  </span>
                </div>
                <button type="button" className="sd-btn-ghost" onClick={() => void handleTestMic()}>
                  {micStatus === "ok" ? "✓ 已就绪" : "检测麦克风"}
                </button>
              </div>
            </div>
          </div>

          <div className="sd-onboard-footer">
            <span className="sd-muted">任何时候连按两次 Esc 都会立刻停止</span>
            <button type="button" className="sd-btn-primary" onClick={() => setStep(2)}>
              我知道了，下一步
            </button>
          </div>
        </div>
      )}

      {/* Step 2: Model & API Key (or zero-key Demo mode) */}
      {step === 2 && (
        <form className="sd-onboard-body" onSubmit={handleSaveAndContinue}>
          <div className="sd-row-col">
            <div className="sd-row-head">
              <strong>选择你的 AI 模型服务商</strong>
              <span className={hasSavedKey ? "sd-ok" : "sd-muted"}>
                {hasSavedKey ? "检测到已保存密钥" : "支持任意主流模型"}
              </span>
            </div>
            <div className="sd-inline-group">
              <select
                className="sd-select"
                value={vendor}
                onChange={(e) => setVendor(e.target.value)}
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
                value={secret}
                onChange={(e) => setSecret(e.target.value)}
                placeholder={
                  runtime.supportsCredentialVault
                    ? "粘贴 API Key（安全存入 Windows 凭据库）"
                    : "当前为网页模式，可直接点下方先体验"
                }
                disabled={!runtime.supportsCredentialVault}
              />
            </div>
            {keyMsg && <div className="sd-hint">{keyMsg}</div>}
          </div>

          <div className="sd-onboard-demo-box">
            <div className="sd-row-label">
              <strong>暂时没有 API Key？</strong>
              <span>没关系，可以先用内置「安全演练模式」体验完整流程，稍后在设置里随时补填。</span>
            </div>
            <button
              type="button"
              className="sd-btn-ghost"
              disabled={startingBrain}
              onClick={() => void handleSkipKeyDemo()}
            >
              {startingBrain ? "正在启动演练大脑…" : "先免密钥体验 →"}
            </button>
          </div>

          <div className="sd-onboard-footer">
            <button type="button" className="sd-btn-ghost" onClick={() => setStep(1)}>
              上一步
            </button>
            <button type="submit" className="sd-btn-primary" disabled={savingKey}>
              {savingKey ? "正在安全保存…" : secret.trim() ? "保存密钥并继续" : "下一步"}
            </button>
          </div>
        </form>
      )}

      {/* Step 3: Live Calculator test (end-to-end verification) + 2 shortcuts */}
      {step === 3 && (
        <div className="sd-onboard-body">
          <div className="sd-row-col">
            <div className="sd-row-head">
              <strong>用「计算器」实战验证 AI 看屏与操作</strong>
              <span className={connection === "connected" ? "sd-ok" : "sd-muted"}>
                {connection === "connected" ? "内置大脑已连接" : "正在连接内置大脑…"}
              </span>
            </div>

            <div className="sd-calc-box">
              <div className="sd-calc-presets" role="group" aria-label="示例算式">
                {CALC_PRESETS.map((preset) => (
                  <button
                    key={preset}
                    type="button"
                    className={`sd-chip ${calcExpr === preset ? "is-active" : ""}`}
                    onClick={() => setCalcExpr(preset)}
                  >
                    {preset}
                  </button>
                ))}
              </div>
              <div className="sd-inline-group">
                <input
                  className="sd-field"
                  type="text"
                  value={calcExpr}
                  onChange={(e) => setCalcExpr(e.target.value)}
                  placeholder="输入算式，例如 123 × 456"
                  aria-label="测试算式"
                  disabled={!hasSavedKey}
                />
                {isBusy ? (
                  <button type="button" className="sd-btn-danger" onClick={onStop}>
                    立即停止
                  </button>
                ) : (
                  <button
                    type="button"
                    className="sd-btn-primary"
                    disabled={connection !== "connected"}
                    onClick={() => {
                      setTriedCalc(true);
                      if (hasSavedKey) {
                        const expr = calcExpr.trim() || CALC_PRESETS[0];
                        void onTryCommand(`打开计算器，帮我计算 ${expr} 等于多少`);
                      } else {
                        void onTryCommand("打开计算器");
                      }
                    }}
                  >
                    {hasSavedKey
                      ? triedCalc
                        ? "再算一次"
                        : "打开计算器并计算"
                      : "打开计算器"}
                  </button>
                )}
              </div>
              <span className="sd-calc-hint">
                {hasSavedKey
                  ? "点击后会自动打开 Windows 计算器，并由 AI 看屏按键算出结果（完整验证密钥、看屏与键鼠控制）。"
                  : "当前未配置 API Key，点击将仅打开计算器验证系统控制；返回第 2 步填入 Key 后可体验 AI 自动按键算题。"}
              </span>
            </div>

            {(triedCalc || isBusy || lastReply) && (
              <div className={`sd-calc-status ${isBusy ? "is-busy" : lastReply ? "is-done" : ""}`}>
                {isBusy
                  ? "● AI 正在看屏并操作计算器，请稍候…（随时可按两次 Esc 急停）"
                  : lastReply
                    ? `✓ AI 回复：${lastReply}`
                    : "已发送测试指令，正在等待响应…"}
              </div>
            )}
          </div>

          <div className="sd-shortcut-strip">
            <div className="sd-shortcut-item">
              <kbd className="sd-kbd">Ctrl + Space</kbd>
              <span>随时呼出 / 隐藏顶部浮条</span>
            </div>
            <div className="sd-shortcut-item">
              <kbd className="sd-kbd">Esc × 2</kbd>
              <span>1 秒内双击立即急停</span>
            </div>
          </div>

          <div className="sd-onboard-footer">
            <button type="button" className="sd-btn-ghost" onClick={() => setStep(2)}>
              上一步
            </button>
            <button type="button" className="sd-btn-primary" onClick={onComplete}>
              完成引导，开始使用 VoxPilot
            </button>
          </div>
        </div>
      )}
    </section>
  );
};
