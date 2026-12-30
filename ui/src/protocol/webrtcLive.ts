/**
 * Direct WebRTC Live Audio + optional Video client for OpenAI Realtime / GPT-Live.
 *
 * Keeps the user's OpenAI API key strictly inside the local Python Brain:
 * 1. Browser / Tauri WebView2 creates an RTCPeerConnection (Opus mic + optional screen video track + `oai-events` DataChannel).
 * 2. Sends the SDP offer to local Python Brain via `live.webrtc.offer`.
 * 3. Brain negotiates directly with OpenAI `/v1/realtime/calls` and returns `live.webrtc.answer`.
 * 4. Function calls from OpenAI over `oai-events` are bridged to local Brain via `live.tool.call`
 *    and results are sent back over `oai-events` via `conversation.item.create` + `response.create`.
 */

export interface WebRTCLiveCallbacks {
  sendOffer: (sdp: string, provider?: string, hasVideo?: boolean) => Promise<{
    sdp: string;
    model: string;
    fallbackReason?: string;
  }>;
  onToolCall: (callId: string, name: string, args: Record<string, unknown>) => Promise<Record<string, unknown>>;
  onTranscript?: (role: "user" | "agent", text: string, final: boolean) => void;
  onConnected?: (model: string, hasVideo: boolean, fallbackReason?: string) => void;
  onDisconnected?: (reason?: string) => void;
}

export class WebRTCLiveClient {
  private pc: RTCPeerConnection | null = null;
  private dc: RTCDataChannel | null = null;
  private audioEl: HTMLAudioElement | null = null;
  private videoStream: MediaStream | null = null;
  private closed = false;
  private connectedModel = "";
  private responseActive = false;
  private pendingResponseCreate = false;

  constructor(private readonly cb: WebRTCLiveCallbacks) {}

  get active(): boolean {
    return !this.closed && this.pc !== null && this.pc.connectionState !== "closed";
  }

  get model(): string {
    return this.connectedModel;
  }

  async start(opts: {
    micStream: MediaStream;
    videoStream?: MediaStream | null;
    provider?: string;
  }): Promise<void> {
    if (typeof RTCPeerConnection === "undefined") {
      throw new Error("RTCPeerConnection unavailable in this runtime");
    }
    this.closed = false;
    this.videoStream = opts.videoStream ?? null;

    const pc = new RTCPeerConnection();
    this.pc = pc;

    // Attach microphone audio track(s)
    for (const track of opts.micStream.getAudioTracks()) {
      pc.addTrack(track, opts.micStream);
    }

    // Attach optional screen/camera video track (for GPT-Live-1.2 native live video)
    let hasVideo = false;
    if (opts.videoStream) {
      const vTrack = opts.videoStream.getVideoTracks()[0];
      if (vTrack) {
        pc.addTrack(vTrack, opts.videoStream);
        hasVideo = true;
      }
    }

    // Play remote synthesized assistant voice directly through WebView audio pipeline
    pc.ontrack = (ev) => {
      if (typeof document === "undefined") return;
      if (!this.audioEl) {
        const el = document.createElement("audio");
        el.autoplay = true;
        this.audioEl = el;
      }
      if (ev.streams[0]) {
        this.audioEl.srcObject = ev.streams[0];
        void this.audioEl.play().catch(() => {});
      }
    };

    pc.onconnectionstatechange = () => {
      if (this.closed) return;
      const st = pc.connectionState;
      if (st === "failed" || st === "disconnected" || st === "closed") {
        this.stop();
        this.cb.onDisconnected?.(`WebRTC ${st}`);
      }
    };

    const dc = pc.createDataChannel("oai-events");
    this.dc = dc;
    dc.onmessage = (ev) => {
      void this.handleDataMessage(String(ev.data || ""));
    };

    const offer = await pc.createOffer();
    await pc.setLocalDescription(offer);

    // Wait briefly (max 1.5s) for ICE gathering to collect host candidates cleanly.
    await new Promise<void>((resolve) => {
      if (pc.iceGatheringState === "complete") {
        resolve();
        return;
      }
      const timer = window.setTimeout(resolve, 1500);
      pc.onicegatheringstatechange = () => {
        if (pc.iceGatheringState === "complete") {
          window.clearTimeout(timer);
          resolve();
        }
      };
    });

    const localSdp = pc.localDescription?.sdp || offer.sdp || "";
    const answer = await this.cb.sendOffer(localSdp, opts.provider, hasVideo);
    if (this.closed) return;
    this.connectedModel = answer.model;
    await pc.setRemoteDescription({ type: "answer", sdp: answer.sdp });
    this.cb.onConnected?.(answer.model, hasVideo, answer.fallbackReason);
  }

