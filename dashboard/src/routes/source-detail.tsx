import { useEffect, useMemo, useState, type FormEvent } from "react";
import { Link, useNavigate, useParams } from "react-router";
import { AlertTriangle, ArrowLeft, Download, Eye, GitCompareArrows, Plus, Rss, Trash2, X } from "lucide-react";
import { Ago, Confirm, WriteButton, useAction } from "@/components/app/helpers";
import { JobRowIdentity } from "@/components/app/job-identity";
import { ErrorState, LoadingRows, PageHeader, Section } from "@/components/app/page";
import { mergeUrlLines, SeedImporterDialog } from "@/components/app/seed-importer";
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
import {
  ProScheduleNotice,
  ScheduleFormDialog,
  ScheduleRunsDialog,
  SchedulesTable,
} from "@/components/app/schedules";
import { BlockPolicyField } from "@/components/app/source-fields";
import { ParamsForm } from "@/components/app/params-form";
import { StatusBadge } from "@/components/app/status";
import { CountBar } from "@/components/app/visuals";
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
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Textarea } from "@/components/ui/textarea";
import {
  api,
  ApiError,
  errorText,
  fieldProblems,
  type Bundle,
  type ExportRecord,
  type HostState,
  type Job,
  type JobSchedule,
  type PageRecord,
  type Source,
  type StorageTarget,
} from "@/lib/api";
import { isType, useQuery } from "@/lib/query";
import { useReadOnly, useSession } from "@/lib/session";
import { toast } from "@/lib/toast";
import { absolute, bytes, hostOf, plural, shortHash, words } from "@/lib/utils";

const DISMISSED = "vahak-dismissed-warnings";
function readDismissed(): string[] {
  try {
    return JSON.parse(window.localStorage.getItem(DISMISSED) ?? "[]");
  } catch {
    return [];
  }
}
function writeDismissed(keys: string[]) {
  try {
    window.localStorage.setItem(DISMISSED, JSON.stringify(keys.slice(-200)));
  } catch {
    // a blocked store only means the warning comes back next time
  }
}

