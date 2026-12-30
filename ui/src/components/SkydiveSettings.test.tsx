import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import {
  DEFAULT_SKYDIVE_PREFS,
  loadStoredPrefs,
  saveStoredPrefs,
  type RuntimeInfo,
} from "../bridge/platform";
import type { MemorySnapshot, SessionPreferences } from "../protocol/types";
import { SkydiveSettings, type SettingsSection } from "./SkydiveSettings";

const BASE_PREFS: SessionPreferences = {
  mode: "drive",
  confirmations: true,
  model_speed: "default",
  mouse_speed: "balanced",
  keep_focus: "automatic",
  custom_instructions: "",
  allowed_app: "",
  privacy_mask_passwords: true,
  privacy_masked_apps: "",
  live_engine: "auto",
  live_transport: "auto",
  smart_vad: true,
  save_recordings: true,
  target_display: 0,
};

const BASE_RUNTIME: RuntimeInfo = {
  platform: "desktop-tauri",
  os: "windows",
  appVersion: "0.3.37",
  supportsNativeBrain: true,
  supportsNativeAgent: true,
  supportsCredentialVault: true,
  supportsCompactWindow: true,
  supportsOverlayWindow: true,
  isElevated: false,
};

const SAMPLE_MEMORY: MemorySnapshot = {
  apps_count: 58,
  folders_count: 12,
  drives: ["C:\\", "D:\\"],
  bookmarks_count: 14,
  display_count: 2,
  displays: [
    {
      display_id: 1,
      is_main: true,
      width_px: 2560,
      height_px: 1440,
      x: 0,
      y: 0,
      dpi_scale: 1.25,
      aspect_label: "16:9",
      capture_w: 1440,
      capture_h: 810,
      is_4k: false,
    },
    {
      display_id: 2,
      is_main: false,
      width_px: 3840,
      height_px: 2160,
      x: 2560,
      y: 0,
      dpi_scale: 1.5,
      aspect_label: "16:9",
      capture_w: 1440,
      capture_h: 810,
      is_4k: true,
    },
  ],
  recent_added_apps: ["网易云音乐"],
  recent_removed_apps: [],
  display_changes: ["新增副屏 #2 (3840x2160)"],
  auto_refresh_hours: 3.5,
  frequent_apps: [{ name: "计算器", kind: "app", use_count: 9, aliases: ["算账"] }],
  frequent_sites: [],
  learned_apps: [],
};

function renderTab(activeSection: SettingsSection, saved = false): string {
  const noop = vi.fn();
  const asyncNoop = vi.fn(async () => {});
  return renderToStaticMarkup(
    <SkydiveSettings
      activeSection={activeSection}
      onSectionChange={noop}
      connection="connected"
      connectionDetail=""
      brainUrl="ws://127.0.0.1:8765/v1/session"
      remoteToken=""
      preferences={BASE_PREFS}
      dockPosition="center"
      replyStyle="glass"
      replySize="normal"
      replyOpacity={80}
      captureShield={true}
      theme="light"
      runtime={BASE_RUNTIME}
      brainProcess={{
        running: true,
        port: 8765,
        url: "ws://127.0.0.1:8765/v1/session",
        provider: "openai:gpt-6.1-terra",
        pid: 1234,
        lastError: null,
      }}
      nativeAgent={null}
      savedKeys={[{ vendor: "openai", envVar: "OPENAI_API_KEY", saved }]}
      appNotes={[]}
      updateTokenSaved={false}
      updateInfo={null}
      checkingUpdate={false}
      installingUpdate={false}
      updateProgress={null}
      updateError={null}
      timeline={[
        { id: "1", kind: "user", title: "打开计算器", ts: 1700000000 },
        { id: "2", kind: "say", title: "已打开计算器", ts: 1700000002 },
      ]}
      tasks={[]}
      routines={[]}
      schedules={[]}
      canSaveLastRoutine={false}
      lastRoutineTitle=""
      memorySnapshot={SAMPLE_MEMORY}
      workspaceSnapshot={null}
      demoRecording={false}
      onClose={noop}
      onUpdatePreferences={noop}
      onDockPositionChange={noop}
      onReplyStyleChange={noop}
      onReplySizeChange={noop}
      onReplyOpacityChange={noop}
      onCaptureShieldChange={noop}
      onLaunchCleanBrowser={asyncNoop}
      onResetCleanBrowser={asyncNoop}
      onSaveLastRoutine={noop}
      onDeleteRoutine={noop}
      onSaveSchedule={noop}
      onToggleSchedule={noop}
      onDeleteSchedule={noop}
      onRunScheduleNow={noop}
      onRefreshMemory={noop}
      onForgetMemory={noop}
      onRefreshWorkspace={noop}
      onWriteWorkspaceFile={noop}
      onDeleteWorkspaceFile={noop}
      onDeleteRecording={noop}
      onOpenLocalPath={asyncNoop}
      onRelaunchAdmin={asyncNoop}
      onStartDemo={noop}
      onStopDemo={noop}
      onClearTimeline={noop}
      onResetMemory={noop}
      onToggleTheme={noop}
      onBrainUrlChange={noop}
      onRemoteTokenChange={noop}
      onConnectToggle={noop}
      onSendInstant={noop}
      onStartLocalBrain={asyncNoop}
      onStopLocalBrain={asyncNoop}
      onStartNativeAgent={asyncNoop}
      onStopNativeAgent={asyncNoop}
      onSaveKey={asyncNoop}
      onDeleteKey={asyncNoop}
      onAddAppNote={asyncNoop}
      onRemoveAppNote={asyncNoop}
      onOpenReleases={asyncNoop}
      onOpenTokenPage={asyncNoop}
      onCheckUpdate={asyncNoop}
      onInstallUpdate={asyncNoop}
      onSaveUpdateToken={asyncNoop}
      onDeleteUpdateToken={asyncNoop}
      onTaskAction={noop}
      onReopenOnboarding={noop}
    />,
  );
}

