import { cn, words } from "@/lib/utils";

export type Tone = "good" | "warn" | "bad" | "live" | "idle";

const TONES: Record<string, Tone> = {
  // jobs
  prepared: "idle",
  queued: "idle",
  running: "live",
  paused: "warn",
  completed: "good",
  partially_completed: "warn",
  aborted: "idle",
  // targets and attempts
  pending: "idle",
  succeeded: "good",
  failed: "bad",
  ignored: "idle",
  blocked: "warn",
  lost: "warn",
  // devices, codes, hosts
  online: "good",
  offline: "idle",
  paired: "good",
  revoked: "bad",
  active: "good",
  used: "idle",
  expired: "idle",
  ok: "good",
  unsafe: "bad",
  backing_off: "warn",
  healthy: "good",
  // storage, exports, purges
  ready: "good",
  partial: "warn",
  stored: "good",
  device: "idle",
  s3: "good",
  server: "good",
  changed: "warn",
  unchanged: "idle",
  sent: "good",
  grace: "warn",
  unlicensed: "idle",
  triggered: "live",
  skipped: "idle",
};

const STYLES: Record<Tone, string> = {
  good: "bg-good-soft text-good",
  warn: "bg-warn-soft text-warn",
  bad: "bg-bad-soft text-bad",
  live: "bg-primary text-primary-foreground",
  idle: "bg-muted text-muted-foreground",
};

const DOT: Record<Tone, string> = {
  good: "bg-good",
  warn: "bg-warn",
  bad: "bg-bad",
  live: "bg-primary-foreground tick-running",
  idle: "bg-idle",
};

export const toneOf = (value: string): Tone => TONES[value] ?? "idle";

export function StatusBadge({
  value,
  label,
  tone,
  className,
}: {
  value: string;
  label?: string;
  tone?: Tone;
  className?: string;
}) {
  const t = tone ?? toneOf(value);
  return (
    <span
      className={cn(
        "inline-flex h-5 items-center gap-1.5 rounded-full px-2 text-xs font-medium whitespace-nowrap",
        STYLES[t],
        className,
      )}
    >
      <span aria-hidden className={cn("size-1.5 rounded-full", DOT[t])} />
      {label ?? words(value)}
    </span>
  );
}

export function sandboxTone(value: string | null): Tone {
  if (!value) return "idle";
  if (value === "ok") return "good";
  if (value === "unsafe" || value === "failed") return "bad";
  return "warn";
}

export function SandboxBadge({ value }: { value: string | null }) {
  if (!value) return <span className="text-muted-foreground">not reported</span>;
  return <StatusBadge value={value} tone={sandboxTone(value)} label={`sandbox ${words(value)}`} />;
}

export function DeviceStatus({
  device,
}: {
  device: { status: string; online: boolean; paused: boolean };
}) {
  if (device.status === "revoked") return <StatusBadge value="revoked" />;
  if (device.status === "pending") return <StatusBadge value="pending" tone="idle" label="waiting to pair" />;
  return (
    <span className="inline-flex flex-wrap items-center gap-1">
      <StatusBadge value={device.online ? "online" : "offline"} />
      {device.paused && <StatusBadge value="paused" />}
    </span>
  );
}

/** The colour a tick or segment takes, shared by the pace ribbon and the progress bar. */
export const FILL: Record<string, string> = {
  succeeded: "bg-good",
  failed: "bg-bad",
  running: "bg-primary",
  pending: "bg-idle/50",
  lost: "bg-warn",
  blocked: "bg-warn",
  aborted: "bg-idle",
  ignored: "bg-idle/80",
};