export function SourceDetail() {
  const { id = "" } = useParams();
  const navigate = useNavigate();
  const { me } = useSession();
  const readOnly = useReadOnly();
  const scheduledJobsLicensed = Boolean(me.entitlements?.features.scheduled_jobs);
  const [dismissed, setDismissed] = useState<string[]>(readDismissed);
  const [tab, setTab] = useState<"overview" | "changelog">("overview");
  const [editing, setEditing] = useState(false);
  const [archiving, setArchiving] = useState(false);

  const { data, error, loading, reload } = useQuery(
    `source:${id}`,
    async () => {
      const [source, bundles, jobs, hosts, targets, scheds] = await Promise.all([
        api<Source>("GET", `/sources/${id}`),
        api<{ bundles: Bundle[] }>("GET", "/bundles"),
        api<{ jobs: Job[] }>("GET", "/jobs"),
        api<{ entries: HostState[] }>("GET", "/rate-state"),
        api<{ targets: StorageTarget[] }>("GET", "/storage-targets"),
        scheduledJobsLicensed
          ? api<{ schedules: JobSchedule[] }>("GET", `/schedules?source_id=${id}`)
          : Promise.resolve({ schedules: [] as JobSchedule[] }),
      ]);
      return {
        source,
        bundles: bundles.bundles,
        jobs: jobs.jobs.filter((j) => j.source_id === id),
        hosts: hosts.entries,
        targets: targets.targets,
        schedules: scheds.schedules,
      };
    },
    {
      on: (c) =>
        (c.type === "source" && c.id === id) ||
        c.type === "job" ||
        c.type === "storage_target" ||
        c.type === "schedule" ||
        c.type === "license",
    },
  );

  const back = (
    <Link to="/sources" className="mb-2 inline-flex items-center gap-1 text-sm text-muted-foreground hover:text-foreground">
      <ArrowLeft className="size-3.5" /> Sources
    </Link>
  );

  if (error && !data) {
    const missing = error instanceof ApiError && error.status === 404;
    return (
      <>
        <PageHeader title={missing ? "No such source" : "Source"} back={back} />
        {missing ? <p className="text-sm text-muted-foreground">It may have been archived.</p> : <ErrorState error={error} retry={reload} />}
      </>
    );
  }
  if (loading || !data) {
    return (
      <>
        <PageHeader title="Source" back={back} />
        <LoadingRows />
      </>
    );
  }

  const { source, bundles, jobs, hosts, targets } = data;
  const host = hostOf(source.base_url);
  const blocked = hosts.filter((h) => h.host === host || h.host.endsWith(`.${host}`) || host.endsWith(`.${h.host}`));
  const warnings = source.warnings.filter((w) => !dismissed.includes(`${w.rule_id}:${w.kind}`));
  const live = jobs.some((j) => ["queued", "running", "paused"].includes(j.status));

  return (
    <>
      <PageHeader
        back={back}
        title={source.name}
        description={
          <a href={source.base_url} target="_blank" rel="noreferrer noopener" className="underline-offset-4 hover:underline">
            {source.base_url}
          </a>
        }
        actions={
          <>
            <WriteButton variant="outline" onClick={() => setEditing(true)}>
              Edit details
            </WriteButton>
            <WriteButton variant="outline" onClick={() => setArchiving(true)} disabled={live}>
              <Trash2 /> Archive
            </WriteButton>
          </>
        }
      />

      <Tabs value={tab} onValueChange={(v) => setTab(v as "overview" | "changelog")} className="mb-6">
        <TabsList>
          <TabsTrigger value="overview">Configuration &amp; Jobs</TabsTrigger>
          <TabsTrigger value="changelog">Change Log</TabsTrigger>
        </TabsList>
      </Tabs>

      {tab === "changelog" ? (
        <SourceChangeLogSection sourceId={source.id} />
      ) : (
        <>
          <div className="mb-6 flex flex-col gap-3">
        {!source.instruction && (
          <Alert variant="warn">
            <AlertTriangle />
            <AlertTitle>No script yet</AlertTitle>
            <AlertDescription>Choose a signed script below before you start a job.</AlertDescription>
          </Alert>
        )}
        {blocked.length > 0 && (
          <Alert variant="bad">
            <AlertTriangle />
            <AlertTitle>{host} is {blocked.some((b) => b.state === "blocked") ? "blocked" : "backing off"} for a device</AlertTitle>
            <AlertDescription>
              Pages for it wait until the block ends.{" "}
              <Link to="/hosts" className="underline underline-offset-4">
                See hosts
              </Link>
            </AlertDescription>
          </Alert>
        )}
        {warnings.map((w) => (
          <Alert key={`${w.rule_id}:${w.kind}`} variant="warn">
            <AlertTriangle />
            <AlertTitle className="flex items-center justify-between gap-2">
              Politeness warning
              <button
                type="button"
                className="rounded p-0.5 opacity-70 hover:opacity-100"
                aria-label="Dismiss this warning"
                onClick={() => {
                  const next = [...dismissed, `${w.rule_id}:${w.kind}`];
                  setDismissed(next);
                  writeDismissed(next);
                }}
              >
                <X className="size-3.5" />
              </button>
            </AlertTitle>
            <AlertDescription>{w.message ?? words(w.kind)}</AlertDescription>
          </Alert>
        ))}
      </div>

      <ScriptSection source={source} bundles={bundles} onSaved={reload} />
      <RulesSection source={source} onChanged={reload} />
      <PolicySection source={source} onSaved={reload} />
      <StorageSection source={source} targets={targets} onSaved={reload} />
      <SchedulesSection
        source={source}
        targets={targets}
        schedules={data.schedules}
        licensed={scheduledJobsLicensed}
        onChanged={reload}
      />
      <StartJobSection source={source} targets={targets} />

      <Section title="Jobs for this source">
        {jobs.length === 0 ? (
          <p className="text-sm text-muted-foreground">No jobs yet.</p>
        ) : (
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Job</TableHead>
                <TableHead>Status</TableHead>
                <TableHead>Progress</TableHead>
                <TableHead>Created</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {jobs.slice(0, 10).map((job) => (
                <TableRow key={job.id}>
                  <TableCell className="whitespace-normal">
                    <JobRowIdentity job={job} />
                  </TableCell>
                  <TableCell>
                    <StatusBadge value={job.status} />
                  </TableCell>
                  <TableCell className="w-64">
                    <CountBar counts={job.counts} compact />
                  </TableCell>
                  <TableCell>
                    <Ago value={job.created_at} />
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        )}
      </Section>
        </>
      )}

      <EditDialog source={source} open={editing} onOpenChange={setEditing} onSaved={reload} />
      <Confirm
        open={archiving}
        onOpenChange={setArchiving}
        title={`Archive ${source.name}?`}
        confirm="Archive source"
        destructive
        onConfirm={async () => {
          try {
            await api("POST", `/sources/${source.id}/archive`);
            toast.done(`Archived ${source.name}.`);
            navigate("/sources");
          } catch (problem) {
            toast.fail(errorText(problem));
          }
        }}
      >
        It leaves the list of sources. Its jobs and results stay. A source with a job that has not
        ended cannot be archived.
      </Confirm>
    </>
  );
}

function ScriptSection({ source, bundles, onSaved }: { source: Source; bundles: Bundle[]; onSaved: () => void }) {
  const linked = bundles.find((b) => b.id === source.instruction?.bundle_id);
  const [bundleId, setBundleId] = useState(source.instruction?.bundle_id ?? "");
  const [paramsObj, setParamsObj] = useState<Record<string, unknown>>(() => source.instruction?.params ?? {});
  const [targetTagsText, setTargetTagsText] = useState(() => (source.target_tags ?? []).join(", "));
  const [fanoutMode, setFanoutMode] = useState<"any_one" | "per_tag">(source.fanout_mode ?? "any_one");
  const [problem, setProblem] = useState<string | null>(null);
  const { busy, run } = useAction();

  useEffect(() => {
    setBundleId(source.instruction?.bundle_id ?? "");
    setParamsObj(source.instruction?.params ?? {});
    setTargetTagsText((source.target_tags ?? []).join(", "));
    setFanoutMode(source.fanout_mode ?? "any_one");
  }, [
    source.instruction?.bundle_id,
    source.instruction?.sha256,
    source.instruction?.params,
    source.target_tags,
    source.fanout_mode,
  ]);

  const selectedBundle = bundles.find((b) => b.id === bundleId) ?? linked;

  const items = useMemo(
    () => Object.fromEntries(bundles.map((b) => [b.id, `${b.name} v${b.version}`])),
    [bundles],
  );
  const newer = linked
    ? bundles
        .filter((b) => b.name === linked.name && b.version > linked.version)
        .sort((a, b) => b.version - a.version)[0]
    : undefined;

  async function save(event?: FormEvent) {
    event?.preventDefault();
    setProblem(null);
    const body: Record<string, unknown> = {
      params: paramsObj,
      target_tags: targetTagsText
        .split(",")
        .map((t) => t.trim().toLowerCase())
        .filter(Boolean),
      fanout_mode: fanoutMode,
    };
    if (bundleId && bundleId !== source.instruction?.bundle_id) body.bundle_id = bundleId;
    else if (!source.instruction) {
      setProblem("Choose a script first.");
      return;
    }
    await run(() => api("PATCH", `/sources/${source.id}`, body), "Script saved.");
    onSaved();
  }

  return (
    <Section
      title="Script"
      description="New jobs copy this script. A job that is already running keeps the one it started with."
    >
      {bundles.length === 0 ? (
        <p className="text-sm text-muted-foreground">
          There are no signed scripts yet.{" "}
          <Link to="/bundles" className="underline underline-offset-4">
            Add one under Bundles.
          </Link>
        </p>
      ) : (
        <form onSubmit={save} className="grid max-w-2xl gap-4">
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="script">Script</Label>
            <Select items={items} value={bundleId || null} onValueChange={(v) => setBundleId((v as string) ?? "")}>
              <SelectTrigger id="script">
                <SelectValue placeholder="Choose a bundle…" />
              </SelectTrigger>
              <SelectContent>
                {bundles.map((b) => (
                  <SelectItem key={b.id} value={b.id}>
                    {b.name} v{b.version}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            {linked && (
              <p className="text-xs text-muted-foreground">
                <Link to={`/bundles/${linked.id}`} className="underline underline-offset-4">
                  See what it may do
                </Link>
                {newer && (
                  <>
                    {" · "}
                    <button type="button" className="underline underline-offset-4" onClick={() => setBundleId(newer.id)}>
                      Use version {newer.version}
                    </button>
                  </>
                )}
              </p>
            )}
          </div>
          <div className="flex flex-col gap-1.5">
            <Label>Settings for the script</Label>
            <ParamsForm
              schema={selectedBundle?.manifest.parameters_schema}
              value={paramsObj}
              onChange={setParamsObj}
            />
            <p className="text-xs text-muted-foreground">The script reads these as ctx.params.</p>
          </div>
          <div className="grid gap-3 sm:grid-cols-2">
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="source-target-tags">Target device tags (optional)</Label>
              <Input
                id="source-target-tags"
                placeholder="us-east, eu-west"
                value={targetTagsText}
                onChange={(e) => setTargetTagsText(e.target.value)}
                className="font-mono text-xs"
              />
            </div>
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="source-fanout-mode">Regional routing</Label>
              <Select
                items={{ any_one: "Any matching node", per_tag: "Per tag fan-out (matrix)" }}
                value={fanoutMode}
                onValueChange={(v) => setFanoutMode((v as "any_one" | "per_tag") || "any_one")}
              >
                <SelectTrigger id="source-fanout-mode">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="any_one">Any matching node</SelectItem>
                  <SelectItem value="per_tag">Per tag fan-out (matrix)</SelectItem>
                </SelectContent>
              </Select>
            </div>
          </div>
          {problem && (
            <p role="alert" className="text-sm text-bad">
              {problem}
            </p>
          )}
          <div>
            <WriteButton type="submit" disabled={busy || (!bundleId && !source.instruction)}>
              Save script
            </WriteButton>
          </div>
        </form>
      )}
    </Section>
  );
}

function RulesSection({ source, onChanged }: { source: Source; onChanged: () => void }) {
  const readOnly = useReadOnly();
  const { busy, run } = useAction();
  const [scope, setScope] = useState<"host" | "registrable_domain">("host");
  const [problems, setProblems] = useState<string[]>([]);
  const host = hostOf(source.base_url);

  async function add(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    const seconds = Number(data.get("seconds"));
    if (!Number.isFinite(seconds) || seconds < 0) {
      setProblems(["Seconds between requests must be a number, 0 or more."]);
      return;
    }
    setProblems([]);
    try {
      await api("PUT", `/sources/${source.id}/rate-limits`, {
        scope,
        name: String(data.get("name")).trim() || host,
        min_interval_ms: Math.round(seconds * 1000),
        max_concurrency: Number(data.get("concurrency")) || 1,
      });
      toast.done("Rule saved.");
      form.reset();
      onChanged();
    } catch (problem) {
      const fields = fieldProblems(problem);
      setProblems(fields.length ? fields : [errorText(problem)]);
    }
  }

  return (
    <Section
      title="Politeness rules"
      description="How long a device waits between requests to a site, and how many may run at once from one address. Without a rule it is 2 seconds, one at a time."
    >
      {source.rate_rules.length > 0 && (
        <Table className="mb-4">
          <TableHeader>
            <TableRow>
              <TableHead>Applies to</TableHead>
              <TableHead>Name</TableHead>
              <TableHead className="text-right">Seconds between requests</TableHead>
              <TableHead className="text-right">At once</TableHead>
              <TableHead className="w-10" />
            </TableRow>
          </TableHeader>
          <TableBody>
            {source.rate_rules.map((rule) => {
              const risky = rule.min_interval_ms < 1000 || rule.max_concurrency > 1;
              return (
                <TableRow key={rule.id}>
                  <TableCell>{words(rule.scope)}</TableCell>
                  <TableCell className="mono">{rule.name}</TableCell>
                  <TableCell className={risky && rule.min_interval_ms < 1000 ? "text-right font-medium text-warn tabular-nums" : "text-right tabular-nums"}>
                    {rule.min_interval_ms / 1000}
                  </TableCell>
                  <TableCell className={rule.max_concurrency > 1 ? "text-right font-medium text-warn tabular-nums" : "text-right tabular-nums"}>
                    {rule.max_concurrency}
                  </TableCell>
                  <TableCell>
                    {!readOnly && (
                      <Button
                        variant="ghost"
                        size="icon-sm"
                        aria-label={`Remove the rule for ${rule.name}`}
                        disabled={busy}
                        onClick={async () => {
                          await run(() => api("DELETE", `/sources/${source.id}/rate-limits/${rule.id}`), "Rule removed.");
                          onChanged();
                        }}
                      >
                        <Trash2 />
                      </Button>
                    )}
                  </TableCell>
                </TableRow>
              );
            })}
          </TableBody>
        </Table>
      )}
      {!readOnly && (
        <form onSubmit={add} className="grid max-w-3xl items-end gap-3 sm:grid-cols-[10rem_1fr_8rem_6rem_auto]">
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="rule-scope">Applies to</Label>
            <Select
              items={{ host: "one host", registrable_domain: "whole domain" }}
              value={scope}
              onValueChange={(v) => setScope(v as "host" | "registrable_domain")}
            >
              <SelectTrigger id="rule-scope">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="host">one host</SelectItem>
                <SelectItem value="registrable_domain">whole domain</SelectItem>
              </SelectContent>
            </Select>
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="rule-name">{scope === "host" ? "Host" : "Domain"}</Label>
            <Input id="rule-name" name="name" placeholder={host} />
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="rule-seconds">Seconds apart</Label>
            <Input id="rule-seconds" name="seconds" inputMode="decimal" placeholder="2" required />
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="rule-concurrency">At once</Label>
            <Input id="rule-concurrency" name="concurrency" inputMode="numeric" defaultValue="1" />
          </div>
          <Button type="submit" variant="outline">
            Save rule
          </Button>
        </form>
      )}
      {problems.map((p) => (
        <p key={p} role="alert" className="mt-2 text-sm text-bad">
          {p}
        </p>
      ))}
    </Section>
  );
}

function PolicySection({ source, onSaved }: { source: Source; onSaved: () => void }) {
  const [value, setValue] = useState(source.block_policy);
  const { busy, run } = useAction();
  useEffect(() => setValue(source.block_policy), [source.block_policy]);
  return (
    <Section title="When a site refuses">
      <div className="max-w-xl">
        <BlockPolicyField value={value} onChange={setValue} />
        <div className="mt-3">
          <WriteButton
            variant="outline"
            disabled={busy || value === source.block_policy}
            onClick={async () => {
              await run(() => api("PATCH", `/sources/${source.id}`, { block_policy: value }), "Saved.");
              onSaved();
            }}
          >
            Save choice
          </WriteButton>
        </div>
      </div>
    </Section>
  );
}

const STORAGE_NONE = "__none__";
const STORAGE_MODE_LABELS: Record<string, string> = {
  reactive: "Reactive — Vahan pushes each page immediately",
  periodic: "Periodic — Server asks Vahan on a schedule",
  one_time: "One-time — Push only when requested",
};

function StorageSection({
  source,
  targets,
  onSaved,
}: {
  source: Source;
  targets: StorageTarget[];
  onSaved: () => void;
}) {
  const [targetId, setTargetId] = useState<string>(source.storage_target_id ?? STORAGE_NONE);
  const [mode, setMode] = useState<string>(source.storage_mode ?? "reactive");
  const [intervalSec, setIntervalSec] = useState<string>(String(source.storage_interval ?? 300));
  const [storeOnServer, setStoreOnServer] = useState<boolean>(source.store_on_server);
  const { busy, run } = useAction();

  useEffect(() => {
    setTargetId(source.storage_target_id ?? STORAGE_NONE);
    setMode(source.storage_mode ?? "reactive");
    setIntervalSec(String(source.storage_interval ?? 300));
    setStoreOnServer(source.store_on_server);
  }, [source.storage_target_id, source.storage_mode, source.storage_interval, source.store_on_server]);

  const targetItems = useMemo(
    () => ({
      [STORAGE_NONE]: "None — keep on Vahan (Data Relay)",
      ...Object.fromEntries(targets.map((t) => [t.id, `${t.name} (${t.bucket})`])),
    }),
    [targets],
  );

  const hasTarget = targetId !== STORAGE_NONE;
  const parsedInterval = Number(intervalSec) || 300;
  const dirty =
    (hasTarget ? targetId : null) !== source.storage_target_id ||
    (hasTarget ? mode : null) !== source.storage_mode ||
    (hasTarget && mode === "periodic" ? parsedInterval : null) !== source.storage_interval ||
    storeOnServer !== source.store_on_server;

  const canOffload = Boolean(source.storage_target_id || source.store_on_server);

  return (
    <Section
      title="Page content & offload"
      description="By default pages remain on the Vahan and are relayed on demand. Attach an S3 target or enable server storage to offload copies."
    >
      <div className="grid max-w-xl gap-4">
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="src-storage-target">S3 storage target</Label>
          <Select
            items={targetItems}
            value={targetId}
            onValueChange={(v) => setTargetId((v as string) ?? STORAGE_NONE)}
          >
            <SelectTrigger id="src-storage-target">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value={STORAGE_NONE}>None — keep on Vahan (Data Relay)</SelectItem>
              {targets.map((t) => (
                <SelectItem key={t.id} value={t.id}>
                  {t.name} ({t.bucket})
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          {targets.length === 0 && (
            <p className="text-xs text-muted-foreground">
              <Link to="/storage" className="underline underline-offset-4">
                Configure an S3 target under Storage
              </Link>{" "}
              to enable S3 offload.
            </p>
          )}
        </div>

        {hasTarget && (
          <div className="grid gap-3 sm:grid-cols-2">
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="src-storage-mode">Offload mode</Label>
              <Select items={STORAGE_MODE_LABELS} value={mode} onValueChange={(v) => setMode((v as string) ?? "reactive")}>
                <SelectTrigger id="src-storage-mode">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="reactive">Reactive</SelectItem>
                  <SelectItem value="periodic">Periodic</SelectItem>
                  <SelectItem value="one_time">One-time</SelectItem>
                </SelectContent>
              </Select>
            </div>
            {mode === "periodic" && (
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="src-storage-interval">Interval (seconds)</Label>
                <Input
                  id="src-storage-interval"
                  type="number"
                  min={30}
                  max={86400}
                  value={intervalSec}
                  onChange={(e) => setIntervalSec(e.target.value)}
                />
              </div>
            )}
          </div>
        )}

        <label className="flex items-center gap-2 text-sm">
          <Switch checked={storeOnServer} onCheckedChange={setStoreOnServer} />
          Store compressed copies on this server
        </label>

        <div className="flex flex-wrap gap-2">
          <WriteButton
            variant="outline"
            disabled={busy || !dirty}
            onClick={async () => {
              await run(
                () =>
                  api("PATCH", `/sources/${source.id}`, {
                    storage_target_id: hasTarget ? targetId : null,
                    storage_mode: hasTarget ? mode : null,
                    storage_interval: hasTarget && mode === "periodic" ? parsedInterval : null,
                    store_on_server: storeOnServer,
                  }),
                "Storage settings saved.",
              );
              onSaved();
            }}
          >
            Save storage
          </WriteButton>
          {canOffload && (
            <>
              <WriteButton
                variant="outline"
                disabled={busy}
                onClick={async () => {
                  const res = await run(
                    () => api<{ commands_queued: number }>("POST", `/sources/${source.id}/push-pages`, { delete_after: false }),
                    "Requested page push from connected devices.",
                  );
                  if (res && res.commands_queued === 0) toast.done("All device pages are already offloaded.");
                }}
              >
                Push pending pages
              </WriteButton>
              <WriteButton
                variant="outline"
                disabled={busy}
                onClick={async () => {
                  await run(
                    () => api<ExportRecord>("POST", "/exports", { source_id: source.id, format: "zip" }),
                    "Source ZIP export created under Storage.",
                  );
                }}
              >
                Export ZIP
              </WriteButton>
            </>
          )}
        </div>
      </div>
    </Section>
  );
}

function SourceChangeLogSection({ sourceId }: { sourceId: string }) {
  const [changeFilter, setChangeFilter] = useState<ChangeFilter>("all");
  const [groupByUrl, setGroupByUrl] = useState(false);
  const [preview, setPreview] = useState<PagePreviewState | null>(null);
  const [diff, setDiff] = useState<PageDiffState | null>(null);
  const [loadingPageId, setLoadingPageId] = useState<string | null>(null);

  const { data, error, loading, reload } = useQuery(
    `source-pages:${sourceId}:${changeFilter}`,
    () =>
      api<{ pages: PageRecord[]; total: number }>(
        "GET",
        `/pages?source_id=${sourceId}&limit=200${changeQuerySuffix(changeFilter)}`,
      ),
    { on: (c) => c.type === "job" || (c.type === "source" && c.id === sourceId) },
  );

  const pages = useMemo(
    () => filterPagesByChange(data?.pages ?? [], changeFilter),
    [data?.pages, changeFilter],
  );

  const groupedByUrl = useMemo(() => {
    const map = new Map<string, PageRecord[]>();
    for (const p of pages) {
      const key = p.final_url ?? p.url;
      const list = map.get(key) ?? [];
      list.push(p);
      map.set(key, list);
    }
    return [...map.entries()];
  }, [pages]);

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

  return (
    <Section
      title="Change Log"
      description="Captured URL snapshots across jobs for this source, showing content-hash deltas and diffs against the previous capture."
      actions={
        <div className="flex flex-wrap items-center gap-2">
          <Button
            type="button"
            size="sm"
            variant={groupByUrl ? "secondary" : "outline"}
            onClick={() => setGroupByUrl((g) => !g)}
          >
            {groupByUrl ? "Flat timeline" : "Group by URL"}
          </Button>
          <ChangeFilterBar filter={changeFilter} onChange={setChangeFilter} />
        </div>
      }
    >
      {error && !data ? (
        <ErrorState error={error} retry={reload} />
      ) : loading && !data ? (
        <LoadingRows rows={3} />
      ) : pages.length === 0 ? (
        <p className="text-sm text-muted-foreground">
          {changeFilter === "all" ? "No pages captured for this source yet." : "No pages match this filter."}
        </p>
      ) : groupByUrl ? (
        <div className="space-y-3">
          {groupedByUrl.map(([url, versions]) => {
            const latest = versions[0];
            return (
              <div key={url} className="rounded-md border p-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="min-w-0">
                    <div className="truncate font-medium text-sm" title={url}>
                      {url}
                    </div>
                    <div className="text-xs text-muted-foreground">
                      {versions.length} {versions.length === 1 ? "capture" : "captures"} · latest{" "}
                      <Ago value={latest.fetched_at} />
                    </div>
                  </div>
                  <div className="flex items-center gap-1.5">
                    {latest.required_tag && (
                      <span className="rounded bg-muted px-1.5 py-0.5 font-mono text-[11px]">
                        {latest.required_tag}
                      </span>
                    )}
                    <ChangeBadge page={latest} />
                    <Button size="xs" variant="ghost" onClick={() => viewPage(latest)}>
                      <Eye /> View
                    </Button>
                    {latest.previous_page_id && (
                      <Button size="xs" variant="ghost" onClick={() => diffPage(latest)}>
                        <GitCompareArrows /> Diff
                      </Button>
                    )}
                  </div>
                </div>
              </div>
            );
          })}
        </div>
      ) : (
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>Page</TableHead>
              <TableHead>Change</TableHead>
              <TableHead>Hash delta</TableHead>
              <TableHead>Job</TableHead>
              <TableHead className="text-right">Size</TableHead>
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
                  <TableCell className="max-w-sm">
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
                    <ChangeBadge page={p} />
                  </TableCell>
                  <TableCell className="mono text-xs" title={p.content_hash ?? undefined}>
                    {p.previous_hash && p.changed
                      ? `${shortHash(p.previous_hash)} → ${p.content_hash ? shortHash(p.content_hash) : "—"}`
                      : p.content_hash
                        ? shortHash(p.content_hash)
                        : "—"}
                  </TableCell>
                  <TableCell className="mono text-xs">
                    <Link to={`/jobs/${p.job_id}`} className="underline underline-offset-4">
                      {p.job_id.slice(0, 8)}
                    </Link>
                  </TableCell>
                  <TableCell className="text-right tabular-nums">{bytes(p.size_bytes)}</TableCell>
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
                        title="Preview content"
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
    </Section>
  );
}

function StartJobSection({ source, targets }: { source: Source; targets: StorageTarget[] }) {
  const navigate = useNavigate();
  const [jobName, setJobName] = useState("");
  const [text, setText] = useState("");
  const [paramsText, setParamsText] = useState("");
  const [exportFmt, setExportFmt] = useState<string>("none");
  const [changedOnly, setChangedOnly] = useState(false);
  const [unwrapJson, setUnwrapJson] = useState(false);
  const [storageTargetId, setStorageTargetId] = useState<string>("none");
  const [webhookUrl, setWebhookUrl] = useState("");
  const [webhookSecret, setWebhookSecret] = useState("");
  const [importingSeeds, setImportingSeeds] = useState(false);
  const [now, setNow] = useState(true);
  const [problems, setProblems] = useState<string[]>([]);
  const { busy, run } = useAction();
  const urls = text.split("\n").map((l) => l.trim()).filter(Boolean);
  const unique = new Set(urls).size;
  const activeTargets = targets.filter((t) => !t.archived_at);
  const targetItems: Record<string, string> = {
    none: "Server default",
    ...Object.fromEntries(activeTargets.map((t) => [t.id, `${t.name} (${t.bucket})`])),
  };

  async function submit(event: FormEvent) {
    event.preventDefault();
    setProblems([]);
    let parameters: Record<string, unknown> | undefined;
    if (paramsText.trim()) {
      try {
        const parsed = JSON.parse(paramsText);
        if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
          setProblems(["Parameters must be a JSON object."]);
          return;
        }
        parameters = parsed as Record<string, unknown>;
      } catch {
        setProblems(["Parameters must be valid JSON."]);
        return;
      }
    }
    const job = await run(async () => {
      try {
        return await api<Job>("POST", "/jobs", {
          source_id: source.id,
          urls,
          start: now,
          ...(jobName.trim() ? { name: jobName.trim() } : {}),
          ...(parameters ? { parameters } : {}),
          ...(exportFmt !== "none"
            ? {
                on_complete_export_format: exportFmt,
                on_complete_changed_only: changedOnly,
                on_complete_unwrap_json: unwrapJson,
              }
            : {}),
          ...(storageTargetId !== "none" ? { on_complete_storage_target_id: storageTargetId } : {}),
          ...(webhookUrl.trim() ? { on_complete_webhook_url: webhookUrl.trim() } : {}),
          ...(webhookUrl.trim() && webhookSecret.trim()
            ? { on_complete_webhook_secret: webhookSecret.trim() }
            : {}),
        });
      } catch (problem) {
        const fields = fieldProblems(problem);
        if (fields.length) setProblems(fields);
        throw problem;
      }
    }, now ? "Job started." : "Job saved, ready to start.");
    if (job) navigate(`/jobs/${job.id}`);
  }

  return (
    <Section
      title="Start a job"
      description="One address per line. Each page runs once inside its container sandbox; failed pages are not retried automatically."
      actions={
        <WriteButton
          type="button"
          variant="outline"
          size="sm"
          disabled={!source.instruction}
          onClick={() => setImportingSeeds(true)}
        >
          <Rss className="size-3.5" /> Import sitemap / RSS
        </WriteButton>
      }
    >
      <form onSubmit={submit} className="grid max-w-2xl gap-3">
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="job-name" className="text-xs text-muted-foreground">
            Job name (optional)
          </Label>
          <Input
            id="job-name"
            value={jobName}
            onChange={(e) => setJobName(e.target.value)}
            placeholder={`e.g. ${source.name} seed crawl`}
            maxLength={200}
            disabled={!source.instruction}
          />
        </div>
        <Textarea
          aria-label="Pages to fetch, one address per line"
          value={text}
          onChange={(e) => setText(e.target.value)}
          placeholder={`${source.base_url.replace(/\/$/, "")}/page/1/\n${source.base_url.replace(/\/$/, "")}/page/2/`}
          spellCheck={false}
          className="min-h-28 font-mono text-xs"
          disabled={!source.instruction}
        />
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="job-parameters" className="text-xs text-muted-foreground">
            Run parameter overrides (optional JSON object merged over source parameters)
          </Label>
          <Textarea
            id="job-parameters"
            value={paramsText}
            onChange={(e) => setParamsText(e.target.value)}
            placeholder='{"page": 1}'
            spellCheck={false}
            className="min-h-14 font-mono text-xs"
            disabled={!source.instruction}
          />
        </div>
        <div className="grid gap-3 sm:grid-cols-2">
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="on-complete-export" className="text-xs text-muted-foreground">
              Auto-export on finish
            </Label>
            <Select
              items={{ none: "Off", jsonl: "JSONL archive", zip: "ZIP archive", csv: "CSV spreadsheet" }}
              value={exportFmt}
              onValueChange={(v) => v && setExportFmt(v as string)}
              disabled={!source.instruction}
            >
              <SelectTrigger id="on-complete-export" className="h-8 text-xs">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="none">Off</SelectItem>
                <SelectItem value="jsonl">JSONL archive</SelectItem>
                <SelectItem value="zip">ZIP archive</SelectItem>
                <SelectItem value="csv">CSV spreadsheet</SelectItem>
              </SelectContent>
            </Select>
            {exportFmt !== "none" && (
              <div className="flex flex-wrap gap-3 pt-1 text-xs">
                <label className="flex items-center gap-1.5">
                  <Checkbox checked={changedOnly} onCheckedChange={(v) => setChangedOnly(Boolean(v))} />
                  <span>Changed only</span>
                </label>
                <label className="flex items-center gap-1.5">
                  <Checkbox checked={unwrapJson} onCheckedChange={(v) => setUnwrapJson(Boolean(v))} />
                  <span>Unwrap JSON items</span>
                </label>
              </div>
            )}
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="on-complete-target" className="text-xs text-muted-foreground">
              Export storage target
            </Label>
            <Select
              items={targetItems}
              value={storageTargetId}
              onValueChange={(v) => v && setStorageTargetId(v as string)}
              disabled={!source.instruction}
            >
              <SelectTrigger id="on-complete-target" className="h-8 text-xs">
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
            <Label htmlFor="on-complete-webhook" className="text-xs text-muted-foreground">
              Completion webhook URL (optional)
            </Label>
            <Input
              id="on-complete-webhook"
              type="url"
              value={webhookUrl}
              onChange={(e) => setWebhookUrl(e.target.value)}
              placeholder="https://api.example.com/ingest"
              className="h-8 text-xs"
              disabled={!source.instruction}
            />
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="on-complete-wh-secret" className="text-xs text-muted-foreground">
              Webhook signing secret (optional)
            </Label>
            <Input
              id="on-complete-wh-secret"
              type="password"
              value={webhookSecret}
              onChange={(e) => setWebhookSecret(e.target.value)}
              placeholder="whsec_..."
              className="h-8 text-xs"
              disabled={!source.instruction || !webhookUrl.trim()}
            />
          </div>
        </div>
        {problems.map((p) => (
          <p key={p} role="alert" className="text-sm text-bad">
            {p}
          </p>
        ))}
        <div className="flex flex-wrap items-center gap-x-6 gap-y-3">
          <label className="flex items-center gap-2 text-sm">
            <Switch checked={now} onCheckedChange={setNow} aria-label="Start right away" />
            Start right away
          </label>
          <WriteButton type="submit" disabled={busy || unique === 0 || !source.instruction}>
            {now ? "Start a job" : "Save job"} ({plural(unique, "page")})
          </WriteButton>
          {!source.instruction && <span className="text-sm text-muted-foreground">Choose a script first.</span>}
        </div>
      </form>
      <SeedImporterDialog
        open={importingSeeds}
        onOpenChange={setImportingSeeds}
        defaultFeedUrl={`${source.base_url.replace(/\/$/, "")}/sitemap.xml`}
        onImport={(incoming) => setText((prev) => mergeUrlLines(prev, incoming))}
      />
    </Section>
  );
}

function EditDialog({
  source,
  open,
  onOpenChange,
  onSaved,
}: {
  source: Source;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onSaved: () => void;
}) {
  const [problems, setProblems] = useState<string[]>([]);
  const { busy, run } = useAction();

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    setProblems([]);
    const body: Record<string, string> = {};
    const name = String(form.get("name")).trim();
    const baseUrl = String(form.get("base_url")).trim();
    if (name && name !== source.name) body.name = name;
    if (baseUrl && baseUrl !== source.base_url) body.base_url = baseUrl;
    if (Object.keys(body).length === 0) {
      onOpenChange(false);
      return;
    }
    try {
      await api("PATCH", `/sources/${source.id}`, body);
      toast.done("Saved.");
      onSaved();
      onOpenChange(false);
    } catch (problem) {
      const fields = fieldProblems(problem);
      setProblems(fields.length ? fields : [errorText(problem)]);
    }
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-md">
        <form onSubmit={submit} className="grid gap-4">
          <DialogHeader>
            <DialogTitle>Edit details</DialogTitle>
            <DialogDescription>Changing the address does not move jobs that already exist.</DialogDescription>
          </DialogHeader>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="edit-name">Name</Label>
            <Input id="edit-name" name="name" defaultValue={source.name} maxLength={200} required />
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="edit-url">Site address</Label>
            <Input id="edit-url" name="base_url" defaultValue={source.base_url} required />
          </div>
          {problems.map((p) => (
            <p key={p} role="alert" className="text-sm text-bad">
              {p}
            </p>
          ))}
          <DialogFooter>
            <Button type="submit" disabled={busy}>
              Save changes
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function SchedulesSection({
  source,
  targets,
  schedules,
  licensed,
  onChanged,
}: {
  source: Source;
  targets: StorageTarget[];
  schedules: JobSchedule[];
  licensed: boolean;
  onChanged: () => void;
}) {
  const readOnly = useReadOnly();
  const [formOpen, setFormOpen] = useState(false);
  const [editing, setEditing] = useState<JobSchedule | null>(null);
  const [historyFor, setHistoryFor] = useState<JobSchedule | null>(null);

  return (
    <Section
      title="Schedules"
      description="Run this source automatically on a timezone-aware cron or interval schedule."
      actions={
        !readOnly &&
        licensed && (
          <WriteButton
            variant="outline"
            size="sm"
            onClick={() => {
              setEditing(null);
              setFormOpen(true);
            }}
          >
            <Plus /> Add schedule
          </WriteButton>
        )
      }
    >
      {!licensed ? (
        <ProScheduleNotice />
      ) : schedules.length === 0 ? (
        <p className="text-sm text-muted-foreground">No recurring schedules configured.</p>
      ) : (
        <SchedulesTable
          schedules={schedules}
          sources={[source]}
          readOnly={readOnly}
          onChanged={onChanged}
          onEdit={(s) => {
            setEditing(s);
            setFormOpen(true);
          }}
          onHistory={(s) => setHistoryFor(s)}
        />
      )}
      {licensed && (
        <>
          <ScheduleFormDialog
            sources={[source]}
            fixedSourceId={source.id}
            targets={targets}
            editing={editing}
            open={formOpen}
            onOpenChange={setFormOpen}
            onSaved={onChanged}
          />
          <ScheduleRunsDialog schedule={historyFor} onOpenChange={(o) => !o && setHistoryFor(null)} />
        </>
      )}
    </Section>
  );
}