describe("SkydiveSettings streamlined layout", () => {
  it("renders zero <select> dropdowns across all 3 tabs", () => {
    for (const tab of ["general", "model", "advanced"] as const) {
      const html = renderTab(tab);
      expect(html).not.toContain("<select");
    }
  });

  it("shows prominent machine assets, A/B mode cards, enforced safety shield, and collapsed optional drawers on general tab", () => {
    const html = renderTab("general", false);
    expect(html).toContain("常用设置");
    expect(html).toContain("模型与更新");
    expect(html).toContain("高级与支持");
    // Mandatory missing-key prompt
    expect(html).toContain("必选");
    // Local machine assets & recent changes prominently visible
    expect(html).toContain("本机资产与近期变化");
    expect(html).toContain("网易云音乐");
    expect(html).toContain("3840×2160");
    // Visible A/B mode cards
    expect(html).toContain("代操作");
    expect(html).toContain("后台模式");
    // Mandatory non-disableable safety shield (no off toggle for confirmations/passwords)
    expect(html).toContain("安全与隐私护盾");
    expect(html).toContain("强制开启 · 不可关闭");
    expect(html).not.toContain('role="switch"');
    // Optional panels start collapsed (content hidden until expanded)
    expect(html).toContain("操作习惯与速度");
    expect(html).toContain("快捷剧本与定时任务");
    expect(html).toContain("本地习惯与软件经验记忆");
    expect(html).not.toContain("长期偏好指令");
    expect(html).not.toContain("定时触发任务");
    expect(html).not.toContain("清空全部");
  });

  it("shows mandatory API key badge, visible vendor & model choices, and collapsed voice drawer on model tab", () => {
    const html = renderTab("model", false);
    expect(html).toContain("API 密钥");
    expect(html).toContain("必选");
    expect(html).toContain("OpenAI（推荐）");
    expect(html).toContain("GPT-6.1 Terra");
    expect(html).toContain("GPT-6 Luna");
    expect(html).toContain("语音引擎与传输微调");
    expect(html).not.toContain("实时音视频通道");
  });

  it("shows compact quick reference, 2-button diagnostics log card, and collapsed advanced drawers on advanced tab", () => {
    const html = renderTab("advanced", true);
    expect(html).toContain("极简速查");
    expect(html).toContain("运行诊断记录");
    expect(html).toContain("导出诊断日志");
    expect(html).toContain("清除记录");
    // Advanced tools collapsed by default
    expect(html).toContain("单软件锁笼、干净浏览器与提权");
    expect(html).toContain("任务过程录像与加密草稿本");
    expect(html).toContain("开发者与远程连接");
    expect(html).not.toContain("AI 干净浏览器分身");
    expect(html).not.toContain("自动保存任务过程录像");
    expect(html).not.toContain("复制配对链接");
  });

  it("locks privacyMaskPasswords=true in loadStoredPrefs even if legacy storage saved false", () => {
    const store = new Map<string, string>();
    const fakeLocalStorage = {
      getItem: (k: string) => store.get(k) ?? null,
      setItem: (k: string, v: string) => {
        store.set(k, v);
      },
      removeItem: (k: string) => {
        store.delete(k);
      },
    };
    const orig = (globalThis as Record<string, unknown>).window;
    (globalThis as Record<string, unknown>).window = { localStorage: fakeLocalStorage };
    try {
      saveStoredPrefs({
        ...DEFAULT_SKYDIVE_PREFS,
        privacyMaskPasswords: false,
        replyOpacity: 60,
      });
      const prefs = loadStoredPrefs();
      expect(prefs.privacyMaskPasswords).toBe(true);
      expect(prefs.replyOpacity).toBe(60);
    } finally {
      (globalThis as Record<string, unknown>).window = orig;
    }
  });
});
