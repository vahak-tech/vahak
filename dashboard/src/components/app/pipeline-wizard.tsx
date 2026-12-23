import { useEffect, useState } from "react";
import { Link, useNavigate } from "react-router";
import { ArrowLeft, ArrowRight, Check, Rss, Sparkles } from "lucide-react";
import { CopyButton } from "@/components/app/helpers";
import { ParamsForm } from "@/components/app/params-form";
import { mergeUrlLines, SeedImporterDialog } from "@/components/app/seed-importer";
import { BlockPolicyField } from "@/components/app/source-fields";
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
import { Textarea } from "@/components/ui/textarea";
import {
  api,
  errorText,
  fieldProblems,
  type Bundle,
  type BundleRecipe,
  type Job,
  type Source,
  type StorageTarget,
} from "@/lib/api";
import { useQuery } from "@/lib/query";
import { useSession } from "@/lib/session";
import { toast } from "@/lib/toast";
import { hostOf, plural } from "@/lib/utils";

const STEPS = [
  "1. Source",
  "2. Script & Recipe",
  "3. Seeds & Cadence",
  "4. Sinks & Alerts",
] as const;

export function PipelineWizardDialog({
  open,
  onOpenChange,
  bundles,
  onCreated,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  bundles: Bundle[];
  onCreated: () => void;
}) {
  const navigate = useNavigate();
  const { me } = useSession();
  const scheduledLicensed = Boolean(me.entitlements?.features.scheduled_jobs);
  const alertsLicensed = Boolean(me.entitlements?.features.alerts_webhooks);

  const { data: extra } = useQuery(
    open ? "pipeline-wizard-extras" : "pipeline-wizard-idle",
    async () => {
      if (!open) return { recipes: [] as BundleRecipe[], targets: [] as StorageTarget[] };
      const [rec, tgt] = await Promise.all([
        api<{ recipes: BundleRecipe[] }>("GET", "/bundles/recipes"),
        api<{ targets: StorageTarget[] }>("GET", "/storage-targets"),
      ]);
      return { recipes: rec.recipes, targets: tgt.targets };
    },
  );
  const recipes = extra?.recipes ?? [];
  const targets = (extra?.targets ?? []).filter((t) => !t.archived_at);

  const [step, setStep] = useState(0);
  const [busy, setBusy] = useState(false);
  const [problems, setProblems] = useState<string[]>([]);

  // Step 1: Source
  const [name, setName] = useState("");
  const [baseUrl, setBaseUrl] = useState("");
  const [policy, setPolicy] = useState("auto");
  const [intervalMs, setIntervalMs] = useState("2000");

  // Step 2: Script & Recipe
  const [bundleId, setBundleId] = useState<string>("none");
  const [params, setParams] = useState<Record<string, unknown>>({});

  // Step 3: Seeds & Cadence
  const [urlsText, setUrlsText] = useState("");
  const [importingSeeds, setImportingSeeds] = useState(false);
  const [execMode, setExecMode] = useState<"job" | "schedule">("job");
  const [startNow, setStartNow] = useState(true);
  const [schedName, setSchedName] = useState("");
  const [schedKind, setSchedKind] = useState<"cron" | "interval">("cron");
  const [cronExpr, setCronExpr] = useState("0 * * * *");
  const [intervalSec, setIntervalSec] = useState("3600");
  const [timezone, setTimezone] = useState("UTC");

  // Step 4: Sinks & Alerts
  const [exportFmt, setExportFmt] = useState("none");
  const [changedOnly, setChangedOnly] = useState(false);
  const [unwrapJson, setUnwrapJson] = useState(false);
  const [targetTagsText, setTargetTagsText] = useState("");
  const [fanoutMode, setFanoutMode] = useState<"any_one" | "per_tag">("any_one");
  const [storageTargetId, setStorageTargetId] = useState("none");
  const [webhookUrl, setWebhookUrl] = useState("");
  const [createAlert, setCreateAlert] = useState(false);
  const [alertKind, setAlertKind] = useState<"webhook" | "slack" | "discord">("webhook");
  const [alertUrl, setAlertUrl] = useState("");

  useEffect(() => {
    if (open) {
      setStep(0);
      setProblems([]);
      setName("");
      setBaseUrl("");
      setPolicy("auto");
      setIntervalMs("2000");
      setBundleId(bundles[0]?.id ?? "none");
      setParams({});
      setUrlsText("");
      setExecMode("job");
      setStartNow(true);
      setSchedName("");
      setSchedKind("cron");
      setCronExpr("0 * * * *");
      setIntervalSec("3600");
      setTimezone("UTC");
      setExportFmt("none");
      setStorageTargetId("none");
      setWebhookUrl("");
      setCreateAlert(false);
      setAlertKind("webhook");
      setAlertUrl("");
    }
  }, [open, bundles]);

  const selectedBundle = bundles.find((b) => b.id === bundleId) ?? null;

  const parsedUrls = urlsText
    .split("\n")
    .map((l) => l.trim())
    .filter(Boolean);

  const bundleItems: Record<string, string> = {
    none: "Attach script later",
    ...Object.fromEntries(bundles.map((b) => [b.id, `${b.name} v${b.version}`])),
  };
  const targetItems: Record<string, string> = {
    none: "Server default",
    ...Object.fromEntries(targets.map((t) => [t.id, `${t.name} (${t.bucket})`])),
  };

  function validateStep(current: number): boolean {
    setProblems([]);
    if (current === 0) {
      const probs: string[] = [];
      if (!name.trim()) probs.push("Give this source a name.");
      if (!baseUrl.trim()) probs.push("Provide the site's base URL.");
      else if (!/^https?:\/\/\S+$/i.test(baseUrl.trim())) {
        probs.push("Base URL must start with http:// or https://.");
      }
      if (probs.length) {
        setProblems(probs);
        return false;
      }
    }
    if (current === 2 && execMode === "job" && bundleId === "none" && parsedUrls.length > 0) {
      setProblems([
        "Select a signed bundle in Step 2 to run these URLs as a job, or clear the seed URLs to save the source only.",
      ]);
      return false;
    }
    if (current === 2 && execMode === "schedule" && scheduledLicensed && parsedUrls.length === 0) {
      setProblems(["Add at least one seed URL for a recurring schedule."]);
      return false;
    }
    return true;
  }

  async function submitPipeline() {
    setBusy(true);
    setProblems([]);
    try {
      const createdSource = await api<Source>("POST", "/sources", {
        name: name.trim(),
        base_url: baseUrl.trim(),
        block_policy: policy,
        target_tags: targetTagsText
          .split(",")
          .map((t) => t.trim().toLowerCase())
          .filter(Boolean),
        fanout_mode: fanoutMode,
      });

      const ms = Number(intervalMs);
      if (Number.isFinite(ms) && ms >= 0 && ms !== 2000) {
        await api("POST", `/sources/${createdSource.id}/rate-rules`, {
          scope: "domain",
          name: hostOf(baseUrl.trim()),
          min_interval_ms: ms,
          max_concurrency: 1,
        });
      }

      if (bundleId !== "none") {
        await api("PATCH", `/sources/${createdSource.id}`, { bundle_id: bundleId, params });
      }

      if (alertsLicensed && createAlert && alertUrl.trim()) {
        await api("POST", "/alerts", {
          name: `${name.trim()} alerts`,
          kind: alertKind,
          source_id: createdSource.id,
          events: ["job_failed", "page_changed", "schedule_failed"],
          endpoint_url: alertUrl.trim(),
        });
      }

      if (execMode === "schedule" && scheduledLicensed) {
        await api("POST", "/schedules", {
          source_id: createdSource.id,
          name: schedName.trim() || `${name.trim()} schedule`,
          kind: schedKind,
          cron_expr: schedKind === "cron" ? cronExpr.trim() : null,
          interval_seconds: schedKind === "interval" ? Math.max(60, Number(intervalSec) || 3600) : null,
          timezone: timezone.trim() || "UTC",
          urls: parsedUrls,
          parameters: params,
          on_complete_export_format: exportFmt !== "none" ? exportFmt : null,
          on_complete_changed_only: changedOnly,
          on_complete_unwrap_json: unwrapJson,
          on_complete_storage_target_id: storageTargetId !== "none" ? storageTargetId : null,
          on_complete_webhook_url: webhookUrl.trim() || null,
        });
        toast.done(`Pipeline & schedule created for ${createdSource.name}.`);
        onCreated();
        onOpenChange(false);
        navigate(`/sources/${createdSource.id}`);
        return;
      }

      if (execMode === "job" && bundleId !== "none" && parsedUrls.length > 0) {
        const job = await api<Job>("POST", "/jobs", {
          source_id: createdSource.id,
          urls: parsedUrls,
          start: startNow,
          parameters: params,
          ...(exportFmt !== "none"
            ? {
                on_complete_export_format: exportFmt,
                on_complete_changed_only: changedOnly,
                on_complete_unwrap_json: unwrapJson,
              }
            : {}),
          ...(storageTargetId !== "none" ? { on_complete_storage_target_id: storageTargetId } : {}),
          ...(webhookUrl.trim() ? { on_complete_webhook_url: webhookUrl.trim() } : {}),
        });
        toast.done(`Pipeline created for ${createdSource.name}.`);
        onCreated();
        onOpenChange(false);
        navigate(`/jobs/${job.id}`);
        return;
      }

      toast.done(`Created source ${createdSource.name}.`);
      onCreated();
      onOpenChange(false);
      navigate(`/sources/${createdSource.id}`);
    } catch (problem) {
      const fields = fieldProblems(problem);
      setProblems(fields.length ? fields : [errorText(problem)]);
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <Sparkles className="size-4" /> New Pipeline Wizard
          </DialogTitle>
          <DialogDescription>
            Chain Source setup, signed Script/Recipe selection, Seed discovery, Cadence, and Completion Sinks in one guided flow.
          </DialogDescription>
        </DialogHeader>

        <div className="grid grid-cols-2 gap-1.5 sm:grid-cols-4">
          {STEPS.map((label, idx) => (
            <button
              key={label}
              type="button"
              onClick={() => {
                if (idx < step || validateStep(step)) setStep(idx);
              }}
              className={`rounded-md border px-2.5 py-1.5 text-left text-xs transition-colors ${
                idx === step
                  ? "border-primary bg-primary/10 font-medium text-foreground"
                  : idx < step
                    ? "border-border bg-muted/40 text-foreground"
                    : "border-border text-muted-foreground"
              }`}
            >
              <span className="inline-flex items-center gap-1">
                {idx < step && <Check className="size-3 text-good" />}
                {label}
              </span>
            </button>
          ))}
        </div>

        {step === 0 && (
          <div className="grid gap-3">
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="wiz-name">Source name</Label>
              <Input
                id="wiz-name"
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder="Acme Documentation"
                autoFocus
              />
            </div>
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="wiz-url">Site base URL</Label>
              <Input
                id="wiz-url"
                value={baseUrl}
                onChange={(e) => setBaseUrl(e.target.value)}
                placeholder="https://docs.example.com"
              />
            </div>
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="wiz-interval">Polite request interval (ms)</Label>
              <Input
                id="wiz-interval"
                type="number"
                min={0}
                value={intervalMs}
                onChange={(e) => setIntervalMs(e.target.value)}
              />
            </div>
            <BlockPolicyField value={policy} onChange={setPolicy} />
          </div>
        )}

        {step === 1 && (
          <div className="grid gap-4">
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="wiz-bundle">Signed script bundle</Label>
              <Select
                items={bundleItems}
                value={bundleId}
                onValueChange={(v) => {
                  if (v) {
                    setBundleId(v);
                    setParams({});
                  }
                }}
              >
                <SelectTrigger id="wiz-bundle">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="none">Attach script later</SelectItem>
                  {bundles.map((b) => (
                    <SelectItem key={b.id} value={b.id}>
                      {b.name} v{b.version}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
              {bundles.length === 0 && (
                <p className="text-xs text-muted-foreground">
                  No signed bundles uploaded yet. Use a starter recipe below, run <code>vahak bundle push .</code>{" "}
                  (or <code>vahak bundle sign .</code>), and manage scripts on{" "}
                  <Link to="/bundles" onClick={() => onOpenChange(false)} className="underline underline-offset-4">
                    Bundles
                  </Link>
                  .
                </p>
              )}
            </div>

            {selectedBundle && (
              <div className="space-y-1.5 rounded-md border border-border p-3">
                <Label>Run parameters (optional)</Label>
                <ParamsForm
                  schema={selectedBundle.manifest.parameters_schema}
                  value={params}
                  onChange={setParams}
                />
              </div>
            )}

            {recipes.length > 0 && (
              <div className="space-y-2">
                <p className="text-xs font-medium text-muted-foreground">Starter Recipes CLI quick-start</p>
                <div className="grid max-h-52 gap-2 overflow-y-auto pr-1 sm:grid-cols-2">
                  {recipes.map((r) => (
                    <div key={r.id} className="rounded-md border p-2.5 text-xs">
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-medium">{r.title}</span>
                        <StatusBadge
                          value={r.runtime === "browser" ? "live" : "ok"}
                          label={r.runtime === "browser" ? "Chromium" : "Standard"}
                        />
                      </div>
                      <p className="mt-1 text-muted-foreground">{r.summary}</p>
                      <div className="mt-2 flex items-center justify-between gap-2 rounded bg-muted/60 px-2 py-1 font-mono text-[11px]">
                        <span className="truncate">vahak bundle init {r.id}</span>
                        <CopyButton text={`vahak bundle init ${r.id}`} />
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            )}
          </div>
        )}

        {step === 2 && (
          <div className="grid gap-3">
            <div className="flex flex-col gap-1.5">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <Label htmlFor="wiz-urls">Seed URLs (one per line)</Label>
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  onClick={() => setImportingSeeds(true)}
                >
                  <Rss className="size-3.5" /> Import sitemap / RSS
                </Button>
              </div>
              <Textarea
                id="wiz-urls"
                value={urlsText}
                onChange={(e) => setUrlsText(e.target.value)}
                placeholder={`${baseUrl.replace(/\/$/, "") || "https://docs.example.com"}/page/1`}
                spellCheck={false}
                className="min-h-24 font-mono text-xs"
              />
            </div>

            <div className="flex flex-wrap gap-2">
              <Button
                type="button"
                size="sm"
                variant={execMode === "job" ? "secondary" : "outline"}
                onClick={() => setExecMode("job")}
              >
                One-off Job
              </Button>
              <Button
                type="button"
                size="sm"
                variant={execMode === "schedule" ? "secondary" : "outline"}
                disabled={!scheduledLicensed}
                onClick={() => setExecMode("schedule")}
              >
                Recurring Schedule {!scheduledLicensed && "(Pro)"}
              </Button>
            </div>

            {execMode === "job" ? (
              <label className="flex items-center gap-2 text-sm">
                <Switch checked={startNow} onCheckedChange={setStartNow} />
                Start job immediately after creation ({plural(parsedUrls.length, "page")})
              </label>
            ) : (
              <div className="grid gap-3 sm:grid-cols-2">
                <div className="flex flex-col gap-1.5">
                  <Label htmlFor="wiz-sched-name">Schedule name</Label>
                  <Input
                    id="wiz-sched-name"
                    value={schedName}
                    onChange={(e) => setSchedName(e.target.value)}
                    placeholder={`${name || "Docs"} hourly sync`}
                  />
                </div>
                <div className="flex flex-col gap-1.5">
                  <Label htmlFor="wiz-sched-kind">Cadence mode</Label>
                  <Select
                    items={{ cron: "Cron", interval: "Interval (seconds)" }}
                    value={schedKind}
                    onValueChange={(v) => v && setSchedKind(v as "cron" | "interval")}
                  >
                    <SelectTrigger id="wiz-sched-kind">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="cron">Cron</SelectItem>
                      <SelectItem value="interval">Interval (seconds)</SelectItem>
                    </SelectContent>
                  </Select>
                </div>
                <div className="flex flex-col gap-1.5">
                  <Label htmlFor="wiz-sched-cadence">
                    {schedKind === "cron" ? "Cron expression" : "Interval (seconds)"}
                  </Label>
                  {schedKind === "cron" ? (
                    <Input
                      id="wiz-sched-cadence"
                      value={cronExpr}
                      onChange={(e) => setCronExpr(e.target.value)}
                      className="font-mono text-xs"
                    />
                  ) : (
                    <Input
                      id="wiz-sched-cadence"
                      type="number"
                      min={60}
                      value={intervalSec}
                      onChange={(e) => setIntervalSec(e.target.value)}
                    />
                  )}
                </div>
                <div className="flex flex-col gap-1.5">
                  <Label htmlFor="wiz-sched-tz">Timezone (IANA)</Label>
                  <Input
                    id="wiz-sched-tz"
                    value={timezone}
                    onChange={(e) => setTimezone(e.target.value)}
                    placeholder="UTC"
                  />
                </div>
              </div>
            )}
          </div>
        )}

        {step === 3 && (
          <div className="grid gap-4">
            <div className="grid gap-3 sm:grid-cols-2">
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="wiz-export">Auto-export on finish</Label>
                <Select
                  items={{
                    none: "Off",
                    jsonl: "JSONL archive",
                    zip: "ZIP archive",
                    csv: "CSV spreadsheet",
                  }}
                  value={exportFmt}
                  onValueChange={(v) => v && setExportFmt(v)}
                >
                  <SelectTrigger id="wiz-export">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="none">Off</SelectItem>
                    <SelectItem value="jsonl">JSONL archive</SelectItem>
                    <SelectItem value="zip">ZIP archive</SelectItem>
                    <SelectItem value="csv">CSV spreadsheet</SelectItem>
                  </SelectContent>
                </Select>
              </div>
              <div className="flex flex-col gap-2 sm:col-span-2">
                <div className="grid gap-3 sm:grid-cols-2">
                  <div className="flex flex-col gap-1.5">
                    <Label htmlFor="wiz-tags">Target device tags (optional)</Label>
                    <Input
                      id="wiz-tags"
                      placeholder="us-east, eu-west"
                      value={targetTagsText}
                      onChange={(e) => setTargetTagsText(e.target.value)}
                      className="font-mono text-xs"
                    />
                  </div>
                  <div className="flex flex-col gap-1.5">
                    <Label htmlFor="wiz-fanout">Regional routing</Label>
                    <Select
                      items={{
                        any_one: "Any matching node",
                        per_tag: "Per tag fan-out (matrix)",
                      }}
                      value={fanoutMode}
                      onValueChange={(v) => setFanoutMode((v as "any_one" | "per_tag") || "any_one")}
                    >
                      <SelectTrigger id="wiz-fanout">
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent>
                        <SelectItem value="any_one">Any matching node</SelectItem>
                        <SelectItem value="per_tag">Per tag fan-out (matrix)</SelectItem>
                      </SelectContent>
                    </Select>
                  </div>
                </div>
                {exportFmt !== "none" && (
                  <div className="flex flex-wrap gap-4 text-xs">
                    <label className="flex items-center gap-1.5">
                      <Checkbox
                        checked={changedOnly}
                        onCheckedChange={(v) => setChangedOnly(Boolean(v))}
                      />
                      <span>Export changed pages only</span>
                    </label>
                    <label className="flex items-center gap-1.5">
                      <Checkbox
                        checked={unwrapJson}
                        onCheckedChange={(v) => setUnwrapJson(Boolean(v))}
                      />
                      <span>Unwrap JSON item lists into rows</span>
                    </label>
                  </div>
                )}
              </div>
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="wiz-target">Export storage target</Label>
                <Select
                  items={targetItems}
                  value={storageTargetId}
                  onValueChange={(v) => v && setStorageTargetId(v)}
                >
                  <SelectTrigger id="wiz-target">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="none">Server default</SelectItem>
                    {targets.map((t) => (
                      <SelectItem key={t.id} value={t.id}>
                        {t.name} ({t.bucket})
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
              <div className="flex flex-col gap-1.5 sm:col-span-2">
                <Label htmlFor="wiz-webhook">Completion webhook URL (optional)</Label>
                <Input
                  id="wiz-webhook"
                  type="url"
                  value={webhookUrl}
                  onChange={(e) => setWebhookUrl(e.target.value)}
                  placeholder="https://api.example.com/ingest"
                />
              </div>
            </div>

            {alertsLicensed ? (
              <div className="space-y-3 rounded-md border p-3">
                <label className="flex items-center gap-2 text-sm font-medium">
                  <Checkbox
                    checked={createAlert}
                    onCheckedChange={(v) => setCreateAlert(v === true)}
                  />
                  Attach outbound alert channel for this source
                </label>
                {createAlert && (
                  <div className="grid gap-3 sm:grid-cols-2">
                    <div className="flex flex-col gap-1.5">
                      <Label htmlFor="wiz-alert-kind">Channel type</Label>
                      <Select
                        items={{ webhook: "Signed Webhook", slack: "Slack", discord: "Discord" }}
                        value={alertKind}
                        onValueChange={(v) => v && setAlertKind(v as typeof alertKind)}
                      >
                        <SelectTrigger id="wiz-alert-kind">
                          <SelectValue />
                        </SelectTrigger>
                        <SelectContent>
                          <SelectItem value="webhook">Signed Webhook</SelectItem>
                          <SelectItem value="slack">Slack</SelectItem>
                          <SelectItem value="discord">Discord</SelectItem>
                        </SelectContent>
                      </Select>
                    </div>
                    <div className="flex flex-col gap-1.5">
                      <Label htmlFor="wiz-alert-url">Webhook endpoint URL</Label>
                      <Input
                        id="wiz-alert-url"
                        type="url"
                        value={alertUrl}
                        onChange={(e) => setAlertUrl(e.target.value)}
                        placeholder="https://hooks.slack.com/services/..."
                      />
                    </div>
                  </div>
                )}
              </div>
            ) : (
              <Alert>
                <AlertTitle>Community mode</AlertTitle>
                <AlertDescription>
                  Auto-exports and completion webhooks work on every job. Outbound Slack/Discord/email alert channels unlock with Pro under{" "}
                  <Link to="/license" onClick={() => onOpenChange(false)} className="underline underline-offset-4">
                    License
                  </Link>
                  .
                </AlertDescription>
              </Alert>
            )}
          </div>
        )}

        {problems.map((p) => (
          <p key={p} role="alert" className="text-sm text-bad">
            {p}
          </p>
        ))}

        <DialogFooter className="flex-wrap justify-between gap-2 sm:justify-between">
          <div>
            {step > 0 && (
              <Button type="button" variant="outline" disabled={busy} onClick={() => setStep((s) => s - 1)}>
                <ArrowLeft className="size-3.5" /> Back
              </Button>
            )}
          </div>
          <div className="flex gap-2">
            {step < STEPS.length - 1 ? (
              <Button
                type="button"
                onClick={() => {
                  if (validateStep(step)) setStep((s) => s + 1);
                }}
              >
                Next <ArrowRight className="size-3.5" />
              </Button>
            ) : (
              <Button type="button" disabled={busy} onClick={submitPipeline}>
                {busy ? "Creating..." : "Create pipeline"}
              </Button>
            )}
          </div>
        </DialogFooter>
      </DialogContent>

      <SeedImporterDialog
        open={importingSeeds}
        onOpenChange={setImportingSeeds}
        defaultFeedUrl={baseUrl.trim() ? `${baseUrl.trim().replace(/\/$/, "")}/sitemap.xml` : ""}
        onImport={(incoming) => setUrlsText((prev) => mergeUrlLines(prev, incoming))}
      />
    </Dialog>
  );
}
