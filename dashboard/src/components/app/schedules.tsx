import { useEffect, useState, type FormEvent } from "react";
import { Link } from "react-router";
import { History, KeyRound, Pencil, Play, Rss, Trash2 } from "lucide-react";
import { Ago, useAction } from "@/components/app/helpers";
import { ErrorState, LoadingRows } from "@/components/app/page";
import { mergeUrlLines, SeedImporterDialog } from "@/components/app/seed-importer";
import { StatusBadge } from "@/components/app/status";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { Textarea } from "@/components/ui/textarea";
import {
  api,
  errorText,
  type JobSchedule,
  type SchedulePreviewSlot,
  type ScheduleRun,
  type Source,
  type StorageTarget,
} from "@/lib/api";
import { useQuery } from "@/lib/query";
import { toast } from "@/lib/toast";
import { plural } from "@/lib/utils";

const OVERLAP_LABELS: Record<JobSchedule["overlap_policy"], string> = {
  skip: "Skip if active",
  allow: "Allow concurrent",
  queue: "Queue next run",
  cancel_previous: "Cancel active run",
};

const MISFIRE_LABELS: Record<JobSchedule["misfire_policy"], string> = {
  run_once: "Coalesce & run once",
  skip: "Skip missed",
  catchup: "Catch up missed",
};

const QUIET_LABELS: Record<JobSchedule["quiet_window_policy"], string> = {
  skip: "Skip during window",
  defer: "Defer to window end",
};

function toLocalDateTimeInput(iso: string | null): string {
  if (!iso) return "";
  return iso.slice(0, 16);
}

export function ProScheduleNotice() {
  return (
    <Alert>
      <KeyRound />
      <AlertTitle>Pro feature — recurring cron/interval job schedules</AlertTitle>
      <AlertDescription>
        Automated recurring schedules, timezone calendars, quiet windows, misfire recovery, and
        schedule run history require a Vahak Pro, Team, or Enterprise license. Core jobs, Vahans, S3
        offload, exports, and purges remain free in Community ($0).{" "}
        <Link to="/license" className="underline underline-offset-4">
          Manage license
        </Link>
      </AlertDescription>
    </Alert>
  );
}

