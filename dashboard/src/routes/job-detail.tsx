import { useEffect, useMemo, useRef, useState } from "react";
import { Link, useNavigate, useParams } from "react-router";
import { download, downloadBlob, toCsv } from "@/lib/download";
import { AlertTriangle, ArrowLeft, Download, Eye, GitCompareArrows, Pause, Pencil, Play, Plus, RotateCcw, Square, Trash2, UploadCloud } from "lucide-react";
import { Ago, Confirm, WriteButton, useAction } from "@/components/app/helpers";
import { ErrorState, Figure, LoadingRows, PageHeader, Section } from "@/components/app/page";
import { ParamsForm } from "@/components/app/params-form";
import {
  ChangeBadge,
  ChangeFilterBar,
  PageDiffDialog,
  PagePreviewDialog,
  changeQuerySuffix,
  downloadPageContent,
  filterPagesByChange,
  loadPageDiff,
  loadPagePreview,
  type ChangeFilter,
  type PageDiffState,
  type PagePreviewState,
} from "@/components/app/page-preview";
import { StatusBadge } from "@/components/app/status";
import { CountBar, PaceRibbon } from "@/components/app/visuals";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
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
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Textarea } from "@/components/ui/textarea";
import {
  api,
  ApiError,
  errorText,
  fetchBinary,
  fieldProblems,
  type Attempt,
  type Bundle,
  type Device,
  type DiscoveredLink,
  type ExportRecord,
  type HostState,
  type Job,
  type JobDetail as JobDetailData,
  type PageRecord,
  type PurgeRecord,
  type Source,
  type Target,
} from "@/lib/api";
import { meaningOf } from "@/lib/meanings";
import { isType, useQuery } from "@/lib/query";
import { toast } from "@/lib/toast";
import { absolute, attemptMs, bytes, duration, hostOf, plural, shortHash, words } from "@/lib/utils";

type Pane = "targets" | "attempts" | "pages" | "discovered";
type TargetFilter = "all" | "pending" | "running" | "succeeded" | "failed" | "blocked" | "ignored";

const ENDED = ["completed", "partially_completed", "aborted"];

