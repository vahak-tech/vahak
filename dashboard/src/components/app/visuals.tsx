import { useMemo } from "react";
import type { Attempt } from "@/lib/api";
import { useNow } from "@/lib/query";
import { cn, duration, hostOf, plural, words } from "@/lib/utils";
import { FILL } from "./status";

/** Target counts as one bar, with the legend under it. */
export function CountBar({
  counts,
  order = ["succeeded", "running", "pending", "failed", "blocked", "ignored"],
  compact = false,
}: {
  counts: Record<string, number>;
  order?: string[];
  compact?: boolean;
}) {
  const total = Object.values(counts).reduce((a, b) => a + b, 0);
  const parts = order.filter((k) => counts[k]);
  const done = (counts.succeeded ?? 0) + (counts.ignored ?? 0);
  return (
    <div className="min-w-32">
      <div
        role="img"
        aria-label={`${done} of ${total} done`}
        className="flex h-2 w-full overflow-hidden rounded-full bg-muted"
      >
        {parts.map((k) => (
          <div
            key={k}
            title={`${counts[k]} ${words(k)}`}
            className={cn(FILL[k] ?? "bg-idle", k === "running" && "tick-running")}
            style={{ width: `${(counts[k] / total) * 100}%` }}
          />
        ))}
      </div>
      {!compact && (
        <ul className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground">
          {parts.map((k) => (
            <li key={k} className="flex items-center gap-1.5">
              <span aria-hidden className={cn("size-2 rounded-full", FILL[k] ?? "bg-idle")} />
              <span className="tabular-nums">{counts[k].toLocaleString()}</span> {words(k)}
            </li>
          ))}
        </ul>
      )}
      {compact && (
        <p className="mt-1 text-xs text-muted-foreground tabular-nums">
          {done.toLocaleString()} of {total.toLocaleString()}
          {counts.failed ? `, ${counts.failed} failed` : ""}
        </p>
      )}
    </div>
  );
}

const median = (values: number[]) => {
  const sorted = [...values].sort((a, b) => a - b);
  const mid = Math.floor(sorted.length / 2);
  return sorted.length % 2 ? sorted[mid] : (sorted[mid - 1] + sorted[mid]) / 2;
};

/**
 * The politeness rule made visible. One strip per device; every attempt is a tick placed at
 * the time it started. The space between ticks is the wait the server granted, so a site that
 * sees one visitor every two seconds looks like evenly spaced ticks.
 */
export function PaceRibbon({ attempts, live }: { attempts: Attempt[]; live: boolean }) {
  const now = useNow(1000);
  const lanes = useMemo(() => {
    const byDevice = new Map<string, Attempt[]>();
    for (const a of attempts) {
      const list = byDevice.get(a.device_name) ?? [];
      list.push(a);
      byDevice.set(a.device_name, list);
    }
    return [...byDevice.entries()]
      .map(([name, list]) => ({
        name,
        list: list.sort((a, b) => Date.parse(a.started_at) - Date.parse(b.started_at)),
      }))
      .sort((a, b) => a.name.localeCompare(b.name));
  }, [attempts]);

  if (attempts.length === 0) return null;

  const starts = attempts.map((a) => Date.parse(a.started_at));
  const ends = attempts.map((a) => (a.finished_at ? Date.parse(a.finished_at) : now));
  const from = Math.min(...starts);
  const to = Math.max(Math.max(...ends), from + 1000, live ? now : 0);
  const span = to - from;
  const stamp = (t: number) => new Date(t).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });

  return (
    <div className="flex flex-col gap-3">
      {lanes.map(({ name, list }) => {
        const gaps = list.slice(1).map((a, i) => Date.parse(a.started_at) - Date.parse(list[i].started_at));
        const hosts = new Set(list.map((a) => hostOf(a.url)));
        return (
          <div key={name} className="grid grid-cols-[minmax(7rem,12rem)_1fr] items-center gap-x-4 gap-y-1">
            <div className="min-w-0">
              <div className="truncate text-sm font-medium">{name}</div>
              <div className="text-xs text-muted-foreground">
                {plural(list.length, "attempt")}
                {gaps.length > 0 && (
                  <>
                    , usually {duration(median(gaps))} apart
                    {hosts.size > 1 ? ` across ${hosts.size} sites` : ""}
                  </>
                )}
              </div>
            </div>
            <div
              role="img"
              aria-label={`${name}: ${plural(list.length, "attempt")}${gaps.length ? `, usually ${duration(median(gaps))} apart` : ""}`}
              className="relative h-7 rounded-md bg-muted"
            >
              {list.map((a) => {
                const left = ((Date.parse(a.started_at) - from) / span) * 100;
                const end = a.finished_at ? Date.parse(a.finished_at) : now;
                const width = Math.max(((end - Date.parse(a.started_at)) / span) * 100, 0);
                return (
                  <span
                    key={a.id}
                    title={`${words(a.status)} · ${hostOf(a.url)} · ${stamp(Date.parse(a.started_at))}${a.http_status ? ` · HTTP ${a.http_status}` : ""}`}
                    className={cn(
                      "absolute top-1 bottom-1 min-w-[3px] rounded-[2px]",
                      FILL[a.status] ?? "bg-idle",
                      a.status === "running" && "tick-running",
                    )}
                    style={{ left: `${Math.min(left, 99.6)}%`, width: `${width}%` }}
                  />
                );
              })}
            </div>
          </div>
        );
      })}
      <div className="grid grid-cols-[minmax(7rem,12rem)_1fr] gap-x-4 text-xs text-muted-foreground">
        <span />
        <span className="flex justify-between tabular-nums">
          <span>{stamp(from)}</span>
          <span>{live ? "now" : stamp(to)}</span>
        </span>
      </div>
    </div>
  );
}
