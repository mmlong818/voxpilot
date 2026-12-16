import React from "react";
import type { InkDrawData, MouseSpeed } from "../protocol/types";

interface OverlayCanvasProps {
  inkShapes: InkDrawData[];
  cursor: { x: number; y: number } | null;
  mouseSpeed: MouseSpeed;
  viewWidth?: number;
  viewHeight?: number;
  fullscreen?: boolean;
}

const CURSOR_DURATION_MS: Record<MouseSpeed, number> = {
  deliberate: 750,
  balanced: 380,
  fast: 150,
};

export const OverlayCanvas: React.FC<OverlayCanvasProps> = ({
  inkShapes,
  cursor,
  mouseSpeed,
  viewWidth = 1280,
  viewHeight = 720,
  fullscreen = false,
}) => {
  const duration = CURSOR_DURATION_MS[mouseSpeed] ?? 380;
  const clampX = (v: number) => Math.max(8, Math.min(viewWidth - 8, Number.isFinite(v) ? v : 0));
  const clampY = (v: number) => Math.max(8, Math.min(viewHeight - 8, Number.isFinite(v) ? v : 0));

  return (
    <div
      className={fullscreen ? "sd-overlay-fullscreen" : "sd-overlay-embedded"}
      aria-hidden="true"
    >
      <svg
        className="sd-overlay-svg"
        viewBox={`0 0 ${viewWidth} ${viewHeight}`}
        preserveAspectRatio="none"
      >
        <defs>
          <marker
            id="sd-ink-arrow"
            markerWidth="9"
            markerHeight="9"
            refX="7"
            refY="4.5"
            orient="auto"
          >
            <path d="M0,0 L9,4.5 L0,9 Z" fill="var(--sd-warn)" />
          </marker>
        </defs>
        {inkShapes.map((shape, idx) => {
          const color = shape.color || "var(--sd-warn)";
          const p = shape.params || {};
          const key = (shape as { _id?: string })._id ?? idx;
          if (shape.shape === "circle") {
            const hasRadius = typeof p.r === "number" && Number.isFinite(p.r);
            const bw = Number(p.w ?? p.width ?? 0);
            const bh = Number(p.h ?? p.height ?? 0);
            const r = hasRadius
              ? Math.max(8, Math.min(240, Number(p.r)))
              : bw > 0 || bh > 0
                ? Math.max(8, Math.min(240, Math.max(bw, bh) / 2))
                : 24;
            const cx = clampX(hasRadius ? Number(p.x ?? 0) : Number(p.x ?? 0) + bw / 2);
            const cy = clampY(hasRadius ? Number(p.y ?? 0) : Number(p.y ?? 0) + bh / 2);
            return (
              <circle
                key={key}
                cx={cx}
                cy={cy}
                r={r}
                fill="none"
                stroke={color}
                strokeWidth="3"
                strokeDasharray="6 4"
              />
            );
          }
          if (shape.shape === "rect") {
            const rx = clampX(Number(p.x ?? 0));
            const ry = clampY(Number(p.y ?? 0));
            const rw = Math.max(12, Math.min(viewWidth - rx, Number(p.w ?? p.width ?? 100)));
            const rh = Math.max(12, Math.min(viewHeight - ry, Number(p.h ?? p.height ?? 60)));
            return (
              <rect
                key={idx}
                x={rx}
                y={ry}
                width={rw}
                height={rh}
                rx="10"
                fill="none"
                stroke={color}
                strokeWidth="3"
              />
            );
          }
          if (shape.shape === "arrow" || shape.shape === "line") {
            return (
              <line
                key={idx}
                x1={clampX(Number(p.x1 ?? 0))}
                y1={clampY(Number(p.y1 ?? 0))}
                x2={clampX(Number(p.x2 ?? 0))}
                y2={clampY(Number(p.y2 ?? 0))}
                stroke={color}
                strokeWidth="3"
                markerEnd={shape.shape === "arrow" ? "url(#sd-ink-arrow)" : undefined}
              />
            );
          }
          if (shape.shape === "text") {
            const text = String(p.text ?? p.label ?? "");
            const boxW = Math.min(viewWidth - 24, Math.max(120, text.length * 14 + 24));
            const tx = Math.max(16, Math.min(viewWidth - boxW - 8, Number(p.x ?? 120)));
            const ty = Math.max(30, Math.min(viewHeight - 16, Number(p.y ?? 120)));
            return (
              <g key={idx}>
                <rect
                  x={tx - 10}
                  y={ty - 22}
                  width={boxW}
                  height={32}
                  rx="8"
                  fill="var(--sd-surface)"
                  stroke={color}
                  strokeWidth="1.5"
                />
                <text
                  x={tx + 4}
                  y={ty - 2}
                  fill="var(--sd-fg)"
                  fontSize="14"
                  fontWeight="600"
                >
                  {text}
                </text>
              </g>
            );
          }
          return null;
        })}
      </svg>

      {cursor && (
        <div
          className="sd-ai-cursor"
          style={{
            left: `${Math.min(98, Math.max(2, (cursor.x / Math.max(1, viewWidth)) * 100))}%`,
            top: `${Math.min(96, Math.max(4, (cursor.y / Math.max(1, viewHeight)) * 100))}%`,
            transitionDuration: `${duration}ms`,
          }}
        >
          <svg width="24" height="24" viewBox="0 0 24 24" fill="none">
            <path
              d="M4 3L19 11.5L12.2 13.4L9.2 20L4 3Z"
              fill="var(--sd-accent)"
              stroke="var(--sd-surface)"
              strokeWidth="1.8"
              strokeLinejoin="round"
            />
          </svg>
          <span className="sd-ai-cursor-tag">VoxPilot</span>
        </div>
      )}
    </div>
  );
};