export function JobDetail() {
  const { id = "" } = useParams();
  const navigate = useNavigate();
  const [pane, setPane] = useState<Pane>("targets");
  const [aborting, setAborting] = useState(false);
  const [adding, setAdding] = useState(false);
  const [renaming, setRenaming] = useState(false);
  const { busy, run } = useAction();

  const { data, error, loading, reload } = useQuery(
    `job:${id}`,
    async () => {
      const [job, jobs, devices, hosts] = await Promise.all([
        api<JobDetailData>("GET", `/jobs/${id}`),
        api<{ jobs: Job[] }>("GET", "/jobs"),
        api<{ devices: Device[] }>("GET", "/devices"),
        api<{ entries: HostState[] }>("GET", "/rate-state"),
      ]);
      return {
        job,
        followUp: jobs.jobs.find((j) => j.parent_job_id === job.id) ?? null,
        devices: devices.devices,
        hosts: hosts.entries,
      };
    },
    { on: isType("job", "device", "source"), every: 30_000 },
  );

  const back = (
    <Link to="/jobs" className="mb-2 inline-flex items-center gap-1 text-sm text-muted-foreground hover:text-foreground">
      <ArrowLeft className="size-3.5" /> Jobs
    </Link>
  );

  if (error && !data) {
    const missing = error instanceof ApiError && error.status === 404;
    return (
      <>
        <PageHeader title={missing ? "No such job" : "Job"} back={back} />
        {missing ? <p className="text-sm text-muted-foreground">The address may be wrong.</p> : <ErrorState error={error} retry={reload} />}
      </>
    );
  }
  if (loading || !data) {
    return (
      <>
        <PageHeader title="Job" back={back} />
        <LoadingRows />
      </>
    );
  }

  const { job, followUp, devices, hosts } = data;
  const act = (path: string, done: string) => async () => {
    await run(() => api("POST", `/jobs/${job.id}/${path}`), done);
    void reload();
  };
  const pending = (job.counts.pending ?? 0) + (job.counts.running ?? 0);
  const failed = job.counts.failed ?? 0;
  const blocked = job.counts.blocked ?? 0;
  const usable = devices.filter((d) => d.status === "paired" && d.online && !d.paused && d.sandbox_status === "ok");
  const hostsInJob = new Set(job.targets.filter((t) => t.status === "pending" || t.status === "running").map((t) => hostOf(t.url)));
  const waitingOn = hosts.filter((h) => hostsInJob.has(h.host));
  const stalled = (job.status === "queued" || job.status === "running") && pending > 0 && usable.length === 0;
  const live = ["queued", "running"].includes(job.status);
  const hasUnresolvedError = job.status !== "completed" && (failed > 0 || blocked > 0);
  const discoveredCount = job.discovered_count ?? job.discovered_links?.length ?? 0;

  return (
    <>
      <PageHeader
        back={back}
        title={
          <span className="flex flex-wrap items-center gap-2.5">
            <span>{job.name?.trim() || job.source_name}</span>
            <StatusBadge value={job.status} />
            {job.parent_job_id && (
              <Badge variant="secondary" className="gap-1 font-normal">
                <span>Follow-up</span>
                <Link to={`/jobs/${job.parent_job_id}`} className="mono underline underline-offset-2">
                  ← #{job.parent_job_id.slice(0, 8)}
                </Link>
              </Badge>
            )}
            <Button
              type="button"
              variant="ghost"
              size="icon-xs"
              aria-label="Rename job"
              title="Rename job"
              onClick={() => setRenaming(true)}
            >
              <Pencil className="size-3.5" />
            </Button>
          </span>
        }
        description={
          <>
            <Link to={`/sources/${job.source_id}`} className="font-medium text-foreground underline-offset-4 hover:underline">
              {job.source_name}
            </Link>
            <span className="mono ml-2 text-xs">#{job.id.slice(0, 8)}</span>
            {" · "}
            Created <Ago value={job.created_at} />
            {job.started_at && (
              <>
                , started <Ago value={job.started_at} />
              </>
            )}
            {job.finished_at && (
              <>
                , ended <Ago value={job.finished_at} />
              </>
            )}
            {followUp && (
              <span className="ml-2 text-xs">
                · child follow-up:{" "}
                <Link to={`/jobs/${followUp.id}`} className="underline underline-offset-4">
                  {followUp.name?.trim() || `#${followUp.id.slice(0, 8)}`} ({words(followUp.status)})
                </Link>
              </span>
            )}
            {(job.target_tags?.length ?? 0) > 0 && (
              <span className="ml-2 inline-flex items-center gap-1 text-xs">
                · tags ({job.fanout_mode ?? "any_one"}):{" "}
                {job.target_tags!.map((tag) => (
                  <span key={tag} className="rounded bg-muted px-1.5 py-0.5 font-mono">
                    {tag}
                  </span>
                ))}
              </span>
            )}
            {job.on_complete_export_format && (
              <span className="ml-2 text-xs">
                · on complete: {job.on_complete_export_format.toUpperCase()}
                {job.on_complete_changed_only ? " (changed only)" : ""}
                {job.on_complete_unwrap_json ? " (unwrapped)" : ""}
              </span>
            )}
          </>
        }
        actions={
          <>
            {job.status === "prepared" && (
              <WriteButton disabled={busy} onClick={act("start", "Job started.")}>
                <Play /> Start
              </WriteButton>
            )}
            {live && (
              <WriteButton variant="outline" disabled={busy} onClick={act("pause", "Job paused.")}>
                <Pause /> Pause
              </WriteButton>
            )}
            {job.status === "paused" && (
              <WriteButton disabled={busy} onClick={act("resume", "Job resumed.")}>
                <Play /> Resume
              </WriteButton>
            )}
            {!ENDED.includes(job.status) && (
              <WriteButton variant="outline" onClick={() => setAborting(true)}>
                <Square /> Abort
              </WriteButton>
            )}
          </>
        }
      />

      <div className="mb-6 flex flex-col gap-3">
        {job.last_error && hasUnresolvedError && (
          <Alert variant="bad">
            <AlertTriangle />
            <AlertTitle>{words(job.last_error)}</AlertTitle>
            <AlertDescription>{meaningOf(job.last_error) ?? "The last attempt ended with this error."}</AlertDescription>
          </Alert>
        )}
        {stalled && (
          <Alert variant="warn">
            <AlertTriangle />
            <AlertTitle>No device can take these pages right now</AlertTitle>
            <AlertDescription>
              None is online, unpaused and past its sandbox check. The job waits.{" "}
              <Link to="/devices" className="underline underline-offset-4">
                See devices
              </Link>
            </AlertDescription>
          </Alert>
        )}
        {waitingOn.length > 0 && (
          <Alert variant="warn">
            <AlertTriangle />
            <AlertTitle>
              Waiting on {waitingOn.map((h) => h.host).join(", ")}
            </AlertTitle>
            <AlertDescription>
              {waitingOn.some((h) => h.state === "blocked")
                ? "The site keeps refusing a device, so those pages wait until the block ends or you lift it."
                : "The site asked a device to slow down, so those pages wait out the pause."}{" "}
              <Link to="/hosts" className="underline underline-offset-4">
                See hosts
              </Link>
            </AlertDescription>
          </Alert>
        )}
        {job.status === "partially_completed" && (
          <Alert variant="warn">
            <AlertTriangle />
            <AlertTitle>
              {failed > 0 && blocked > 0
                ? `${plural(failed, "page")} failed, ${blocked.toLocaleString()} blocked`
                : blocked > 0
                  ? `${plural(blocked, "page")} blocked`
                  : `${plural(failed, "page")} failed`}
            </AlertTitle>
            <AlertDescription>
              Nothing retries by itself, because every retry is another request to the site. Below, retry
              them, ignore them, or move them to a new job.
            </AlertDescription>
          </Alert>
        )}
        {job.status === "paused" && (
          <Alert>
            <AlertTitle>Paused</AlertTitle>
            <AlertDescription>The page a device is fetching finishes. No new pages are handed out until you resume.</AlertDescription>
          </Alert>
        )}
      </div>

      <div className="mb-8 grid gap-8 sm:grid-cols-[1fr_auto]">
        <CountBar counts={job.counts} />
        <div className="flex gap-8">
          <Figure value={job.total_pages.toLocaleString()} label="pages fetched" />
          <Figure value={job.attempts.length.toLocaleString()} label="requests made" hint={job.attempts.length >= 500 ? "newest 500" : undefined} />
        </div>
      </div>

      {job.parameters && Object.keys(job.parameters).length > 0 && (
        <Section title="Run parameters">
          <pre className="mono overflow-x-auto rounded-md bg-muted px-3 py-2 text-xs">
            {JSON.stringify(job.parameters, null, 2)}
          </pre>
        </Section>
      )}

      {job.attempts.length > 0 && (
        <Section
          title="Pace"
          description="Each tick is one request, at the moment it started. The gaps are the wait the server enforced between requests."
        >
          <PaceRibbon attempts={job.attempts} live={live} />
        </Section>
      )}

      <Section
        actions={
          <Tabs value={pane} onValueChange={(v) => setPane(v as Pane)}>
            <TabsList>
              <TabsTrigger value="targets">Pages {job.targets.length.toLocaleString()}</TabsTrigger>
              <TabsTrigger value="attempts">Requests {job.attempts.length.toLocaleString()}</TabsTrigger>
              <TabsTrigger value="pages">Fetched {job.total_pages.toLocaleString()}</TabsTrigger>
              <TabsTrigger value="discovered">Discovered {discoveredCount.toLocaleString()}</TabsTrigger>
            </TabsList>
          </Tabs>
        }
      >
        {pane === "targets" && (
          <Targets job={job} onAdd={() => setAdding(true)} onChanged={reload} onSplit={(next) => navigate(`/jobs/${next}`)} />
        )}
        {pane === "attempts" && <Attempts attempts={job.attempts} />}
        {pane === "pages" && <Pages jobId={job.id} />}
        {pane === "discovered" && (
          <DiscoveredLinks
            job={job}
            followUp={followUp}
            onCreated={(nextId) => navigate(`/jobs/${nextId}`)}
          />
        )}
      </Section>

      <Confirm
        open={aborting}
        onOpenChange={setAborting}
        title="Abort this job?"
        confirm="Abort job"
        destructive
        onConfirm={async () => {
          await act("abort", "Job aborted.")();
        }}
      >
        Pages that have not been fetched are dropped, and a request in flight is stopped where it can
        be. Pages already fetched stay.
      </Confirm>
      <AddPages jobId={job.id} open={adding} onOpenChange={setAdding} onAdded={reload} />
      <RenameJobDialog job={job} open={renaming} onOpenChange={setRenaming} onSaved={reload} />
    </>
  );
}

