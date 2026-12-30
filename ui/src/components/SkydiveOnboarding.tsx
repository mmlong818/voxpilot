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
      setKeyMsg("已加密存入 Windows 凭据管理器（界面不保留明文）");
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

  return (
    <section className="sd-onboard-card" aria-label="VoxPilot 首次使用引导">
      {/* Header & 3-step indicator */}
      <div className="sd-onboard-head">
        <div className="sd-onboard-brand">
          <span className="sd-onboard-logo">VP</span>
          <div>
            <h1 className="sd-onboard-title">欢迎使用 VoxPilot</h1>
            <p className="sd-onboard-sub">3 步快速就绪：屏幕上方仅留一个麦克风小钮，点一下开口就能控电脑</p>
          </div>
        </div>
        <button type="button" className="sd-text-btn" onClick={onComplete}>
          先跳过
        </button>
      </div>

      <div className="sd-step-pills" role="tablist" aria-label="引导步骤">
        {[
          { id: 1 as const, label: "1. 极简用法与麦克风" },
          { id: 2 as const, label: "2. 填入模型密钥" },
          { id: 3 as const, label: "3. 计算器实战验证" },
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

      {/* Step 1: Minimal interaction model + essential microphone check */}
      {step === 1 && (
        <div className="sd-onboard-body">
          <div className="sd-onboard-list">
            <div className="sd-onboard-item">
              <strong>🎙️ 顶部只留一个麦克风小钮</strong>
              <span>点一下即可开始说话（或按 Ctrl+D），识别到的语音和 AI 回复会显示在下方的半透明文字框里。</span>
            </div>
            <div className="sd-onboard-item">
              <strong>🖱️ 右键右下角托盘图标打开设置</strong>
              <span>顶部不再堆放多余按钮；想调文字框透明度（30%～100%）、切「代操作 / 后台」或升级版本，右键任务栏右下角 VoxPilot 图标（或顶部麦克风）即可。</span>
            </div>
            <div className="sd-onboard-item">
              <strong>🛡️ 高危先问你，随时可急停</strong>
              <span>发消息、付款、删文件前都会红框暂停等你按 Tab 确认；连按两次 Esc 或你一动鼠标，AI 会立刻停手让路。</span>
            </div>
            <div className="sd-onboard-item">
              <div className="sd-row">
                <div className="sd-row-label">
                  <strong>检测麦克风权限（推荐先测一下）</strong>
                  <span>
                    {micStatus === "ok"
                      ? "麦克风已就绪，完成后点顶部小钮就能直接说话"
                      : micStatus === "denied"
                        ? "未获取到麦克风权限，请在 Windows 设置 → 隐私与安全性 → 麦克风 中开启"
                        : "授权麦克风后，即可一键语音控制电脑"}
                  </span>
                </div>
                <button type="button" className="sd-btn-ghost" onClick={() => void handleTestMic()}>
                  {micStatus === "ok" ? "✓ 已就绪" : "检测麦克风"}
                </button>
              </div>
            </div>
          </div>

          <div className="sd-onboard-footer">
            <span className="sd-muted">任何时候连按两次 Esc 都会立刻急停</span>
            <button type="button" className="sd-btn-primary" onClick={() => setStep(2)}>
              下一步：填入密钥
            </button>
          </div>
        </div>
      )}

      {/* Step 2: Model & API Key */}
      {step === 2 && (
        <form className="sd-onboard-body" onSubmit={handleSaveAndContinue}>
          <div className="sd-row-col">
            <div className="sd-row-head">
              <strong>填入模型 API Key（推荐 OpenAI 官方密钥）</strong>
              <span className={hasSavedKey ? "sd-ok" : "sd-muted"}>
                {hasSavedKey ? "✓ 已检测到本地保存的密钥" : "加密存于本机凭据库"}
              </span>
            </div>
            <div className="sd-chip-row" role="radiogroup" aria-label="模型服务商">
              {SUPPORTED_VENDORS.map((v) => (
                <button
                  key={v.vendor}
                  type="button"
                  role="radio"
                  aria-checked={vendor === v.vendor}
                  className={`sd-chip ${vendor === v.vendor ? "is-active" : ""}`}
                  onClick={() => setVendor(v.vendor)}
                >
                  {v.label}
                </button>
              ))}
            </div>
            <div className="sd-inline-group">
              <input
                className="sd-field"
                type="password"
                value={secret}
                onChange={(e) => setSecret(e.target.value)}
                placeholder={
                  runtime.supportsCredentialVault
                    ? hasSavedKey
                      ? "已保存密钥（如需更换可直接粘贴覆盖）"
                      : "粘贴官方 API Key（例如 sk-...）"
                    : "当前为网页模式，可直接点下方继续"
                }
                disabled={!runtime.supportsCredentialVault}
              />
            </div>
            <div className="sd-hint">
              默认启用 <strong>GPT-6.1 Terra</strong> 看屏控制与 <strong>WebRTC 实时语音</strong>（网络受限时自动回退 WebSocket）；你的密钥仅存于本机 Windows 凭据管理器，绝不上传第三方。
            </div>
            {keyMsg && <div className="sd-hint">{keyMsg}</div>}
          </div>

          <div className="sd-onboard-footer">
            <button type="button" className="sd-btn-ghost" onClick={() => setStep(1)}>
              上一步
            </button>
            <div className="sd-inline-group">
              {!hasSavedKey && !secret.trim() && (
                <button type="button" className="sd-text-btn" onClick={() => setStep(3)}>
                  稍后再填
                </button>
              )}
              <button type="submit" className="sd-btn-primary" disabled={savingKey}>
                {savingKey ? "正在安全保存…" : secret.trim() ? "保存密钥并下一步" : "下一步：实战验证"}
              </button>
            </div>
          </div>
        </form>
      )}

      {/* Step 3: Live Calculator end-to-end verification */}
      {step === 3 && (
        <div className="sd-onboard-body">
          <div className="sd-row-col">
            <div className="sd-row-head">
              <strong>用「计算器」一键验证看屏与键鼠控制</strong>
              <span className={connection === "connected" ? "sd-ok" : "sd-muted"}>
                {connection === "connected" ? "内置大脑已就绪" : "正在连接内置大脑…"}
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
                  ? "点击后会自动打开 Windows 计算器，并由 AI 看屏按键算出结果；验证通过即说明密钥、看屏与键鼠控制全部正常。"
                  : "当前尚未配置 API Key，点击将先验证本机秒开计算器；返回第 2 步填入 OpenAI 密钥后即可体验完整语音与看屏操作。"}
              </span>
            </div>

            {(triedCalc || isBusy || lastReply) && (
              <div className={`sd-calc-status ${isBusy ? "is-busy" : lastReply ? "is-done" : ""}`}>
                {isBusy
                  ? "● AI 正在看屏并操作计算器，请稍候…（随时连按两次 Esc 急停）"
                  : lastReply
                    ? `✓ AI 回复：${lastReply}`
                    : "已发送测试指令，正在等待响应…"}
              </div>
            )}
          </div>

          <div className="sd-shortcut-strip">
            <div className="sd-shortcut-item">
              <kbd className="sd-kbd">点顶部麦克风 / Ctrl+D</kbd>
              <span>开始或停止语音指挥</span>
            </div>
            <div className="sd-shortcut-item">
              <kbd className="sd-kbd">右键托盘图标</kbd>
              <span>打开设置、调透明度或退出</span>
            </div>
            <div className="sd-shortcut-item">
              <kbd className="sd-kbd">Esc × 2</kbd>
              <span>双击立即急停</span>
            </div>
          </div>

          <div className="sd-onboard-footer">
            <button type="button" className="sd-btn-ghost" onClick={() => setStep(2)}>
              上一步
            </button>
            <button type="button" className="sd-btn-primary" onClick={onComplete}>
              完成引导，收起为顶部麦克风
            </button>
          </div>
        </div>
      )}
    </section>
  );
};
