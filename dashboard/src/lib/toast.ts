import { useSyncExternalStore } from "react";

// A small toast store. Sonner would be the usual choice, but it injects a <style> element,
// which the server's Content-Security-Policy refuses.

export type Toast = { id: number; tone: "good" | "bad" | "info"; text: string };

let items: Toast[] = [];
let next = 1;
const watchers = new Set<() => void>();
const publish = () => watchers.forEach((w) => w());

function add(tone: Toast["tone"], text: string) {
  const id = next++;
  items = [...items.slice(-3), { id, tone, text }];
  publish();
  window.setTimeout(() => dismiss(id), tone === "bad" ? 9000 : 4500);
}

export function dismiss(id: number) {
  items = items.filter((t) => t.id !== id);
  publish();
}

export const toast = {
  done: (text: string) => add("good", text),
  fail: (text: string) => add("bad", text),
  info: (text: string) => add("info", text),
};

export function useToasts(): Toast[] {
  return useSyncExternalStore(
    (cb) => {
      watchers.add(cb);
      return () => void watchers.delete(cb);
    },
    () => items,
  );
}
