import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import { createInitialState, sessionReducer } from "../state/sessionReducer";
import { SkydiveDock } from "./SkydiveDock";

describe("SkydiveDock sculpted mic orb and always-clickable guarantees", () => {
  const baseProps = {
    connection: "connected" as const,
    label: "Idle",
    mode: "drive" as const,
    recording: false,
    liveOn: false,
    lastReply: null,
    pendingConfirm: null,
    isDesktopTransparent: true,
    passThrough: false,
    onToggleVoice: vi.fn(),
    onCycleMode: vi.fn(),
    onStop: vi.fn(),
    onToggleSettings: vi.fn(),
    onDismissReply: vi.fn(),
    onConfirmDecision: vi.fn(),
  };

  it("renders sculpted two-tone microphone SVG with ready status indicator and keeps capsule interactive", () => {
    const html = renderToStaticMarkup(<SkydiveDock {...baseProps} />);
    expect(html).toContain('data-vox-interactive="true"');
    expect(html).toContain("voxMicCapsule");
    expect(html).toContain("sd-mic-status-dot is-ready");
  });

  it("keeps microphone capsule and stop button interactive while working or listening", () => {
    const workingHtml = renderToStaticMarkup(
      <SkydiveDock {...baseProps} label="Working" liveOn={false} />,
    );
    expect(workingHtml).toContain('data-vox-interactive="true"');
    expect(workingHtml).toContain("sd-mic-orb  is-working");
    expect(workingHtml).toContain("执行中");
    expect(workingHtml).toContain("停止");

    const liveHtml = renderToStaticMarkup(
      <SkydiveDock {...baseProps} label="Listening" liveOn={true} lastReply="已点击下载" />,
    );
    expect(liveHtml).toContain("sd-mic-orb is-listening");
    expect(liveHtml).toContain("实时看屏");
    // Translucent reply bubble stays click-through on desktop
    expect(liveHtml).toContain("sd-reply-bubble");
    expect(liveHtml).toContain("is-click-through");
  });

  it("clears taskProgress automatically when computer.label.updated returns to Idle or Listening", () => {
    let state = createInitialState("drive");
    state = sessionReducer(state, {
      type: "brain_event",
      event: {
        id: "ev1",
        ts: 1,
        session: "s1",
        type: "task.progress",
        data: { step: 2, max_steps: 6, summary: "执行中", status: "running" },
      },
    });
    expect(state.taskProgress).not.toBeNull();

    state = sessionReducer(state, {
      type: "brain_event",
      event: {
        id: "ev2",
        ts: 2,
        session: "s1",
        type: "computer.label.updated",
        data: { label: "Listening" },
      },
    });
    expect(state.taskProgress).toBeNull();
  });
});