function Targets({
  job,
  onAdd,
  onChanged,
  onSplit,
}: {
  job: JobDetailData;
  onAdd: () => void;
  onChanged: () => void;
  onSplit: (jobId: string) => void;
}) {
  const [filter, setFilter] = useState<TargetFilter>("all");
  const [viewMode, setViewMode] = useState<"list" | "matrix">("list");
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const [ignoring, setIgnoring] = useState(false);
  const { busy, run } = useAction();

  const hasTaggedTargets = useMemo(() => job.targets.some((t) => Boolean(t.required_tag)), [job.targets]);
  const matrixData = useMemo(() => {
    const tags = [...new Set(job.targets.map((t) => t.required_tag || "").filter(Boolean))].sort();
    const urls = [...new Set(job.targets.map((t) => t.url))];
    const cell = new Map<string, Target>();
    for (const t of job.targets) {
      cell.set(`${t.url}\0${t.required_tag || ""}`, t);
    }
    return { tags, urls, cell };
  }, [job.targets]);

  const shown = useMemo(
    () => (filter === "all" ? job.targets : job.targets.filter((t) => t.status === filter)),
    [job.targets, filter],
  );
  const visibleTargets = shown.slice(0, 500);
  const selectableVisible = visibleTargets.filter((t) => ["failed", "blocked"].includes(t.status));
  const allSelectablePicked =
    selectableVisible.length > 0 && selectableVisible.every((t) => picked.has(t.id));
  const retryable = [...picked].filter((id) => ["failed", "blocked"].includes(job.targets.find((t) => t.id === id)?.status ?? ""));
  const failed = job.counts.failed ?? 0;
  const blocked = job.counts.blocked ?? 0;
  const canAdd = job.status !== "aborted";
  const FILTERS: TargetFilter[] = ["all", "pending", "running", "succeeded", "failed", "blocked", "ignored"];

  const toggle = (id: string, on: boolean) =>
    setPicked((prev) => {
      const next = new Set(prev);
      if (on) next.add(id);
      else next.delete(id);
      return next;
    });
  const clear = () => setPicked(new Set());

  async function retry(ids: string[] | null) {
    const result = await run(
      () => api("POST", `/jobs/${job.id}/retry-failed`, { target_ids: ids }),
      ids ? `Retrying ${plural(ids.length, "page")}.` : "Retrying every failed page.",
    );
    if (result !== undefined) {
      clear();
      onChanged();
    }
  }

  return (
    <>
      <div className="mb-3 flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap gap-1.5">
          {FILTERS.filter((f) => f === "all" || (job.counts[f] ?? 0) > 0).map((f) => (
            <Button key={f} size="sm" variant={filter === f ? "secondary" : "ghost"} onClick={() => setFilter(f)}>
              {f === "all" ? "All" : words(f)} {f === "all" ? job.targets.length : job.counts[f]}
            </Button>
          ))}
        </div>
        <div className="flex items-center gap-2">
          {hasTaggedTargets && (
            <Button
              size="sm"
              variant={viewMode === "matrix" ? "secondary" : "outline"}
              onClick={() => setViewMode((m) => (m === "list" ? "matrix" : "list"))}
            >
              {viewMode === "matrix" ? "List view" : "Regional matrix"}
            </Button>
          )}
          {canAdd && (
            <WriteButton variant="outline" size="sm" onClick={onAdd}>
              <Plus /> Add pages
            </WriteButton>
          )}
        </div>
      </div>

      {(failed > 0 || blocked > 0 || picked.size > 0) && job.status !== "aborted" && job.status !== "prepared" && (
        <div className="mb-3 flex flex-wrap items-center gap-2 rounded-lg bg-muted px-3 py-2 text-sm">
          <span className="mr-2">
            {picked.size > 0
              ? `${picked.size} selected`
              : failed > 0 && blocked > 0
                ? `${plural(failed, "page")} failed, ${blocked.toLocaleString()} blocked`
                : blocked > 0
                  ? `${plural(blocked, "page")} blocked`
                  : `${plural(failed, "page")} failed`}
          </span>
          {picked.size === 0 && failed > 0 && (
            <WriteButton size="sm" variant="outline" disabled={busy} onClick={() => retry(null)}>
              <RotateCcw /> Retry all failed
            </WriteButton>
          )}
          {retryable.length > 0 && (
            <>
              <WriteButton size="sm" variant="outline" disabled={busy} onClick={() => retry(retryable)}>
                <RotateCcw /> Retry selected
              </WriteButton>
              <WriteButton size="sm" variant="outline" disabled={busy} onClick={() => setIgnoring(true)}>
                Ignore selected
              </WriteButton>
              <WriteButton
                size="sm"
                variant="outline"
                disabled={busy}
                onClick={async () => {
                  const next = await run(
                    () => api<{ id: string }>("POST", `/jobs/${job.id}/split-failed`, { target_ids: retryable }),
                    "Moved them to a new job.",
                  );
                  clear();
                  onChanged();
                  if (next) onSplit(next.id);
                }}
              >
                Move to a new job
              </WriteButton>
            </>
          )}
          {picked.size > 0 && (
            <Button size="sm" variant="ghost" onClick={clear}>
              Clear
            </Button>
          )}
        </div>
      )}

      {viewMode === "matrix" && hasTaggedTargets ? (
        <>
          <div className="overflow-x-auto rounded-md border">
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>URL</TableHead>
                  {matrixData.tags.map((tag) => (
                    <TableHead key={tag} className="font-mono text-xs">
                      {tag}
                    </TableHead>
                  ))}
                </TableRow>
              </TableHeader>
              <TableBody>
                {matrixData.urls.slice(0, 200).map((url) => (
                  <TableRow key={url}>
                    <TableCell className="max-w-sm truncate font-mono text-xs" title={url}>
                      {url}
                    </TableCell>
                    {matrixData.tags.map((tag) => {
                      const cell = matrixData.cell.get(`${url}\0${tag}`);
                      return (
                        <TableCell key={tag}>
                          {cell ? <StatusBadge value={cell.status} /> : <span className="text-muted-foreground">—</span>}
                        </TableCell>
                      );
                    })}
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </div>
          {matrixData.urls.length > 200 && (
            <p className="mt-2 text-xs text-muted-foreground">
              Showing the first 200 of {matrixData.urls.length.toLocaleString()} URLs in matrix view.
            </p>
          )}
        </>
      ) : shown.length === 0 ? (
        <p className="text-sm text-muted-foreground">No pages in this view.</p>
      ) : (
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead className="w-8">
                {selectableVisible.length > 0 && (
                  <Checkbox
                    aria-label="Select all failed or blocked pages"
                    checked={allSelectablePicked}
                    onCheckedChange={(on) => {
                      setPicked((prev) => {
                        const next = new Set(prev);
                        for (const item of selectableVisible) {
                          if (on) next.add(item.id);
                          else next.delete(item.id);
                        }
                        return next;
                      });
                    }}
                  />
                )}
              </TableHead>
              <TableHead>Page</TableHead>
              <TableHead>Status</TableHead>
              <TableHead className="text-right">Requests</TableHead>
              <TableHead>Changed</TableHead>
              <TableHead className="w-10" />
            </TableRow>
          </TableHeader>
          <TableBody>
            {visibleTargets.map((t: Target) => {
              const selectable = ["failed", "blocked"].includes(t.status);
              return (
                <TableRow key={t.id}>
                  <TableCell>
                    {selectable && (
                      <Checkbox
                        aria-label={`Select ${t.url}`}
                        checked={picked.has(t.id)}
                        onCheckedChange={(on) => toggle(t.id, Boolean(on))}
                      />
                    )}
                  </TableCell>
                  <TableCell className="max-w-md">
                    <span className="block truncate" title={t.url}>
                      {t.url}
                    </span>
                    <div className="flex flex-wrap items-center gap-1.5">
                      {t.required_tag && (
                        <span className="rounded bg-muted px-1.5 py-0.5 font-mono text-[11px]">
                          {t.required_tag}
                        </span>
                      )}
                      {t.origin === "parsed" && (
                        <span className="text-xs text-muted-foreground">extracted link</span>
                      )}
                    </div>
                  </TableCell>
                  <TableCell>
                    <StatusBadge value={t.status} />
                  </TableCell>
                  <TableCell className="text-right tabular-nums">{t.attempts_made}</TableCell>
                  <TableCell>
                    <Ago value={t.updated_at} />
                  </TableCell>
                  <TableCell>
                    {t.status === "pending" && t.attempts_made === 0 && (
                      <WriteButton
                        variant="ghost"
                        size="icon-sm"
                        aria-label={`Remove ${t.url}`}
                        disabled={busy}
                        onClick={async () => {
                          await run(() => api("DELETE", `/jobs/${job.id}/targets/${t.id}`), "Removed.");
                          onChanged();
                        }}
                      >
                        <Trash2 />
                      </WriteButton>
                    )}
                  </TableCell>
                </TableRow>
              );
            })}
          </TableBody>
        </Table>
      )}
      {shown.length > 500 && (
        <p className="mt-2 text-xs text-muted-foreground">Showing the first 500 of {shown.length.toLocaleString()}.</p>
      )}

      <Confirm
        open={ignoring}
        onOpenChange={setIgnoring}
        title={`Ignore ${plural(retryable.length, "page")}?`}
        confirm="Ignore them"
        onConfirm={async () => {
          await run(() => api("POST", `/jobs/${job.id}/ignore-failed`, { target_ids: retryable }), "Ignored.");
          clear();
          onChanged();
        }}
      >
        They stop counting as failures, and the job can finish. They are kept in the list as ignored.
      </Confirm>
    </>
  );
}

function Attempts({ attempts }: { attempts: Attempt[] }) {
  const [limit, setLimit] = useState(100);
  const [logAttempt, setLogAttempt] = useState<Attempt | null>(null);
  if (attempts.length === 0) return <p className="text-sm text-muted-foreground">No requests yet.</p>;
  return (
    <>
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>Started</TableHead>
            <TableHead>Page</TableHead>
            <TableHead>Device</TableHead>
            <TableHead>Result</TableHead>
            <TableHead className="text-right">Time</TableHead>
            <TableHead className="text-right">Received</TableHead>
            <TableHead className="w-20 text-right">Logs</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {attempts.slice(0, limit).map((a) => (
            <TableRow key={a.id}>
              <TableCell>
                <Ago value={a.started_at} />
              </TableCell>
              <TableCell className="max-w-72">
                <span className="block truncate" title={a.url}>
                  {a.url}
                </span>
                {a.number > 1 && <span className="text-xs text-muted-foreground">attempt {a.number}</span>}
              </TableCell>
              <TableCell>{a.device_name}</TableCell>
              <TableCell className="max-w-72 whitespace-normal">
                <span className="flex flex-wrap items-center gap-1.5">
                  <StatusBadge value={a.status} />
                  {a.http_status != null && <span className="tabular-nums">HTTP {a.http_status}</span>}
                </span>
                {a.error && (
                  <span className="mt-0.5 block text-xs text-muted-foreground">
                    {meaningOf(a.error) ?? words(a.error)}
                  </span>
                )}
                {(a.sandbox_killed_by_limit || (a.sandbox_exit_code != null && a.sandbox_exit_code !== 0)) && (
                  <span className="mt-0.5 block text-xs text-warn">
                    {a.sandbox_killed_by_limit ? `limit: ${a.sandbox_killed_by_limit}` : null}
                    {a.sandbox_killed_by_limit && a.sandbox_exit_code != null && a.sandbox_exit_code !== 0 ? " · " : null}
                    {a.sandbox_exit_code != null && a.sandbox_exit_code !== 0 ? `exit ${a.sandbox_exit_code}` : null}
                  </span>
                )}
              </TableCell>
              <TableCell className="text-right tabular-nums">{duration(attemptMs(a))}</TableCell>
              <TableCell className="text-right tabular-nums">{bytes(a.bytes_in)}</TableCell>
              <TableCell className="text-right">
                <Button
                  type="button"
                  variant="ghost"
                  size="xs"
                  disabled={!a.logs?.length}
                  onClick={() => setLogAttempt(a)}
                >
                  {a.logs?.length ? `${a.logs.length} lines` : "—"}
                </Button>
              </TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
      {attempts.length > limit && (
        <Button variant="ghost" size="sm" className="mt-2" onClick={() => setLimit((n) => n + 200)}>
          Show more
        </Button>
      )}
      <Dialog open={logAttempt !== null} onOpenChange={(open) => !open && setLogAttempt(null)}>
        <DialogContent className="sm:max-w-2xl">
          <DialogHeader>
            <DialogTitle>Script logs</DialogTitle>
            <DialogDescription className="truncate text-xs">
              {logAttempt?.url} ({logAttempt?.device_name})
            </DialogDescription>
          </DialogHeader>
          <pre className="max-h-[55vh] overflow-auto rounded-md border bg-muted/40 p-3 font-mono text-xs whitespace-pre-wrap">
            {(logAttempt?.logs ?? []).join("\n") || "No logs recorded."}
          </pre>
          <DialogFooter>
            <Button onClick={() => setLogAttempt(null)}>Close</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}

function exportPages(jobId: string, pages: PageRecord[], format: "csv" | "json") {
  const name = `vahak-job-${jobId.slice(0, 8)}-pages`;
  if (format === "json") return download(`${name}.json`, JSON.stringify(pages, null, 2), "application/json");
  const columns = ["url", "final_url", "http_status", "error", "size_bytes", "content_hash", "fetched_at"] as const;
  download(`${name}.csv`, toCsv([...columns], pages.map((p) => columns.map((c) => p[c]))), "text/csv");
}

function Pages({ jobId }: { jobId: string }) {
  const { busy, run } = useAction();
  const [changeFilter, setChangeFilter] = useState<ChangeFilter>("all");
  const [preview, setPreview] = useState<PagePreviewState | null>(null);
  const [diff, setDiff] = useState<PageDiffState | null>(null);
  const [loadingPageId, setLoadingPageId] = useState<string | null>(null);
  const [purging, setPurging] = useState(false);
  const [purgeIncludeOffloaded, setPurgeIncludeOffloaded] = useState(false);
  const [purgeForce, setPurgeForce] = useState(false);
  const [changedOnly, setChangedOnly] = useState(false);
  const [unwrapJson, setUnwrapJson] = useState(false);

  const { data, error, loading, reload } = useQuery(
    `pages:${jobId}:${changeFilter}`,
    () => api<{ pages: PageRecord[] }>("GET", `/pages?job_id=${jobId}${changeQuerySuffix(changeFilter)}`),
    { on: (c) => c.type === "job" && c.id === jobId },
  );
  const rawPages = data?.pages;
  const pages = useMemo(
    () => filterPagesByChange(rawPages ?? [], changeFilter),
    [rawPages, changeFilter],
  );
  if (error && !data) return <ErrorState error={error} retry={reload} />;
  if (loading && !data) return <LoadingRows rows={3} />;

  async function viewPage(p: PageRecord) {
    setLoadingPageId(p.id);
    try {
      setPreview(await loadPagePreview(p));
    } catch (problem) {
      toast.fail(errorText(problem));
    } finally {
      setLoadingPageId(null);
    }
  }

  async function diffPage(p: PageRecord) {
    setLoadingPageId(p.id);
    try {
      setDiff(await loadPageDiff(p));
    } catch (problem) {
      toast.fail(errorText(problem));
    } finally {
      setLoadingPageId(null);
    }
  }

  async function downloadPage(p: PageRecord) {
    setLoadingPageId(p.id);
    try {
      await downloadPageContent(p);
    } catch (problem) {
      toast.fail(errorText(problem));
    } finally {
      setLoadingPageId(null);
    }
  }

  async function exportArchive(fmt: "zip" | "jsonl" | "csv") {
    const exp = await run(
      () =>
        api<ExportRecord>("POST", "/exports", {
          job_id: jobId,
          format: fmt,
          changed_only: changedOnly,
          unwrap_json: unwrapJson,
        }),
      `Built ${fmt.toUpperCase()} export.`,
    );
    if (exp && exp.status === "ready") {
      try {
        const { blob, filename } = await fetchBinary(`/exports/${exp.id}/download`);
        downloadBlob(filename ?? `job-${jobId.slice(0, 8)}.${fmt}`, blob);
      } catch (problem) {
        toast.fail(errorText(problem));
      }
    }
  }

  return (
    <>
      <div className="mb-3 flex flex-wrap items-start justify-between gap-3">
        <div className="space-y-2">
          <p className="max-w-prose text-sm text-muted-foreground">
            Metadata lives on the server while bytes stay on the Vahan (for live Data Relay) or offload to S3 / server storage.
          </p>
          <ChangeFilterBar filter={changeFilter} onChange={setChangeFilter} />
        </div>
        {(pages.length > 0 || changeFilter !== "all") && (
          <div className="flex flex-wrap gap-2">
            <WriteButton
              variant="outline"
              size="sm"
              disabled={busy}
              onClick={async () => {
                const res = await run(
                  () => api<{ commands_queued: number }>("POST", `/jobs/${jobId}/push-pages`, { delete_after: false }),
                  "Requested offload push from devices.",
                );
                if (res && res.commands_queued === 0) toast.done("All device pages are already offloaded.");
              }}
            >
              <UploadCloud /> Push to storage
            </WriteButton>
            <label className="flex items-center gap-1.5 text-xs text-muted-foreground">
              <Checkbox checked={changedOnly} onCheckedChange={(v) => setChangedOnly(Boolean(v))} />
              <span>Changed only</span>
            </label>
            <label className="flex items-center gap-1.5 text-xs text-muted-foreground">
              <Checkbox checked={unwrapJson} onCheckedChange={(v) => setUnwrapJson(Boolean(v))} />
              <span>Unwrap JSON</span>
            </label>
            <WriteButton variant="outline" size="sm" disabled={busy} onClick={() => exportArchive("zip")}>
              <Download /> Export ZIP
            </WriteButton>
            <WriteButton variant="outline" size="sm" disabled={busy} onClick={() => exportArchive("jsonl")}>
              <Download /> Export JSONL
            </WriteButton>
            <WriteButton variant="outline" size="sm" disabled={busy} onClick={() => exportArchive("csv")}>
              <Download /> Export CSV
            </WriteButton>
            <Button variant="outline" size="sm" disabled={pages.length === 0} onClick={() => exportPages(jobId, pages, "csv")}>
              <Download /> Metadata CSV
            </Button>
            <WriteButton variant="outline" size="sm" disabled={busy} onClick={() => setPurging(true)}>
              <Trash2 /> Purge copies
            </WriteButton>
          </div>
        )}
      </div>
      {pages.length === 0 ? (
        <p className="text-sm text-muted-foreground">
          {changeFilter === "all" ? "Nothing fetched yet." : "No pages match this filter."}
        </p>
      ) : (
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>Page</TableHead>
              <TableHead>Status</TableHead>
              <TableHead>Locations</TableHead>
              <TableHead className="text-right">Size</TableHead>
              <TableHead>Content hash</TableHead>
              <TableHead>Fetched</TableHead>
              <TableHead />
            </TableRow>
          </TableHeader>
          <TableBody>
            {pages.map((p) => {
              const locs = p.locations ?? ["device"];
              const isBusy = loadingPageId === p.id;
              return (
                <TableRow key={p.id}>
                  <TableCell className="max-w-md">
                    <span className="block truncate" title={p.final_url ?? p.url}>
                      {p.final_url && p.final_url !== p.url ? `${p.url} → ${p.final_url}` : p.url}
                    </span>
                    {p.required_tag && (
                      <span className="mt-0.5 inline-block rounded bg-muted px-1.5 py-0.5 font-mono text-[11px]">
                        {p.required_tag}
                      </span>
                    )}
                  </TableCell>
                  <TableCell>
                    {p.http_status != null ? <span className="tabular-nums">HTTP {p.http_status}</span> : "—"}
                    {p.error && <span className="ml-2 text-xs text-muted-foreground">{words(p.error)}</span>}
                  </TableCell>
                  <TableCell>
                    <div className="flex flex-wrap gap-1">
                      {locs.length === 0 ? (
                        <StatusBadge value="expired" label="Purged" />
                      ) : (
                        locs.map((loc) => <StatusBadge key={loc} value={loc} label={loc.toUpperCase()} />)
                      )}
                    </div>
                  </TableCell>
                  <TableCell className="text-right tabular-nums">{bytes(p.size_bytes)}</TableCell>
                  <TableCell className="mono" title={p.content_hash ?? undefined}>
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span>{p.content_hash ? shortHash(p.content_hash) : "—"}</span>
                      <ChangeBadge page={p} />
                    </div>
                  </TableCell>
                  <TableCell title={absolute(p.fetched_at)}>
                    <Ago value={p.fetched_at} />
                  </TableCell>
                  <TableCell className="text-right">
                    <div className="inline-flex gap-1">
                      {p.previous_page_id && (
                        <Button
                          size="sm"
                          variant="ghost"
                          disabled={isBusy || locs.length === 0}
                          onClick={() => diffPage(p)}
                          title="Diff against previous capture"
                          aria-label={`Diff ${p.url}`}
                        >
                          <GitCompareArrows className="size-3.5" />
                        </Button>
                      )}
                      <Button
                        size="sm"
                        variant="ghost"
                        disabled={isBusy || locs.length === 0}
                        onClick={() => viewPage(p)}
                        title="Fetch and preview content"
                        aria-label={`Preview ${p.url}`}
                      >
                        <Eye className="size-3.5" />
                      </Button>
                      <Button
                        size="sm"
                        variant="ghost"
                        disabled={isBusy || locs.length === 0}
                        onClick={() => downloadPage(p)}
                        title="Download content"
                        aria-label={`Download ${p.url}`}
                      >
                        <Download className="size-3.5" />
                      </Button>
                    </div>
                  </TableCell>
                </TableRow>
              );
            })}
          </TableBody>
        </Table>
      )}

      <PagePreviewDialog preview={preview} onClose={() => setPreview(null)} onDownload={downloadPage} />
      <PageDiffDialog diff={diff} onClose={() => setDiff(null)} onDownload={downloadPage} />

      <Confirm
        open={purging}
        onOpenChange={setPurging}
        title="Purge collected copies for this job?"
        confirm="Purge copies"
        destructive
        onConfirm={async () => {
          const res = await run(
            () =>
              api<PurgeRecord>("POST", "/purges", {
                scope: "job",
                target_id: jobId,
                include_offloaded: purgeIncludeOffloaded,
                force: purgeForce,
              }),
            "Purge request created.",
          );
          if (res) {
            setPurging(false);
            reload();
          }
        }}
      >
        <div className="grid gap-3 pt-1">
          <p>Queues deletion of local buffer copies held on Vahan devices.</p>
          <label className="flex items-center gap-2 text-sm">
            <Checkbox checked={purgeIncludeOffloaded} onCheckedChange={(v) => setPurgeIncludeOffloaded(v === true)} />
            Also delete offloaded S3 and server copies
          </label>
          <label className="flex items-center gap-2 text-sm">
            <Checkbox checked={purgeForce} onCheckedChange={(v) => setPurgeForce(v === true)} />
            Force purge even if pages are not offloaded yet
          </label>
        </div>
      </Confirm>
    </>
  );
}

function AddPages({
  jobId,
  open,
  onOpenChange,
  onAdded,
}: {
  jobId: string;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onAdded: () => void;
}) {
  const [text, setText] = useState("");
  const [problems, setProblems] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const urls = text.split("\n").map((l) => l.trim()).filter(Boolean);

  async function submit() {
    setBusy(true);
    setProblems([]);
    try {
      const { added } = await api<{ added: number }>("POST", `/jobs/${jobId}/targets`, { urls });
      toast.done(added === urls.length ? `Added ${plural(added, "page")}.` : `Added ${plural(added, "page")}; the rest were already in the job.`);
      setText("");
      onAdded();
      onOpenChange(false);
    } catch (problem) {
      const fields = fieldProblems(problem);
      setProblems(fields.length ? fields : [errorText(problem)]);
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>Add pages</DialogTitle>
          <DialogDescription>One address per line. Addresses already in the job are skipped.</DialogDescription>
        </DialogHeader>
        <Textarea
          aria-label="Pages to add, one address per line"
          value={text}
          onChange={(e) => setText(e.target.value)}
          spellCheck={false}
          className="min-h-32 font-mono text-xs"
          autoFocus
        />
        {problems.map((p) => (
          <p key={p} role="alert" className="text-sm text-bad">
            {p}
          </p>
        ))}
        <DialogFooter>
          <Button disabled={busy || urls.length === 0} onClick={submit}>
            Add {plural(urls.length, "page")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function RenameJobDialog({
  job,
  open,
  onOpenChange,
  onSaved,
}: {
  job: JobDetailData;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onSaved: () => void;
}) {
  const [name, setName] = useState(job.name ?? "");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (open) setName(job.name ?? "");
  }, [open, job.name]);

  async function save() {
    setBusy(true);
    try {
      await api("PATCH", `/jobs/${job.id}`, { name: name.trim() || null });
      toast.done("Job name updated.");
      onSaved();
      onOpenChange(false);
    } catch (problem) {
      toast.fail(errorText(problem));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle>Rename job</DialogTitle>
          <DialogDescription>Give this job a memorable label, or leave blank to use the source name.</DialogDescription>
        </DialogHeader>
        <Input
          aria-label="Job name"
          value={name}
          onChange={(e) => setName(e.target.value)}
          placeholder={`${job.source_name} #${job.id.slice(0, 8)}`}
          maxLength={200}
          autoFocus
        />
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button disabled={busy} onClick={save}>
            Save
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function DiscoveredLinks({
  job,
  followUp,
  onCreated,
}: {
  job: JobDetailData;
  followUp: Job | null;
  onCreated: (jobId: string) => void;
}) {
  const links = job.discovered_links ?? [];
  const [picked, setPicked] = useState<Set<string>>(() => new Set(links.filter((l) => !l.already_seen_in_chain).map((l) => l.url)));
  const seenIdsRef = useRef<Set<string>>(new Set(links.map((l) => l.id)));
  const lastJobIdRef = useRef<string>(job.id);
  const [dialogMode, setDialogMode] = useState<"follow_up" | "standalone" | null>(null);

  useEffect(() => {
    if (lastJobIdRef.current !== job.id) {
      lastJobIdRef.current = job.id;
      seenIdsRef.current = new Set(links.map((l) => l.id));
      setPicked(new Set(links.filter((l) => !l.already_seen_in_chain).map((l) => l.url)));
      return;
    }
    const newlyArrived = links.filter((l) => !seenIdsRef.current.has(l.id));
    if (newlyArrived.length > 0) {
      for (const item of newlyArrived) seenIdsRef.current.add(item.id);
      setPicked((prev) => {
        const next = new Set(prev);
        for (const item of newlyArrived) {
          if (!item.already_seen_in_chain) next.add(item.url);
        }
        return next;
      });
    }
  }, [job.id, links]);

  const unseen = useMemo(() => links.filter((l) => !l.already_seen_in_chain), [links]);
  const selectedUrls = useMemo(() => links.filter((l) => picked.has(l.url)).map((l) => l.url), [links, picked]);
  const followUpLocked = Boolean(followUp && followUp.status !== "prepared");

  const toggle = (url: string, on: boolean) =>
    setPicked((prev) => {
      const next = new Set(prev);
      if (on) next.add(url);
      else next.delete(url);
      return next;
    });

  if (links.length === 0) {
    return (
      <p className="text-sm text-muted-foreground">
        No discovered links recorded yet. When a script calls <code className="font-mono text-xs">ctx.endpoints(...)</code>, discovered URLs appear here for review.
      </p>
    );
  }

  return (
    <>
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
          <span>
            {links.length.toLocaleString()} discovered ({unseen.length.toLocaleString()} new,{" "}
            {(links.length - unseen.length).toLocaleString()} already seen in chain)
          </span>
          <Button type="button" variant="ghost" size="xs" onClick={() => setPicked(new Set(unseen.map((l) => l.url)))}>
            Select new
          </Button>
          <Button type="button" variant="ghost" size="xs" onClick={() => setPicked(new Set(links.map((l) => l.url)))}>
            Select all
          </Button>
          <Button type="button" variant="ghost" size="xs" onClick={() => setPicked(new Set())}>
            Clear
          </Button>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <WriteButton
            variant="outline"
            size="sm"
            disabled={selectedUrls.length === 0 || followUpLocked}
            title={followUpLocked ? "This job already has an active or completed follow-up child job. Use Create new job instead." : undefined}
            onClick={() => setDialogMode("follow_up")}
          >
            <Plus className="size-3.5" /> Create follow-up job ({selectedUrls.length})
          </WriteButton>
          <WriteButton
            size="sm"
            disabled={selectedUrls.length === 0}
            onClick={() => setDialogMode("standalone")}
          >
            <Plus className="size-3.5" /> Create new job ({selectedUrls.length})
          </WriteButton>
        </div>
      </div>

      {followUpLocked && followUp && (
        <p className="mb-3 text-xs text-muted-foreground">
          Follow-up child{" "}
          <Link to={`/jobs/${followUp.id}`} className="underline underline-offset-4">
            {followUp.name?.trim() || `#${followUp.id.slice(0, 8)}`}
          </Link>{" "}
          already exists for this job. You can still launch standalone jobs from any selection with <strong>Create new job</strong>.
        </p>
      )}

      <Table>
        <TableHeader>
          <TableRow>
            <TableHead className="w-8" />
            <TableHead>Discovered URL</TableHead>
            <TableHead>Chain status</TableHead>
            <TableHead>Found on</TableHead>
            <TableHead>Discovered</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {links.map((link: DiscoveredLink) => (
            <TableRow key={link.id}>
              <TableCell>
                <Checkbox
                  aria-label={`Select ${link.url}`}
                  checked={picked.has(link.url)}
                  onCheckedChange={(v) => toggle(link.url, Boolean(v))}
                />
              </TableCell>
              <TableCell className="max-w-md">
                <a
                  href={link.url}
                  target="_blank"
                  rel="noreferrer"
                  className="block truncate font-mono text-xs underline-offset-4 hover:underline"
                  title={link.url}
                >
                  {link.url}
                </a>
              </TableCell>
              <TableCell>
                {link.already_seen_in_chain ? (
                  <Badge variant="outline" className="font-normal text-muted-foreground">
                    Already in job chain
                  </Badge>
                ) : (
                  <Badge variant="secondary" className="font-normal">
                    New
                  </Badge>
                )}
              </TableCell>
              <TableCell className="max-w-xs">
                {link.discovered_from_url ? (
                  <span className="block truncate text-xs text-muted-foreground" title={link.discovered_from_url}>
                    {link.discovered_from_url}
                  </span>
                ) : (
                  "—"
                )}
                {link.source_attempt_id && (
                  <span className="mono text-[11px] text-muted-foreground">
                    attempt #{link.source_attempt_id.slice(0, 8)}
                  </span>
                )}
              </TableCell>
              <TableCell>
                <Ago value={link.created_at} />
              </TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>

      <CreateJobFromDiscoveredDialog
        job={job}
        mode={dialogMode}
        urls={selectedUrls}
        onClose={() => setDialogMode(null)}
        onCreated={onCreated}
      />
    </>
  );
}

function CreateJobFromDiscoveredDialog({
  job,
  mode,
  urls,
  onClose,
  onCreated,
}: {
  job: JobDetailData;
  mode: "follow_up" | "standalone" | null;
  urls: string[];
  onClose: () => void;
  onCreated: (jobId: string) => void;
}) {
  const open = mode !== null;
  const isFollowUp = mode === "follow_up";
  const [name, setName] = useState("");
  const [sourceId, setSourceId] = useState(job.source_id);
  const [sources, setSources] = useState<Source[]>([]);
  const [bundles, setBundles] = useState<Bundle[]>([]);
  const [bundleId, setBundleId] = useState(job.bundle_id ?? "");
  const [startNow, setStartNow] = useState(true);
  const [paramsObj, setParamsObj] = useState<Record<string, unknown>>({});
  const [problems, setProblems] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!open) return;
    let active = true;
    const initialBundleId = job.bundle_id ?? "";
    const initialParams = job.parameters ? { ...job.parameters } : {};
    setName("");
    setSourceId(job.source_id);
    setBundleId(initialBundleId);
    setStartNow(true);
    setParamsObj(initialParams);
    setProblems([]);

    void Promise.all([
      api<{ bundles: Bundle[] }>("GET", "/bundles"),
      api<{ sources: Source[] }>("GET", "/sources"),
    ])
      .then(([bundleRes, sourceRes]) => {
        if (!active) return;
        const activeSources = sourceRes.sources.filter((s) => !s.archived_at);
        setBundles(bundleRes.bundles);
        setSources(
          activeSources.filter(
            (s) => s.id === job.source_id || s.instruction !== null || bundleRes.bundles.length > 0,
          ),
        );
        const parentSource = activeSources.find((s) => s.id === job.source_id);
        const resolvedBundleId = initialBundleId || parentSource?.instruction?.bundle_id || "";
        if (!initialBundleId && resolvedBundleId) {
          setBundleId(resolvedBundleId);
        }
        if (
          parentSource?.instruction &&
          resolvedBundleId === parentSource.instruction.bundle_id
        ) {
          setParamsObj({
            ...(parentSource.instruction.params ?? {}),
            ...(job.parameters ?? {}),
          });
        }
      })
      .catch(() => {});

    return () => {
      active = false;
    };
  }, [open, mode, job.source_id, job.bundle_id, job.parameters]);

  const effectiveSourceId = isFollowUp ? job.source_id : sourceId;
  const activeSource = useMemo(
    () => sources.find((s) => s.id === effectiveSourceId),
    [sources, effectiveSourceId],
  );
  const sourceDefaultBundleId = activeSource?.instruction?.bundle_id ?? "";
  const selectedBundle = useMemo(
    () => bundles.find((b) => b.id === bundleId) ?? null,
    [bundles, bundleId],
  );

  function handleSourceChange(nextSourceId: string) {
    setSourceId(nextSourceId);
    const nextSource = sources.find((s) => s.id === nextSourceId);
    setBundleId(nextSource?.instruction?.bundle_id ?? "");
    setParamsObj(nextSource?.instruction?.params ? { ...nextSource.instruction.params } : {});
  }

  function handleBundleChange(nextBundleId: string) {
    setBundleId(nextBundleId);
    if (nextBundleId && nextBundleId === sourceDefaultBundleId) {
      setParamsObj(activeSource?.instruction?.params ? { ...activeSource.instruction.params } : {});
    } else {
      setParamsObj({});
    }
  }

  async function submit() {
    setProblems([]);
    if (!bundleId && !activeSource?.instruction) {
      setProblems(["Choose a signed script bundle for this job."]);
      return;
    }
    setBusy(true);
    try {
      const payload: Record<string, unknown> = {
        source_id: effectiveSourceId,
        urls,
        start: startNow,
      };
      if (name.trim()) payload.name = name.trim();
      if (isFollowUp) payload.parent_job_id = job.id;
      if (bundleId && bundleId !== sourceDefaultBundleId) payload.bundle_id = bundleId;
      if (Object.keys(paramsObj).length > 0) payload.parameters = paramsObj;

      const created = await api<Job>("POST", "/jobs", payload);
      toast.done(startNow ? "Job started." : "Job created in prepared state.");
      onClose();
      onCreated(created.id);
    } catch (problem) {
      const fields = fieldProblems(problem);
      setProblems(fields.length ? fields : [errorText(problem)]);
    } finally {
      setBusy(false);
    }
  }

  const sourceItems = Object.fromEntries(sources.map((s) => [s.id, s.name]));
  const bundleItems = useMemo(
    () =>
      Object.fromEntries(
        bundles.map((b) => [
          b.id,
          b.id === sourceDefaultBundleId
            ? `${b.name} v${b.version} (source default)`
            : `${b.name} v${b.version}`,
        ]),
      ),
    [bundles, sourceDefaultBundleId],
  );

  return (
    <Dialog open={open} onOpenChange={(next) => !next && onClose()}>
      <DialogContent className="max-h-[85vh] overflow-y-auto sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>{isFollowUp ? "Create follow-up job" : "Create new job"}</DialogTitle>
          <DialogDescription>
            {isFollowUp
              ? `Launch a child follow-up job linked to ${job.name?.trim() || `#${job.id.slice(0, 8)}`} with ${plural(urls.length, "URL")}.`
              : `Launch a standalone job with ${plural(urls.length, "URL")}.`}
          </DialogDescription>
        </DialogHeader>

        <div className="grid gap-3">
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="discovered-job-name" className="text-xs text-muted-foreground">
              Job name (optional)
            </Label>
            <Input
              id="discovered-job-name"
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder={isFollowUp ? `${job.name?.trim() || job.source_name} follow-up` : `${job.source_name} batch`}
              maxLength={200}
              autoFocus
            />
          </div>

          {!isFollowUp && sources.length > 0 && (
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="discovered-job-source" className="text-xs text-muted-foreground">
                Source
              </Label>
              <Select
                items={sourceItems}
                value={sourceId}
                onValueChange={(v) => v && handleSourceChange(v as string)}
              >
                <SelectTrigger id="discovered-job-source" className="h-8 text-xs">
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

          {bundles.length > 0 && (
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="discovered-job-bundle" className="text-xs text-muted-foreground">
                Script bundle
              </Label>
              <Select
                items={bundleItems}
                value={bundleId || null}
                onValueChange={(v) => v && handleBundleChange(v as string)}
              >
                <SelectTrigger id="discovered-job-bundle" className="h-8 text-xs">
                  <SelectValue placeholder="Choose a bundle…" />
                </SelectTrigger>
                <SelectContent>
                  {bundles.map((b) => (
                    <SelectItem key={b.id} value={b.id}>
                      {b.id === sourceDefaultBundleId
                        ? `${b.name} v${b.version} (source default)`
                        : `${b.name} v${b.version}`}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
          )}

          <div className="flex flex-col gap-1.5">
            <Label className="text-xs text-muted-foreground">
              Script parameters (optional overrides for ctx.params)
            </Label>
            <ParamsForm
              key={selectedBundle?.id ?? "none"}
              schema={selectedBundle?.manifest.parameters_schema}
              value={paramsObj}
              onChange={setParamsObj}
              disabled={busy}
            />
          </div>

          <label className="flex items-center gap-2 text-sm">
            <Checkbox checked={startNow} onCheckedChange={(v) => setStartNow(Boolean(v))} />
            Start right away
          </label>

          {problems.map((p) => (
            <p key={p} role="alert" className="text-sm text-bad">
              {p}
            </p>
          ))}
        </div>

        <DialogFooter>
          <Button variant="outline" onClick={onClose}>
            Cancel
          </Button>
          <Button disabled={busy || urls.length === 0} onClick={submit}>
            {isFollowUp ? "Create follow-up job" : "Create new job"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
