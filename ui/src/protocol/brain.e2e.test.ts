// @vitest-environment node
import { spawn, type ChildProcess } from "node:child_process";
import fs from "node:fs";
import net from "node:net";
import path from "node:path";
import { describe, expect, it } from "vitest";
import WebSocket from "ws";
import { VoxPilotClient, type SocketLike } from "./client";
import type { BrainEvent } from "./types";

const REPO_ROOT = path.resolve(process.cwd(), "..");
const VENV_PYTHON =
  process.platform === "win32"
    ? path.join(REPO_ROOT, ".venv", "Scripts", "python.exe")
    : path.join(REPO_ROOT, ".venv", "bin", "python");

function findFreePort(): Promise<number> {
  return new Promise((resolve, reject) => {
    const srv = net.createServer();
    srv.listen(0, "127.0.0.1", () => {
      const addr = srv.address();
      if (!addr || typeof addr === "string") {
        srv.close();
        return reject(new Error("could not allocate port"));
      }
      const { port } = addr;
      srv.close(() => resolve(port));
    });
    srv.on("error", reject);
  });
}

function makeValidJpeg(): Promise<Uint8Array> {
  return new Promise((resolve, reject) => {
    const py = spawn(VENV_PYTHON, [
      "-c",
      "import io, sys; from PIL import Image; b=io.BytesIO(); Image.new('RGB',(320,180),'white').save(b,'JPEG'); sys.stdout.buffer.write(b.getvalue())",
    ]);
    const chunks: Buffer[] = [];
    py.stdout.on("data", (d) => chunks.push(Buffer.from(d)));
    py.on("close", (code) => {
      if (code !== 0) return reject(new Error(`jpeg gen exited ${code}`));
      resolve(new Uint8Array(Buffer.concat(chunks)));
    });
  });
}

function waitForPort(port: number, timeoutMs = 8000): Promise<void> {
  const deadline = Date.now() + timeoutMs;
  return new Promise((resolve, reject) => {
    const attempt = () => {
      const sock = net.createConnection({ host: "127.0.0.1", port }, () => {
        sock.end();
        resolve();
      });
      sock.on("error", () => {
        if (Date.now() > deadline) {
          reject(new Error(`brain port ${port} did not open within ${timeoutMs}ms`));
        } else {
          setTimeout(attempt, 100);
        }
      });
    };
    attempt();
  });
}