export function SchedulesTable({
  schedules,
  sources,
  showSource = false,
  readOnly,
  onChanged,
  onEdit,
  onHistory,
}: {
  schedules: JobSchedule[];
  sources: Source[];
  showSource?: boolean;
  readOnly: boolean;
  onChanged: () => void;
  onEdit: (s: JobSchedule) => void;
  onHistory: (s: JobSchedule) => void;
}) {
  const { busy, run } = useAction();
  const sourceById = new Map(sources.map((s) => [s.id, s]));

  return (
    <Table>
      <TableHeader>
        <TableRow>
          <TableHead>Name</TableHead>
          {showSource && <TableHead>Source</TableHead>}
          <TableHead>Cadence &amp; Policy</TableHead>
          <TableHead>Next run</TableHead>
          <TableHead>Runs / Last</TableHead>
          <TableHead>Enabled</TableHead>
          <TableHead />
        </TableRow>
      </TableHeader>
      <TableBody>
        {schedules.map((s) => {
          const src = sourceById.get(s.source_id);
          const hasBundle = Boolean(src?.instruction);
          return (
            <TableRow key={s.id}>
              <TableCell className="font-medium">
                <div>{s.name}</div>
                <div className="text-xs text-muted-foreground">
                  {plural(s.urls.length, "page")}
                  {s.on_complete_export_format ? ` · auto-${s.on_complete_export_format}` : ""}
                  {s.on_complete_changed_only ? " (changed)" : ""}
                  {s.target_tags?.length ? ` · tags: ${s.target_tags.join(",")}` : ""}
                  {s.quiet_window_start && s.quiet_window_end
                    ? ` · quiet ${s.quiet_window_start}-${s.quiet_window_end}`
                    : ""}
                </div>
                {s.paused_reason && (
                  <div className="text-xs text-warn">Paused: {s.paused_reason}</div>
                )}
              </TableCell>
              {showSource && (
                <TableCell className="text-sm">
                  <Link to={`/sources/${s.source_id}`} className="underline-offset-4 hover:underline">
                    {s.source_name || src?.name || s.source_id.slice(0, 8)}
                  </Link>
                </TableCell>
              )}
              <TableCell className="text-xs">
                <div className="mono">
                  {s.kind === "cron" ? s.cron_expr : `every ${s.interval_seconds}s`}
                  <span className="ml-1.5 text-muted-foreground">({s.timezone})</span>
                </div>
                <div className="text-muted-foreground">
                  {s.overlap_policy} · {s.misfire_policy}
                  {s.jitter_seconds > 0 ? ` · +0..${s.jitter_seconds}s` : ""}
                </div>
              </TableCell>
              <TableCell className="text-xs">
                <Ago value={s.next_run_at} />
              </TableCell>
              <TableCell className="text-xs">
                <div className="flex items-center gap-1.5">
                  <span className="tabular-nums">
                    {s.run_count}
                    {s.max_runs ? ` / ${s.max_runs}` : ""}
                  </span>
                  {s.last_status && <StatusBadge value={s.last_status} />}
                </div>
                {s.consecutive_failures > 0 && (
                  <div className="text-bad">
                    {s.consecutive_failures} failure{s.consecutive_failures === 1 ? "" : "s"}
                    {s.max_consecutive_failures ? ` / ${s.max_consecutive_failures}` : ""}
                  </div>
                )}
              </TableCell>
              <TableCell>
                <Switch
                  checked={s.enabled}
                  disabled={busy || readOnly}
                  onCheckedChange={async (checked) => {
                    await run(
                      () => api("PATCH", `/schedules/${s.id}`, { enabled: checked }),
                      checked ? "Schedule enabled." : "Schedule paused.",
                    );
                    onChanged();
                  }}
                />
              </TableCell>
              <TableCell className="text-right">
                <div className="inline-flex gap-1">
                  <Button
                    size="sm"
                    variant="ghost"
                    onClick={() => onHistory(s)}
                    aria-label={`History for ${s.name}`}
                  >
                    <History className="size-3.5" />
                  </Button>
                  {!readOnly && (
                    <>
                      <Button
                        size="sm"
                        variant="ghost"
                        disabled={busy}
                        onClick={() => onEdit(s)}
                        aria-label={`Edit ${s.name}`}
                      >
                        <Pencil className="size-3.5" />
                      </Button>
                      <Button
                        size="sm"
                        variant="outline"
                        disabled={busy || (src !== undefined && !hasBundle)}
                        onClick={async () => {
                          await run(() => api("POST", `/schedules/${s.id}/run`), "Triggered schedule.");
                          onChanged();
                        }}
                      >
                        <Play className="size-3.5" /> Run now
                      </Button>
                      <Button
                        size="sm"
                        variant="ghost"
                        disabled={busy}
                        onClick={async () => {
                          await run(() => api("DELETE", `/schedules/${s.id}`), "Schedule deleted.");
                          onChanged();
                        }}
                        aria-label={`Delete ${s.name}`}
                      >
                        <Trash2 className="size-3.5" />
                      </Button>
                    </>
                  )}
                </div>
              </TableCell>
            </TableRow>
          );
        })}
      </TableBody>
    </Table>
  );
}