  sendText(text: string): boolean {
    if (!this.dc || this.dc.readyState !== "open") return false;
    const trimmed = text.trim();
    if (!trimmed) return false;
    this.sendEvent({
      type: "conversation.item.create",
      item: {
        type: "message",
        role: "user",
        content: [{ type: "input_text", text: trimmed }],
      },
    });
    this.requestResponse();
    return true;
  }

  private requestResponse(): void {
    if (this.responseActive) {
      this.pendingResponseCreate = true;
      return;
    }
    this.responseActive = true;
    this.pendingResponseCreate = false;
    this.sendEvent({ type: "response.create" });
  }

  private sendEvent(payload: Record<string, unknown>): void {
    if (this.dc && this.dc.readyState === "open") {
      this.dc.send(JSON.stringify(payload));
    }
  }

  private async handleDataMessage(raw: string): Promise<void> {
    let ev: Record<string, unknown>;
    try {
      ev = JSON.parse(raw) as Record<string, unknown>;
    } catch {
      return;
    }
    const kind = String(ev.type || "");
    if (kind === "response.created") {
      this.responseActive = true;
      return;
    }
    if (kind === "response.done") {
      this.responseActive = false;
      if (this.pendingResponseCreate) {
        this.requestResponse();
      }
      return;
    }
    if (kind === "conversation.item.input_audio_transcription.completed") {
      const txt = String(ev.transcript || "").trim();
      if (txt && !txt.includes("简体中文桌面语音控制指令")) {
        this.cb.onTranscript?.("user", txt, true);
      }
      return;
    }
    if (kind === "response.audio_transcript.done" || kind === "response.output_audio_transcript.done") {
      const txt = String(ev.transcript || "").trim();
      if (txt) this.cb.onTranscript?.("agent", txt, true);
      return;
    }
    if (kind === "response.function_call_arguments.done") {
      const callId = String(ev.call_id || "");
      const name = String(ev.name || "");
      let args: Record<string, unknown> = {};
      try {
        args = JSON.parse(String(ev.arguments || "{}")) as Record<string, unknown>;
      } catch {
        args = {};
      }
      if (!callId || !name) return;
      let output: Record<string, unknown>;
      try {
        output = await this.cb.onToolCall(callId, name, args);
      } catch (err) {
        output = { ok: false, error: err instanceof Error ? err.message : String(err) };
      }
      this.sendEvent({
        type: "conversation.item.create",
        item: {
          type: "function_call_output",
          call_id: callId,
          output: JSON.stringify(output),
        },
      });
      this.requestResponse();
    }
  }

  stop(): void {
    this.closed = true;
    try {
      this.dc?.close();
    } catch {
      // Ignore close errors.
    }
    this.dc = null;
    try {
      this.pc?.close();
    } catch {
      // Ignore close errors.
    }
    this.pc = null;
    if (this.audioEl) {
      this.audioEl.srcObject = null;
      this.audioEl = null;
    }
    if (this.videoStream) {
      for (const t of this.videoStream.getTracks()) t.stop();
      this.videoStream = null;
    }
  }
}