describe.skipIf(!fs.existsSync(VENV_PYTHON))("UI client <-> Python voxpilot serve E2E", () => {
  it("runs Chinese instant command and scripted demo over real WebSocket v1", async () => {
    const port = await findFreePort();
    const jpeg = await makeValidJpeg();
    const brain: ChildProcess = spawn(
      VENV_PYTHON,
      [
        "-m",
        "freefall.cli",
        "serve",
        "--host",
        "127.0.0.1",
        "--port",
        String(port),
        "--provider",
        "fake:demo",
        "--decider",
        "local",
      ],
      { cwd: REPO_ROOT, stdio: "ignore" },
    );

    try {
      await waitForPort(port);

      const seen: BrainEvent[] = [];
      const waiters: Array<(ev: BrainEvent) => void> = [];
      const nextEvent = (predicate: (ev: BrainEvent) => boolean, timeoutMs = 5000): Promise<BrainEvent> => {
        const existing = seen.find(predicate);
        if (existing) return Promise.resolve(existing);
        return new Promise((resolve, reject) => {
          const timer = setTimeout(() => reject(new Error("timed out waiting for brain event")), timeoutMs);
          const handler = (ev: BrainEvent) => {
            if (predicate(ev)) {
              clearTimeout(timer);
              const idx = waiters.indexOf(handler);
              if (idx >= 0) waiters.splice(idx, 1);
              resolve(ev);
            }
          };
          waiters.push(handler);
        });
      };

      const client = new VoxPilotClient(
        {
          onEvent: (ev) => {
            seen.push(ev);
            if (ev.type === "computer.commands") {
              client.ackCommands(
                ev.data.cmds.map((c) => ({
                  cmd_id: c.cmd_id,
                  ok: true,
                  at: 1,
                  observed: { via: "dry-run" },
                })),
              );
            }
            for (const w of waiters.slice()) w(ev);
          },
        },
        (url) => new WebSocket(url) as unknown as SocketLike,
      );

      client.connect({ url: `ws://127.0.0.1:${port}/v1/session`, mode: "dry-run" });

      const created = await nextEvent((e) => e.type === "session.created");
      expect(created.type === "session.created" && created.data.provider).toBe("fake:demo");

      // Push a valid screen frame so instant commands have frame geometry.
      expect(client.sendScreenFrame(jpeg, 320, 180, 1)).toBe(1);

      // 1. Chinese zero-model instant command -> immediate scroll command + task done
      expect(client.sendText("向下滚动")).toBe(true);
      const scrollCmd = await nextEvent(
        (e) =>
          e.type === "computer.commands" &&
          e.data.cmds.some((c) => c.line.startsWith("scroll ") && c.line.endsWith("0 360")),
      );
      expect(scrollCmd.type).toBe("computer.commands");

      await nextEvent(
        (e) => e.type === "task.updated" && e.data.title === "向下滚动" && e.data.state === "done",
      );

      // 2. Skydive live preferences update (custom instructions + mouse speed)
      expect(
        client.updatePreferences({
          custom_instructions: "默认使用中文回复",
          mouse_speed: "deliberate",
          model_speed: "fastest",
          keep_focus: "always",
        }),
      ).toBe(true);
      const prefsUpdated = await nextEvent((e) => e.type === "session.preferences.updated");
      expect(prefsUpdated.type).toBe("session.preferences.updated");
      if (prefsUpdated.type === "session.preferences.updated") {
        expect(prefsUpdated.data.custom_instructions).toBe("默认使用中文回复");
        expect(prefsUpdated.data.mouse_speed).toBe("deliberate");
        expect(prefsUpdated.data.model_speed).toBe("fastest");
        expect(prefsUpdated.data.keep_focus).toBe("always");
      }

      // 3. Scripted planner demo over real WebSocket
      expect(client.sendText("show me a dry run")).toBe(true);
      const said = await nextEvent((e) => e.type === "say");
      expect(said.type === "say" && said.data.text.length > 0).toBe(true);
      await nextEvent(
        (e) => e.type === "task.updated" && e.data.title === "show me a dry run" && e.data.state === "done",
        8000,
      );

      // 4. Skydive memory reset round-trip
      expect(client.resetMemory()).toBe(true);
      const memReset = await nextEvent((e) => e.type === "session.memory.reset");
      expect(memReset.type === "session.memory.reset" && memReset.data.ok).toBe(true);

      client.disconnect();
    } finally {
      brain.kill("SIGTERM");
    }
  }, 20000);

  it("enforces --remote-token over WebSocket subprotocol authentication", async () => {
    const port = await findFreePort();
    const secret = "e2e-remote-token-xyz";
    const brain: ChildProcess = spawn(
      VENV_PYTHON,
      [
        "-m",
        "freefall.cli",
        "serve",
        "--host",
        "127.0.0.1",
        "--port",
        String(port),
        "--provider",
        "fake:demo",
        "--decider",
        "local",
        "--remote-token",
        secret,
      ],
      { cwd: REPO_ROOT, stdio: "ignore" },
    );

    try {
      await waitForPort(port);

      // 1. Unauthenticated connection is rejected (closed with 1008)
      const closedCode = await new Promise<number>((resolve, reject) => {
        const ws = new WebSocket(`ws://127.0.0.1:${port}/v1/session`);
        const timer = setTimeout(() => reject(new Error("expected close 1008")), 4000);
        ws.on("close", (code) => {
          clearTimeout(timer);
          resolve(code);
        });
        ws.on("error", () => {
          // Close event follows.
        });
      });
      expect(closedCode).toBe(1008);

      // 2. Authenticated connection via VoxPilotClient token succeeds
      const created = await new Promise<BrainEvent>((resolve, reject) => {
        const timer = setTimeout(() => reject(new Error("timed out waiting for session.created")), 5000);
        const client = new VoxPilotClient(
          {
            onEvent: (ev) => {
              if (ev.type === "session.created") {
                clearTimeout(timer);
                client.disconnect();
                resolve(ev);
              }
            },
          },
          (url, protocols) => new WebSocket(url, protocols) as unknown as SocketLike,
        );
        client.connect({
          url: `ws://127.0.0.1:${port}/v1/session`,
          mode: "dry-run",
          token: secret,
        });
      });
      expect(created.type).toBe("session.created");
    } finally {
      brain.kill("SIGTERM");
    }
  }, 20000);
});
