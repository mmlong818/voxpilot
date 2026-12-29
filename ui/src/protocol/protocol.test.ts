import { describe, expect, it } from "vitest";
import { VoxPilotClient, type SocketLike } from "./client";
import {
  decodeMediaFrame,
  encodeMediaFrame,
  float32ToPcm16_24k,
  MEDIA_HEADER_BYTES,
  MEDIA_KIND_AUDIO_IN,
  MEDIA_KIND_SCREEN,
} from "./media";
import { createInitialState, sessionReducer } from "../state/sessionReducer";
import type { BrainEvent } from "./types";

class FakeSocket implements SocketLike {
  readyState = 1;
  binaryType = "arraybuffer";
  onopen: ((ev: unknown) => void) | null = null;
  onclose: ((ev: { code?: number; reason?: string }) => void) | null = null;
  onerror: ((ev: unknown) => void) | null = null;
  onmessage: ((ev: { data: unknown }) => void) | null = null;
  sent: Array<string | Uint8Array | ArrayBuffer> = [];

  send(data: string | ArrayBuffer | Uint8Array): void {
    this.sent.push(data);
  }

  close(): void {
    this.readyState = 3;
  }

  openNow(): void {
    this.onopen?.({});
  }

  emitText(payload: BrainEvent): void {
    this.onmessage?.({ data: JSON.stringify(payload) });
  }
}

describe("binary media framing (>BdI)", () => {
  it("encodes and decodes 13-byte big-endian header accurately", () => {
    const body = new Uint8Array([0xff, 0xd8, 0xff, 0xd9]);
    const packed = encodeMediaFrame(MEDIA_KIND_SCREEN, 12.5, 42, body);
    expect(packed.byteLength).toBe(MEDIA_HEADER_BYTES + 4);

    const decoded = decodeMediaFrame(packed);
    expect(decoded.kind).toBe(MEDIA_KIND_SCREEN);
    expect(decoded.ts).toBeCloseTo(12.5, 6);
    expect(decoded.seq).toBe(42);
    expect(Array.from(decoded.payload)).toEqual([0xff, 0xd8, 0xff, 0xd9]);
  });

  it("throws on truncated frames", () => {
    expect(() => decodeMediaFrame(new Uint8Array(8))).toThrow(RangeError);
  });

  it("downsamples 48kHz float32 audio to 24kHz little-endian PCM16", () => {
    const input = new Float32Array([0, 0.5, 1.0, -1.0, 2.0, -2.0]);
    const pcm = float32ToPcm16_24k(input, 48000);
    expect(pcm.byteLength).toBe(6); // 3 samples * 2 bytes
    const view = new DataView(pcm.buffer);
    expect(view.getInt16(0, true)).toBe(0);
    expect(view.getInt16(2, true)).toBe(32767);
    expect(view.getInt16(4, true)).toBe(32767);
  });
});

describe("VoxPilotClient protocol flow", () => {
  it("sends session.create, text, screen frame, audio, confirm reply, and emergency stop", () => {
    const sock = new FakeSocket();
    const events: BrainEvent[] = [];
    const client = new VoxPilotClient(
      { onEvent: (ev) => events.push(ev) },
      () => sock,
    );

    client.connect({ url: "ws://127.0.0.1:8765/v1/session", mode: "dry-run" });
    sock.openNow();

    const first = JSON.parse(sock.sent[0] as string);
    expect(first.type).toBe("session.create");
    expect(first.data.mode).toBe("dry-run");
    expect(first.data.modes).toContain("guide");

    expect(client.sendText("向下滚动")).toBe(true);
    expect(JSON.parse(sock.sent[1] as string)).toEqual({
      type: "input.text.append",
      data: { text: "向下滚动" },
    });

    const seq = client.sendScreenFrame(new Uint8Array([1, 2, 3]), 640, 360, 1);
    expect(seq).toBe(1);
    const bin = decodeMediaFrame(sock.sent[2] as Uint8Array);
    expect(bin.kind).toBe(MEDIA_KIND_SCREEN);
    expect(bin.seq).toBe(1);
    expect(JSON.parse(sock.sent[3] as string).type).toBe("media.frame.meta");

    expect(client.sendAudioChunk(new Uint8Array([0, 0, 1, 0]))).toBe(true);
    const audioBin = decodeMediaFrame(sock.sent[4] as Uint8Array);
    expect(audioBin.kind).toBe(MEDIA_KIND_AUDIO_IN);
    expect(client.endAudio()).toBe(true);

    expect(client.replyConfirm("c_1", true)).toBe(true);
    expect(JSON.parse(sock.sent[6] as string)).toEqual({
      type: "confirm.reply",
      data: { confirm_id: "c_1", approved: true },
    });

    expect(client.sendEmergencyStop("escape", ["0001"])).toBe(true);
    expect(JSON.parse(sock.sent[7] as string)).toEqual({
      type: "computer.input.nack",
      data: { scope: "escape", cmd_ids: ["0001"], released: [] },
    });

    sock.emitText({
      type: "say",
      id: "e1",
      session: "s1",
      ts: 1.0,
      data: { text: "已完成" },
    });
    expect(events).toHaveLength(1);
    expect(events[0].type).toBe("say");
  });
});

