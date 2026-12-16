/**
 * Binary media frame framing matching `x-media` in protocol/freefall-protocol.v1.json:
 *   struct `>BdI` (13 bytes, big-endian):
 *     - byte 0:     kind (uint8): 1 = screen_frame JPEG, 2 = audio_in PCM16 24kHz, 3 = voice_out PCM16 24kHz
 *     - bytes 1..8: ts (float64 seconds)
 *     - bytes 9..12: seq (uint32 monotonic sequence number)
 *   followed by payload bytes (PCM16 samples are little-endian).
 */

export const MEDIA_HEADER_BYTES = 13;

export const MEDIA_KIND_SCREEN = 1 as const;
export const MEDIA_KIND_AUDIO_IN = 2 as const;
export const MEDIA_KIND_VOICE_OUT = 3 as const;

export type MediaKind =
  | typeof MEDIA_KIND_SCREEN
  | typeof MEDIA_KIND_AUDIO_IN
  | typeof MEDIA_KIND_VOICE_OUT;

export interface DecodedMediaFrame {
  kind: number;
  ts: number;
  seq: number;
  payload: Uint8Array;
}

export function encodeMediaFrame(
  kind: MediaKind,
  ts: number,
  seq: number,
  payload: Uint8Array,
): Uint8Array {
  const out = new Uint8Array(MEDIA_HEADER_BYTES + payload.byteLength);
  const view = new DataView(out.buffer, out.byteOffset, out.byteLength);
  view.setUint8(0, kind);
  view.setFloat64(1, ts, false); // big-endian
  view.setUint32(9, seq >>> 0, false); // big-endian
  out.set(payload, MEDIA_HEADER_BYTES);
  return out;
}

export function decodeMediaFrame(buffer: ArrayBuffer | Uint8Array): DecodedMediaFrame {
  const bytes = buffer instanceof Uint8Array ? buffer : new Uint8Array(buffer);
  if (bytes.byteLength < MEDIA_HEADER_BYTES) {
    throw new RangeError(`media frame too short: ${bytes.byteLength} < ${MEDIA_HEADER_BYTES}`);
  }
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  const kind = view.getUint8(0);
  const ts = view.getFloat64(1, false);
  const seq = view.getUint32(9, false);
  const payload = bytes.subarray(MEDIA_HEADER_BYTES);
  return { kind, ts, seq, payload };
}

/**
 * Downsample Float32 mono audio from `inputRate` to 24 kHz signed 16-bit PCM (little-endian).
 */
export function float32ToPcm16_24k(samples: Float32Array, inputRate: number): Uint8Array {
  const targetRate = 24000;
  if (samples.length === 0 || inputRate <= 0) {
    return new Uint8Array(0);
  }
  const ratio = inputRate / targetRate;
  const outLen = Math.max(1, Math.floor(samples.length / ratio));
  const out = new Uint8Array(outLen * 2);
  const view = new DataView(out.buffer);
  for (let i = 0; i < outLen; i++) {
    const srcIdx = Math.min(samples.length - 1, Math.floor(i * ratio));
    const clamped = Math.max(-1, Math.min(1, samples[srcIdx]));
    const pcm = clamped < 0 ? Math.round(clamped * 0x8000) : Math.round(clamped * 0x7fff);
    view.setInt16(i * 2, pcm, true); // little-endian PCM16
  }
  return out;
}
