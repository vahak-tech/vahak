import { useSyncExternalStore } from "react";
import { signedOut } from "./api";

/**
 * The dashboard's one live connection: GET /api/events.
 *
 * The server says what changed ({type, id}) and the screens read the details through the
 * normal routes. It is read with fetch rather than EventSource for two reasons: a fetch
 * stream shows the server's comment pings, so a half-open connection is noticed within a
 * minute, and it shows a 401, so an expired session ends the stream instead of retrying.
 *
 * There are no event ids, so nothing is replayed after a gap. Every (re)connect starts with
 * a `hello`, and listeners treat that as "reload everything you show".
 */

export type ConnectionState = "connecting" | "live" | "reconnecting";
export type Change = { type: string; id: string };
export type FeedEvent = ({ kind: "change" } & Change) | { kind: "resync" };

// The server pings every 20 s. Three missed pings is a dead connection.
const WATCHDOG_MS = 60_000;
const RETRY_MIN_MS = 1_000;
const RETRY_MAX_MS = 30_000;

type Listener = (event: FeedEvent) => void;

class Feed {
  state: ConnectionState = "connecting";
  /** When the current connection was asked for. Data read after this cannot have missed a change. */
  attemptedAt = 0;
  private listeners = new Set<Listener>();
  private watchers = new Set<() => void>();
  private abort: AbortController | null = null;
  private running = false;

  subscribe = (listener: Listener) => {
    this.listeners.add(listener);
    return () => void this.listeners.delete(listener);
  };

  watch = (callback: () => void) => {
    this.watchers.add(callback);
    return () => void this.watchers.delete(callback);
  };

  getState = () => this.state;

  private set(state: ConnectionState) {
    if (this.state === state) return;
    this.state = state;
    this.watchers.forEach((w) => w());
  }

  private emit(event: FeedEvent) {
    this.listeners.forEach((l) => l(event));
  }

  /** The network came back: drop the old connection and reconnect without waiting. */
  private wake = () => {
    this.hurry = true;
    this.abort?.abort();
  };
  private hurry = false;

  private visible = () => {
    if (!document.hidden && this.state === "reconnecting") this.wake();
  };

  start() {
    if (this.running) return;
    this.running = true;
    window.addEventListener("online", this.wake);
    document.addEventListener("visibilitychange", this.visible);
    this.set("connecting");
    void this.loop();
  }

  stop() {
    this.running = false;
    window.removeEventListener("online", this.wake);
    document.removeEventListener("visibilitychange", this.visible);
    this.abort?.abort();
  }

  private async loop() {
    let delay = RETRY_MIN_MS;
    while (this.running) {
      const control = new AbortController();
      this.abort = control;
      let watchdog: number | undefined;
      const arm = () => {
        window.clearTimeout(watchdog);
        watchdog = window.setTimeout(() => control.abort(), WATCHDOG_MS);
      };
      try {
        arm();
        this.attemptedAt = Date.now();
        const response = await fetch("/api/events", {
          headers: { Accept: "text/event-stream" },
          credentials: "same-origin",
          cache: "no-store",
          signal: control.signal,
        });
        if (response.status === 401) {
          this.running = false;
          signedOut();
          break;
        }
        if (!response.ok || !response.body) throw new Error(`events ${response.status}`);
        const reader = response.body.getReader();
        const decoder = new TextDecoder();
        let buffer = "";
        let name = "message";
        let data = "";
        for (;;) {
          const { done, value } = await reader.read();
          if (done) break;
          arm();
          buffer += decoder.decode(value, { stream: true });
          // A CR at the very end may be the first half of a CRLF.
          const hold = buffer.endsWith("\r") ? 1 : 0;
          const ready = buffer.slice(0, buffer.length - hold).replace(/\r\n?/g, "\n");
          buffer = buffer.slice(buffer.length - hold);
          const lines = ready.split("\n");
          const rest = lines.pop() ?? "";
          buffer = rest + buffer;
          for (const line of lines) {
            if (line === "") {
              if (data) {
                if (name === "hello") {
                  delay = RETRY_MIN_MS;
                  this.set("live");
                  this.emit({ kind: "resync" });
                } else if (name === "change") {
                  try {
                    const change = JSON.parse(data) as Change;
                    this.emit({ kind: "change", type: change.type, id: change.id });
                  } catch {
                    this.emit({ kind: "resync" });
                  }
                }
              }
              name = "message";
              data = "";
            } else if (line.startsWith(":")) {
              // a ping; arm() above already reset the watchdog
            } else {
              const colon = line.indexOf(":");
              const field = colon < 0 ? line : line.slice(0, colon);
              const text = colon < 0 ? "" : line.slice(colon + 1).replace(/^ /, "");
              if (field === "event") name = text;
              else if (field === "data") data = data ? `${data}\n${text}` : text;
            }
          }
        }
      } catch {
        // dropped, refused or timed out: fall through to the retry below
      } finally {
        window.clearTimeout(watchdog);
      }
      if (!this.running) break;
      this.set("reconnecting");
      if (this.hurry) {
        this.hurry = false;
        delay = RETRY_MIN_MS;
      } else {
        await new Promise((resolve) => window.setTimeout(resolve, delay + Math.random() * 400));
        delay = Math.min(delay * 2, RETRY_MAX_MS);
      }
    }
  }
}

export const feed = new Feed();

export function useConnection(): ConnectionState {
  return useSyncExternalStore(feed.watch, feed.getState);
}

const onlineWatch = (callback: () => void) => {
  window.addEventListener("online", callback);
  window.addEventListener("offline", callback);
  return () => {
    window.removeEventListener("online", callback);
    window.removeEventListener("offline", callback);
  };
};

/** False while the browser knows it has no network. */
export function useOnline(): boolean {
  return useSyncExternalStore(onlineWatch, () => navigator.onLine);
}