export function ScheduleFormDialog({
  sources,
  fixedSourceId,
  targets,
  editing,
  open,
  onOpenChange,
  onSaved,
}: {
  sources: Source[];
  fixedSourceId?: string;
  targets: StorageTarget[];
  editing: JobSchedule | null;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onSaved: () => void;
}) {
  const [sourceId, setSourceId] = useState(fixedSourceId ?? sources[0]?.id ?? "");
  const [name, setName] = useState("");
  const [kind, setKind] = useState<"cron" | "interval">("cron");
  const [cronExpr, setCronExpr] = useState("0 * * * *");
  const [intervalSec, setIntervalSec] = useState("3600");
  const [tzName, setTzName] = useState("UTC");
  const [jitterSec, setJitterSec] = useState("0");
  const [overlapPolicy, setOverlapPolicy] = useState<JobSchedule["overlap_policy"]>("skip");
  const [misfirePolicy, setMisfirePolicy] = useState<JobSchedule["misfire_policy"]>("run_once");
  const [misfireGrace, setMisfireGrace] = useState("");
  const [maxFailures, setMaxFailures] = useState("");
  const [maxRuns, setMaxRuns] = useState("");
  const [startsAt, setStartsAt] = useState("");
  const [endsAt, setEndsAt] = useState("");
  const [quietStart, setQuietStart] = useState("");
  const [quietEnd, setQuietEnd] = useState("");
  const [quietPolicy, setQuietPolicy] = useState<JobSchedule["quiet_window_policy"]>("skip");
  const [urlsText, setUrlsText] = useState("");
  const [paramsText, setParamsText] = useState("{}");
  const [exportFmt, setExportFmt] = useState("none");
  const [changedOnly, setChangedOnly] = useState(false);
  const [unwrapJson, setUnwrapJson] = useState(false);
  const [targetTagsText, setTargetTagsText] = useState("");
  const [fanoutMode, setFanoutMode] = useState<"any_one" | "per_tag">("any_one");
  const [storageTargetId, setStorageTargetId] = useState("none");
  const [webhookUrl, setWebhookUrl] = useState("");
  const [webhookSecret, setWebhookSecret] = useState("");
  const [importingSeeds, setImportingSeeds] = useState(false);
  const [preview, setPreview] = useState<SchedulePreviewSlot[] | null>(null);
  const [previewErr, setPreviewErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    setError(null);
    setPreview(null);
    setPreviewErr(null);
    if (editing) {
      setSourceId(editing.source_id);
      setName(editing.name);
      setKind(editing.kind);
      setCronExpr(editing.cron_expr ?? "0 * * * *");
      setIntervalSec(String(editing.interval_seconds ?? 3600));
      setTzName(editing.timezone || "UTC");
      setJitterSec(String(editing.jitter_seconds ?? 0));
      setOverlapPolicy(editing.overlap_policy || (editing.allow_concurrent ? "allow" : "skip"));
      setMisfirePolicy(editing.misfire_policy || "run_once");
      setMisfireGrace(editing.misfire_grace_seconds ? String(editing.misfire_grace_seconds) : "");
      setMaxFailures(
        editing.max_consecutive_failures ? String(editing.max_consecutive_failures) : "",
      );
      setMaxRuns(editing.max_runs ? String(editing.max_runs) : "");
      setStartsAt(toLocalDateTimeInput(editing.starts_at));
      setEndsAt(toLocalDateTimeInput(editing.ends_at));
      setQuietStart(editing.quiet_window_start ?? "");
      setQuietEnd(editing.quiet_window_end ?? "");
      setQuietPolicy(editing.quiet_window_policy || "skip");
      setUrlsText(editing.urls.join("\n"));
      setParamsText(JSON.stringify(editing.parameters ?? {}, null, 2));
      setExportFmt(editing.on_complete_export_format ?? "none");
      setChangedOnly(Boolean(editing.on_complete_changed_only));
      setUnwrapJson(Boolean(editing.on_complete_unwrap_json));
      setTargetTagsText((editing.target_tags ?? []).join(", "));
      setFanoutMode(editing.fanout_mode ?? "any_one");
      setStorageTargetId(editing.on_complete_storage_target_id ?? "none");
      setWebhookUrl(editing.on_complete_webhook_url ?? "");
      setWebhookSecret("");
    } else {
      setSourceId(fixedSourceId ?? sources[0]?.id ?? "");
      setName("");
      setKind("cron");
      setCronExpr("0 * * * *");
      setIntervalSec("3600");
      setTzName("UTC");
      setJitterSec("0");
      setOverlapPolicy("skip");
      setMisfirePolicy("run_once");
      setMisfireGrace("");
      setMaxFailures("");
      setMaxRuns("");
      setStartsAt("");
      setEndsAt("");
      setQuietStart("");
      setQuietEnd("");
      setQuietPolicy("skip");
      setUrlsText("");
      setParamsText("{}");
      setExportFmt("none");
      setChangedOnly(false);
      setUnwrapJson(false);
      setTargetTagsText("");
      setFanoutMode("any_one");
      setStorageTargetId("none");
      setWebhookUrl("");
      setWebhookSecret("");
    }
  }, [open, editing, fixedSourceId, sources]);

  async function runPreview() {
    setPreviewErr(null);
    try {
      const res = await api<{ upcoming: SchedulePreviewSlot[] }>("POST", "/schedules/preview", {
        kind,
        ...(kind === "cron"
          ? { cron_expr: cronExpr.trim() }
          : { interval_seconds: Number(intervalSec) || 60 }),
        timezone: tzName.trim() || "UTC",
        jitter_seconds: Number(jitterSec) || 0,
        starts_at: startsAt ? new Date(startsAt).toISOString() : null,
        ends_at: endsAt ? new Date(endsAt).toISOString() : null,
        quiet_window_start: quietStart.trim() || null,
        quiet_window_end: quietEnd.trim() || null,
        quiet_window_policy: quietPolicy,
        count: 5,
      });
      setPreview(res.upcoming);
    } catch (problem) {
      setPreview(null);
      setPreviewErr(errorText(problem));
    }
  }

  async function submit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    const urls = urlsText.split("\n").map((l) => l.trim()).filter(Boolean);
    if (urls.length === 0) {
      setError("Enter at least one URL.");
      return;
    }
    let parsedParams: Record<string, unknown> = {};
    if (paramsText.trim()) {
      try {
        const val = JSON.parse(paramsText);
        if (!val || typeof val !== "object" || Array.isArray(val)) {
          setError("Parameters must be a JSON object.");
          return;
        }
        parsedParams = val as Record<string, unknown>;
      } catch {
        setError("Parameters must be valid JSON.");
        return;
      }
    }

    const payload: Record<string, unknown> = {
      name: name.trim(),
      kind,
      ...(kind === "cron"
        ? { cron_expr: cronExpr.trim(), interval_seconds: null }
        : { interval_seconds: Number(intervalSec) || 3600, cron_expr: null }),
      timezone: tzName.trim() || "UTC",
      jitter_seconds: Number(jitterSec) || 0,
      starts_at: startsAt ? new Date(startsAt).toISOString() : null,
      ends_at: endsAt ? new Date(endsAt).toISOString() : null,
      max_runs: maxRuns.trim() ? Number(maxRuns) : null,
      quiet_window_start: quietStart.trim() || null,
      quiet_window_end: quietEnd.trim() || null,
      quiet_window_policy: quietPolicy,
      urls,
      parameters: parsedParams,
      overlap_policy: overlapPolicy,
      misfire_policy: misfirePolicy,
      misfire_grace_seconds: misfireGrace.trim() ? Number(misfireGrace) : null,
      max_consecutive_failures: maxFailures.trim() ? Number(maxFailures) : null,
      on_complete_export_format: exportFmt !== "none" ? exportFmt : null,
      on_complete_changed_only: changedOnly,
      on_complete_unwrap_json: unwrapJson,
      target_tags: targetTagsText
        .split(",")
        .map((t) => t.trim().toLowerCase())
        .filter(Boolean),
      fanout_mode: fanoutMode,
      on_complete_storage_target_id: storageTargetId !== "none" ? storageTargetId : null,
      on_complete_webhook_url: webhookUrl.trim() || null,
    };
    if (webhookSecret.trim()) {
      payload.on_complete_webhook_secret = webhookSecret.trim();
    }
    if (!editing) {
      payload.source_id = fixedSourceId ?? sourceId;
    }

    setBusy(true);
    try {
      if (editing) {
        await api("PATCH", `/schedules/${editing.id}`, payload);
        toast.done("Schedule updated.");
      } else {
        await api("POST", "/schedules", payload);
        toast.done("Schedule created.");
      }
      onSaved();
      onOpenChange(false);
    } catch (problem) {
      setError(errorText(problem));
    } finally {
      setBusy(false);
    }
  }

  const activeTargets = targets.filter((t) => !t.archived_at);
  const sourceItems = Object.fromEntries(sources.map((s) => [s.id, s.name]));
  const targetItems: Record<string, string> = {
    none: "Server default",
    ...Object.fromEntries(activeTargets.map((t) => [t.id, `${t.name} (${t.bucket})`])),
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-2xl">
        <form onSubmit={submit} className="grid gap-4">
          <DialogHeader>
            <DialogTitle>{editing ? `Edit schedule: ${editing.name}` : "New schedule"}</DialogTitle>
            <DialogDescription>
              Configure timezone-aware cadence, windows, policies, dynamic parameters, and completion sinks.
            </DialogDescription>
          </DialogHeader>

          <div className="grid gap-3 sm:grid-cols-2">
            {!fixedSourceId && !editing && (
              <div className="flex flex-col gap-1.5 sm:col-span-2">
                <Label htmlFor="sched-src">Source</Label>
                <Select items={sourceItems} value={sourceId} onValueChange={(v) => v && setSourceId(v)}>
                  <SelectTrigger id="sched-src">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {sources.map((s) => (
                      <SelectItem key={s.id} value={s.id}>
                        {s.name}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
            )}
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="sched-name">Name</Label>
              <Input
                id="sched-name"
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder="Hourly docs sync"
                required
              />
            </div>
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="sched-kind">Mode</Label>
              <Select
                items={{ cron: "Cron", interval: "Interval (seconds)" }}
                value={kind}
                onValueChange={(v) => v && setKind(v as typeof kind)}
              >
                <SelectTrigger id="sched-kind">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="cron">Cron</SelectItem>
                  <SelectItem value="interval">Interval (seconds)</SelectItem>
                </SelectContent>
              </Select>
            </div>
          </div>

          <div className="grid gap-3 sm:grid-cols-3">
            {kind === "cron" ? (
              <div className="flex flex-col gap-1.5 sm:col-span-2">
                <Label htmlFor="sched-cron">Cron expression (or @hourly/@daily/@weekly)</Label>
                <Input
                  id="sched-cron"
                  value={cronExpr}
                  onChange={(e) => setCronExpr(e.target.value)}
                  placeholder="0 9 * * MON-FRI"
                  required
                />
              </div>
            ) : (
              <div className="flex flex-col gap-1.5 sm:col-span-2">
                <Label htmlFor="sched-interval">Interval seconds (min 60)</Label>
                <Input
                  id="sched-interval"
                  type="number"
                  min={60}
                  value={intervalSec}
                  onChange={(e) => setIntervalSec(e.target.value)}
                  required
                />
              </div>
            )}
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="sched-tz">Timezone (IANA / UTC)</Label>
              <Input
                id="sched-tz"
                value={tzName}
                onChange={(e) => setTzName(e.target.value)}
                placeholder="UTC or America/New_York"
              />
            </div>
          </div>

          <div className="flex items-center justify-between gap-2 rounded-md border border-border px-3 py-2 text-xs">
            <span className="text-muted-foreground">Preview the next 5 trigger timestamps</span>
            <Button type="button" size="sm" variant="outline" onClick={runPreview}>
              Preview next runs
            </Button>
          </div>
          {previewErr && <p className="text-xs text-bad">{previewErr}</p>}
          {preview && (
            <div className="rounded-md bg-muted/40 p-2.5 text-xs">
              <div className="mb-1 font-medium">Next {preview.length} runs</div>
              <ul className="space-y-0.5 mono">
                {preview.map((slot, i) => (
                  <li key={i}>
                    {slot.local_time} <span className="text-muted-foreground">(wake {slot.run_at})</span>
                  </li>
                ))}
              </ul>
            </div>
          )}

          <div className="grid gap-3 sm:grid-cols-3">
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="sched-overlap">Overlap policy</Label>
              <Select
                items={OVERLAP_LABELS}
                value={overlapPolicy}
                onValueChange={(v) => v && setOverlapPolicy(v as JobSchedule["overlap_policy"])}
              >
                <SelectTrigger id="sched-overlap">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {Object.entries(OVERLAP_LABELS).map(([k, lbl]) => (
                    <SelectItem key={k} value={k}>
                      {lbl}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="sched-misfire">Misfire policy</Label>
              <Select
                items={MISFIRE_LABELS}
                value={misfirePolicy}
                onValueChange={(v) => v && setMisfirePolicy(v as JobSchedule["misfire_policy"])}
              >
                <SelectTrigger id="sched-misfire">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {Object.entries(MISFIRE_LABELS).map(([k, lbl]) => (
                    <SelectItem key={k} value={k}>
                      {lbl}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="sched-jitter">Jitter (0–3600s)</Label>
              <Input
                id="sched-jitter"
                type="number"
                min={0}
                max={3600}
                value={jitterSec}
                onChange={(e) => setJitterSec(e.target.value)}
              />
            </div>
          </div>

          <div className="grid gap-3 sm:grid-cols-3">
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="sched-grace">Misfire grace (sec)</Label>
              <Input
                id="sched-grace"
                type="number"
                min={1}
                value={misfireGrace}
                onChange={(e) => setMisfireGrace(e.target.value)}
                placeholder="No limit"
              />
            </div>
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="sched-fail">Auto-pause after N failures</Label>
              <Input
                id="sched-fail"
                type="number"
                min={1}
                value={maxFailures}
                onChange={(e) => setMaxFailures(e.target.value)}
                placeholder="Never"
              />
            </div>
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="sched-max-runs">Max total runs</Label>
              <Input
                id="sched-max-runs"
                type="number"
                min={1}
                value={maxRuns}
                onChange={(e) => setMaxRuns(e.target.value)}
                placeholder="Unlimited"
              />
            </div>
          </div>

          <div className="grid gap-3 sm:grid-cols-3">
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="sched-qstart">Quiet start (HH:MM)</Label>
              <Input
                id="sched-qstart"
                value={quietStart}
                onChange={(e) => setQuietStart(e.target.value)}
                placeholder="22:00"
              />
            </div>
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="sched-qend">Quiet end (HH:MM)</Label>
              <Input
                id="sched-qend"
                value={quietEnd}
                onChange={(e) => setQuietEnd(e.target.value)}
                placeholder="06:00"
              />
            </div>
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="sched-qpol">Quiet policy</Label>
              <Select
                items={QUIET_LABELS}
                value={quietPolicy}
                onValueChange={(v) => v && setQuietPolicy(v as JobSchedule["quiet_window_policy"])}
              >
                <SelectTrigger id="sched-qpol">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {Object.entries(QUIET_LABELS).map(([k, lbl]) => (
                    <SelectItem key={k} value={k}>
                      {lbl}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
          </div>

          <div className="grid gap-3 sm:grid-cols-2">
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="sched-starts">Active from (optional)</Label>
              <Input
                id="sched-starts"
                type="datetime-local"
                value={startsAt}
                onChange={(e) => setStartsAt(e.target.value)}
              />
            </div>
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="sched-ends">Active until (optional)</Label>
              <Input
                id="sched-ends"
                type="datetime-local"
                value={endsAt}
                onChange={(e) => setEndsAt(e.target.value)}
              />
            </div>
          </div>

          <div className="flex flex-col gap-1.5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <Label htmlFor="sched-urls">
                URLs (one per line; supports {"{{local_date}}"}, {"{{scheduled_for}}"}, {"{{run_number}}"})
              </Label>
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => setImportingSeeds(true)}
              >
                <Rss className="size-3.5" /> Import sitemap / RSS
              </Button>
            </div>
            <Textarea
              id="sched-urls"
              value={urlsText}
              onChange={(e) => setUrlsText(e.target.value)}
              placeholder="https://example.com/docs"
              className="min-h-20 font-mono text-xs"
              required
            />
          </div>

          <div className="flex flex-col gap-1.5">
            <Label htmlFor="sched-params">
              Parameters JSON (supports {"{{previous_run_at}}"}, {"{{local_date}}"}, {"{{run_number}}"})
            </Label>
            <Textarea
              id="sched-params"
              value={paramsText}
              onChange={(e) => setParamsText(e.target.value)}
              className="min-h-16 font-mono text-xs"
            />
          </div>

          <div className="grid gap-3 sm:grid-cols-2">
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="sched-export">Auto-export on finish</Label>
              <Select
                items={{ none: "Off", jsonl: "JSONL", zip: "ZIP", csv: "CSV" }}
                value={exportFmt}
                onValueChange={(v) => v && setExportFmt(v)}
              >
                <SelectTrigger id="sched-export">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="none">Off</SelectItem>
                  <SelectItem value="jsonl">JSONL</SelectItem>
                  <SelectItem value="zip">ZIP</SelectItem>
                  <SelectItem value="csv">CSV</SelectItem>
                </SelectContent>
              </Select>
            </div>
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="sched-target">Export storage target</Label>
              <Select
                items={targetItems}
                value={storageTargetId}
                onValueChange={(v) => v && setStorageTargetId(v)}
              >
                <SelectTrigger id="sched-target">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="none">Server default</SelectItem>
                  {activeTargets.map((t) => (
                    <SelectItem key={t.id} value={t.id}>
                      {t.name} ({t.bucket})
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="sched-tags">Target device tags (optional)</Label>
              <Input
                id="sched-tags"
                placeholder="us-east, eu-west"
                value={targetTagsText}
                onChange={(e) => setTargetTagsText(e.target.value)}
                className="font-mono text-xs"
              />
            </div>
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="sched-fanout">Regional routing</Label>
              <Select
                items={{ any_one: "Any matching node", per_tag: "Per tag fan-out" }}
                value={fanoutMode}
                onValueChange={(v) => setFanoutMode((v as "any_one" | "per_tag") || "any_one")}
              >
                <SelectTrigger id="sched-fanout">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="any_one">Any matching node</SelectItem>
                  <SelectItem value="per_tag">Per tag fan-out</SelectItem>
                </SelectContent>
              </Select>
            </div>
          </div>
          {exportFmt !== "none" && (
            <div className="flex flex-wrap gap-4 text-xs">
              <label className="flex items-center gap-1.5">
                <Checkbox checked={changedOnly} onCheckedChange={(v) => setChangedOnly(Boolean(v))} />
                <span>Export changed pages only</span>
              </label>
              <label className="flex items-center gap-1.5">
                <Checkbox checked={unwrapJson} onCheckedChange={(v) => setUnwrapJson(Boolean(v))} />
                <span>Unwrap JSON items into rows</span>
              </label>
            </div>
          )}
          <div className="grid gap-3 sm:grid-cols-2">
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="sched-webhook">Completion webhook URL (optional)</Label>
              <Input
                id="sched-webhook"
                value={webhookUrl}
                onChange={(e) => setWebhookUrl(e.target.value)}
                placeholder="https://api.example.com/ingest"
              />
            </div>
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="sched-wh-secret">
                Webhook signing secret {editing?.has_webhook_secret ? "(leave blank to keep)" : "(optional)"}
              </Label>
              <Input
                id="sched-wh-secret"
                type="password"
                value={webhookSecret}
                onChange={(e) => setWebhookSecret(e.target.value)}
                placeholder="HMAC SHA-256 secret"
              />
            </div>
          </div>

          {error && (
            <p role="alert" className="text-sm text-bad">
              {error}
            </p>
          )}
          <DialogFooter>
            <Button type="submit" disabled={busy}>
              {editing ? "Save changes" : "Create schedule"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
      <SeedImporterDialog
        open={importingSeeds}
        onOpenChange={setImportingSeeds}
        defaultFeedUrl={
          sources.find((s) => s.id === sourceId)?.base_url
            ? `${sources.find((s) => s.id === sourceId)!.base_url.replace(/\/$/, "")}/sitemap.xml`
            : ""
        }
        onImport={(urls) => setUrlsText((prev) => mergeUrlLines(prev, urls))}
      />
    </Dialog>
  );
}

export function ScheduleRunsDialog({
  schedule,
  onOpenChange,
}: {
  schedule: JobSchedule | null;
  onOpenChange: (open: boolean) => void;
}) {
  const { data, error, loading, reload } = useQuery(
    schedule ? `schedule-runs:${schedule.id}` : "schedule-runs:none",
    async () => {
      if (!schedule) return { runs: [] as ScheduleRun[] };
      return api<{ runs: ScheduleRun[] }>("GET", `/schedules/${schedule.id}/runs?limit=50`);
    },
  );

  return (
    <Dialog open={Boolean(schedule)} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[85vh] overflow-y-auto sm:max-w-3xl">
        <DialogHeader>
          <DialogTitle>Schedule history: {schedule?.name}</DialogTitle>
          <DialogDescription>
            Recent scheduled slots, skips, drift latency, and linked jobs.
          </DialogDescription>
        </DialogHeader>
        {error && !data && <ErrorState error={error} retry={reload} />}
        {loading && !data && <LoadingRows />}
        {data && data.runs.length === 0 && (
          <p className="text-sm text-muted-foreground">No executions or skips recorded yet.</p>
        )}
        {data && data.runs.length > 0 && (
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Slot</TableHead>
                <TableHead>Trigger</TableHead>
                <TableHead>Outcome</TableHead>
                <TableHead>Drift</TableHead>
                <TableHead>Detail / Job</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {data.runs.map((r) => (
                <TableRow key={r.id}>
                  <TableCell className="text-xs">
                    <Ago value={r.scheduled_for} />
                  </TableCell>
                  <TableCell className="text-xs">{r.trigger_kind}</TableCell>
                  <TableCell>
                    <StatusBadge value={r.outcome} />
                  </TableCell>
                  <TableCell className="text-xs tabular-nums">
                    {r.drift_ms != null ? `${r.drift_ms} ms` : "—"}
                  </TableCell>
                  <TableCell className="text-xs">
                    {r.job_id ? (
                      <Link to={`/jobs/${r.job_id}`} className="mono underline underline-offset-4">
                        {r.job_id.slice(0, 8)}
                      </Link>
                    ) : (
                      <span className="text-muted-foreground">{r.skip_reason || r.error || "—"}</span>
                    )}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        )}
      </DialogContent>
    </Dialog>
  );
}