describe("sessionReducer", () => {
  it("tracks session events, commands, clocks, confirm requests, tasks, and ink shapes", () => {
    let state = createInitialState("dry-run");
    state = sessionReducer(state, {
      type: "brain_event",
      event: {
        type: "session.created",
        id: "e1",
        session: "s_1",
        ts: 0.1,
        data: { session: "s_1", brain: "freefall/0.2", provider: "fake:demo", decider: "local" },
      },
    });
    expect(state.sessionId).toBe("s_1");
    expect(state.provider).toBe("fake:demo");

    state = sessionReducer(state, {
      type: "brain_event",
      event: {
        type: "computer.commands",
        id: "e2",
        session: "s_1",
        ts: 0.2,
        data: {
          cmds: [{ cmd_id: "0001", line: "click 100 200", mode: "dry-run", target: { x: 100, y: 200 } }],
        },
      },
    });
    expect(state.lastTarget).toEqual({ x: 100, y: 200 });

    state = sessionReducer(state, {
      type: "brain_event",
      event: {
        type: "clock.report",
        id: "e3",
        session: "s_1",
        ts: 0.3,
        data: { cmd_id: "0001", inf: 12.5, disp: 2.0 },
      },
    });
    const cmdEntry = state.timeline.find((t) => t.cmdId === "0001");
    expect(cmdEntry?.clocks?.inf).toBe(12.5);

    state = sessionReducer(state, {
      type: "brain_event",
      event: {
        type: "confirm.request",
        id: "e4",
        session: "s_1",
        ts: 0.4,
        data: { confirm_id: "cf_1", summary: "press shift+delete", countdown_s: 30 },
      },
    });
    expect(state.pendingConfirm?.confirm_id).toBe("cf_1");
    state = sessionReducer(state, { type: "clear_confirm" });
    expect(state.pendingConfirm).toBeNull();

    state = sessionReducer(state, {
      type: "brain_event",
      event: {
        type: "ink.draw",
        id: "e5",
        session: "s_1",
        ts: 0.5,
        data: { shape: "circle", params: { x: 50, y: 60, w: 28, h: 28 }, color: "#4285ff", ttl_ms: 900 },
      },
    });
    expect(state.inkShapes).toHaveLength(1);
    const exp = state.inkShapes[0]._expiresAt ?? 0;
    expect(exp).toBeGreaterThan(0);
    // Pruning before expiry keeps the circle; pruning after expiry removes it.
    state = sessionReducer(state, { type: "prune_expired_ink", now: exp - 10 });
    expect(state.inkShapes).toHaveLength(1);
    state = sessionReducer(state, { type: "prune_expired_ink", now: exp + 10 });
    expect(state.inkShapes).toHaveLength(0);

    // Transient blue circles also clear immediately when session returns to Listening.
    state = sessionReducer(state, {
      type: "brain_event",
      event: {
        type: "ink.draw",
        id: "e5b",
        session: "s_1",
        ts: 0.55,
        data: { shape: "circle", params: { x: 100, y: 120, w: 28, h: 28 }, color: "#4285ff", ttl_ms: 900 },
      },
    });
    expect(state.inkShapes).toHaveLength(1);
    state = sessionReducer(state, {
      type: "brain_event",
      event: {
        type: "computer.label.updated",
        id: "e5c",
        session: "s_1",
        ts: 0.58,
        data: { label: "Listening" },
      },
    });
    expect(state.inkShapes).toHaveLength(0);

    state = sessionReducer(state, {
      type: "brain_event",
      event: {
        type: "ink.draw",
        id: "e6",
        session: "s_1",
        ts: 0.6,
        data: { shape: "clear", params: {} },
      },
    });
    expect(state.inkShapes).toHaveLength(0);
  });
});

describe("remote pairing & subprotocol auth helpers", () => {
  it("parses and formats pairing URLs with token in fragment and flags cleartext remote ws", async () => {
    const { buildPairingUrl, isInsecureRemoteWs, parsePairingFromLocation } = await import("../bridge/pairing");
    const { buildAuthProtocols } = await import("./client");

    const url = buildPairingUrl("https://app.example.com/", "wss://pc.example.com/v1/session", "tok-123");
    expect(url).toBe("https://app.example.com/?brain=wss%3A%2F%2Fpc.example.com%2Fv1%2Fsession#token=tok-123");

    const parsed = parsePairingFromLocation(
      "?brain=wss%3A%2F%2Fpc.example.com%2Fv1%2Fsession",
      "#token=tok-123",
    );
    expect(parsed).toEqual({
      brainUrl: "wss://pc.example.com/v1/session",
      token: "tok-123",
    });

    expect(isInsecureRemoteWs("ws://127.0.0.1:8765/v1/session")).toBe(false);
    expect(isInsecureRemoteWs("wss://pc.example.com/v1/session")).toBe(false);
    expect(isInsecureRemoteWs("ws://192.168.1.20:8765/v1/session")).toBe(true);

    expect(buildAuthProtocols("")).toBeUndefined();
    expect(buildAuthProtocols("tok-123")).toEqual(["voxpilot.v1", "voxpilot-auth.tok-123"]);
  });

  it("normalizes reply bubble opacity to 30%–100% in 10% increments", async () => {
    const { normalizeReplyOpacity, REPLY_OPACITY_STEPS, DEFAULT_SKYDIVE_PREFS } = await import("../bridge/platform");
    expect(REPLY_OPACITY_STEPS).toEqual([30, 40, 50, 60, 70, 80, 90, 100]);
    expect(DEFAULT_SKYDIVE_PREFS.replyOpacity).toBe(80);
    expect(normalizeReplyOpacity(30)).toBe(30);
    expect(normalizeReplyOpacity(100)).toBe(100);
    expect(normalizeReplyOpacity(10)).toBe(30);
    expect(normalizeReplyOpacity(140)).toBe(100);
    expect(normalizeReplyOpacity(64)).toBe(60);
    expect(normalizeReplyOpacity(66)).toBe(70);
    expect(normalizeReplyOpacity("invalid", 80)).toBe(80);
  });
});
