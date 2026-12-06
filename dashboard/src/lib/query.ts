import { useCallback, useEffect, useReducer, useRef, useSyncExternalStore } from "react";
import { feed, type Change } from "./live";

type Options = {
  /** Reload when the server reports a change this function accepts. */
  on?: (change: Change) => boolean;
  /** Also reload on this timer when live SSE is down (or always if `pollWhenLive`). */
  every?: number;
  pollWhenLive?: boolean;
  enabled?: boolean;
};

type Snapshot<T> = { data: T | undefined; error: Error | null; loading: boolean; refreshing: boolean };

type Entry = {
  snap: Snapshot<unknown>;
  at: number;
  began: number;
  load: () => Promise<unknown>;
  running: Promise<void> | null;
  again: boolean;
  watchers: Set<() => void>;
};

// Answers stay here while the app is open, so going back to a screen shows it at once and
// refreshes it behind the scenes. They are dropped at sign-out.
const cache = new Map<string, Entry>();
const MAX_ENTRIES = 80;
const FRESH_MS = 3_000;
const idle = { data: undefined, error: null, loading: true, refreshing: false } as Snapshot<unknown>;

function entryFor(key: string, load: () => Promise<unknown>): Entry {
  let entry = cache.get(key);
  if (!entry) {
    if (cache.size >= MAX_ENTRIES) {
      for (const [k, e] of cache) {
        if (e.watchers.size === 0) {
          cache.delete(k);
          if (cache.size < MAX_ENTRIES) break;
        }
      }
    }
    entry = { snap: idle, at: 0, began: 0, load, running: null, again: false, watchers: new Set() };
    cache.set(key, entry);
  }
  entry.load = load;
  return entry;
}

function publish(entry: Entry, snap: Snapshot<unknown>) {
  entry.snap = snap;
  entry.watchers.forEach((w) => w());
}

/** One request at a time per key. A change that lands mid-request earns one more afterwards. */
function refresh(entry: Entry, join = false): Promise<void> {
  if (entry.running) {
    // Joining is for a screen that just opened: the request on its way is new enough.
    if (!join) entry.again = true;
    return entry.running;
  }
  entry.began = Date.now();
  const hadData = entry.snap.data !== undefined;
  if (hadData) publish(entry, { ...entry.snap, refreshing: true });
  entry.running = (async () => {
    try {
      const data = await entry.load();
      entry.at = Date.now();
      publish(entry, { data, error: null, loading: false, refreshing: false });
    } catch (problem) {
      publish(entry, { data: entry.snap.data, error: problem as Error, loading: false, refreshing: false });
    } finally {
      entry.running = null;
      if (entry.again) {
        entry.again = false;
        void refresh(entry);
      }
    }
  })();
  return entry.running;
}

/** Forget everything, for sign-out. */
export function clearCache() {
  cache.clear();
}

/** Mark every answer stale and reload the ones on screen. Called after a change succeeds. */
export function invalidateAll() {
  for (const entry of cache.values()) {
    entry.at = 0;
    if (entry.watchers.size > 0) void refresh(entry);
  }
}

/**
 * Loads data, shows what it already has at once, and keeps it fresh from the live feed.
 *
 * It reloads only for the changes `on` accepts, merges bursts into one request, and keeps
 * showing the old data while it reloads. After a reconnect (`resync`) it always reloads.
 */
export function useQuery<T>(key: string, load: () => Promise<T>, options: Options = {}) {
  const enabled = options.enabled ?? true;
  const accept = useRef(options.on);
  accept.current = options.on;
  const entry = enabled ? entryFor(key, load) : null;

  const subscribe = useCallback(
    (callback: () => void) => {
      entry?.watchers.add(callback);
      return () => void entry?.watchers.delete(callback);
    },
    [entry],
  );
  const snap = useSyncExternalStore(subscribe, () => (entry ? entry.snap : idle)) as Snapshot<T>;

  useEffect(() => {
    if (entry && Date.now() - entry.at > FRESH_MS) void refresh(entry, true);
  }, [entry]);

  useEffect(() => {
    if (!entry) return;
    let timer: number | undefined;
    const soon = () => {
      // Many changes arrive together, so they cause one reload.
      timer ??= window.setTimeout(() => {
        timer = undefined;
        void refresh(entry);
      }, 250);
    };
    const off = feed.subscribe((event) => {
      // A first connection says "start from here". Data read after it was asked for is current.
      if (event.kind === "resync") {
        if (entry.began < feed.attemptedAt) soon();
      } else if (accept.current?.(event)) soon();
    });
    const interval = options.every
      ? window.setInterval(
          () => !document.hidden && (options.pollWhenLive || feed.getState() !== "live") && void refresh(entry),
          options.every,
        )
      : undefined;
    // Coming back to a tab that sat in the background: catch up if the answer is old.
    const visible = () => {
      if (
        !document.hidden &&
        (options.pollWhenLive || feed.getState() !== "live") &&
        Date.now() - entry.at > Math.min(options.every ?? 30_000, 30_000)
      ) {
        void refresh(entry);
      }
    };
    document.addEventListener("visibilitychange", visible);
    return () => {
      off();
      document.removeEventListener("visibilitychange", visible);
      window.clearTimeout(timer);
      window.clearInterval(interval);
    };
  }, [entry, options.every, options.pollWhenLive]);

  const reload = useCallback(() => (entry ? refresh(entry) : Promise.resolve()), [entry]);
  return { data: snap.data, error: snap.error, loading: snap.loading && enabled, refreshing: snap.refreshing, reload };
}

/** A clock that ticks, so "12s ago" stays true while the page is open. */
export function useNow(every = 10_000) {
  const [, tick] = useReducer((n: number) => n + 1, 0);
  useEffect(() => {
    const timer = window.setInterval(tick, every);
    return () => window.clearInterval(timer);
  }, [every]);
  return Date.now();
}

export const isType =
  (...types: string[]) =>
  (change: Change) =>
    types.includes(change.type);
