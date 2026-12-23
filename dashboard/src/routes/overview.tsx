import { Link } from "react-router";
import { CheckCircle2, ChevronRight, Circle, TriangleAlert } from "lucide-react";
import { Ago } from "@/components/app/helpers";
import { JobRowIdentity } from "@/components/app/job-identity";
import { ErrorState, Figure, LoadingRows, PageHeader, Section } from "@/components/app/page";
import { StatusBadge } from "@/components/app/status";
import { CountBar } from "@/components/app/visuals";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import {
  api,
  type Bundle,
  type Device,
  type HostState,
  type Job,
  type PairingRequest,
  type Source,
  type TrailEvent,
} from "@/lib/api";
import { EVENT_MEANING, WORTH_A_LOOK } from "@/lib/meanings";
import { isType, useQuery } from "@/lib/query";
import { useSession } from "@/lib/session";
import { cn, hostOf, plural, words } from "@/lib/utils";
import { expiry } from "./bundles";
import { detailText, objectLink } from "./events";

type Item = { key: string; tone: "bad" | "warn"; text: string; to: string; action: string };

const DAY = 86_400_000;

export function Overview() {
  const { me } = useSession();
  const { data, error, loading, reload } = useQuery(
    "overview",
    async () => {
      const [devices, requests, jobs, hosts, sources, bundles, trail] = await Promise.all([
        api<{ devices: Device[] }>("GET", "/devices"),
        api<{ requests: PairingRequest[] }>("GET", "/pairing-requests"),
        api<{ jobs: Job[] }>("GET", "/jobs"),
        api<{ entries: HostState[] }>("GET", "/rate-state"),
        api<{ sources: Source[] }>("GET", "/sources"),
        api<{ bundles: Bundle[] }>("GET", "/bundles"),
        api<{ events: TrailEvent[] }>("GET", "/trail"),
      ]);
      return {
        devices: devices.devices,
        requests: requests.requests,
        jobs: jobs.jobs,
        hosts: hosts.entries,
        sources: sources.sources,
        bundles: bundles.bundles,
        events: trail.events,
      };
    },
    { on: isType("device", "pairing_request", "job", "source", "bundle", "host"), every: 30_000, pollWhenLive: true },
  );

  if (error && !data) {
    return (
      <>
        <PageHeader title="Overview" />
        <ErrorState error={error} retry={reload} />
      </>
    );
  }
  if (loading || !data) {
    return (
      <>
        <PageHeader title="Overview" />
        <LoadingRows rows={5} />
      </>
    );
  }

  const { devices, requests, jobs, hosts, sources, bundles, events } = data;
  const paired = devices.filter((d) => d.status === "paired");
  const online = paired.filter((d) => d.online);
  const usable = online.filter((d) => !d.paused && d.sandbox_status === "ok");
  const active = jobs.filter((j) => ["queued", "running", "paused"].includes(j.status));
  const stalled = jobs.filter(
    (j) => ["queued", "running"].includes(j.status) && (j.counts.pending ?? 0) + (j.counts.running ?? 0) > 0,
  );
  const decide = jobs.filter((j) => j.status === "partially_completed");
  const fetched = jobs.reduce((n, j) => n + j.total_pages, 0);
  const working = paired.filter((d) => d.current);
  const recentLoud = events.filter(
    (e) => WORTH_A_LOOK.has(e.action) && e.action !== "login_failed" && Date.now() - Date.parse(e.at) < DAY,
  );

  const items: Item[] = [];
  if (requests.length)
    items.push({
      key: "requests",
      tone: "warn",
      text: `${plural(requests.length, "device")} waiting for your approval`,
      to: "/devices",
      action: "Review",
    });
  for (const d of paired.filter((x) => x.sandbox_status && x.sandbox_status !== "ok"))
    items.push({
      key: `sandbox:${d.id}`,
      tone: "bad",
      text: `${d.name} reports sandbox “${words(d.sandbox_status!)}” and is given no work`,
      to: `/devices/${d.id}`,
      action: "Open",
    });
  if (stalled.length && usable.length === 0)
    items.push({
      key: "stalled",
      tone: "warn",
      text: `${plural(stalled.length, "job")} waiting, and no device can take pages right now`,
      to: "/devices",
      action: "See devices",
    });
  if (hosts.length)
    items.push({
      key: "hosts",
      tone: hosts.some((h) => h.state === "blocked") ? "bad" : "warn",
      text: `${hosts.map((h) => h.host).filter((h, i, a) => a.indexOf(h) === i).join(", ")} ${hosts.some((h) => h.state === "blocked") ? "blocked a device" : "asked a device to slow down"}`,
      to: "/hosts",
      action: "See hosts",
    });
  if (decide.length)
    items.push({
      key: "decide",
      tone: "warn",
      text: `${plural(decide.length, "job")} with failed pages waiting for your decision`,
      to: `/jobs/${decide[0].id}`,
      action: decide.length === 1 ? "Open" : "Open the newest",
    });
  for (const b of bundles) {
    const state = expiry(b.expires_at);
    if (state === "expired" || state === "soon")
      items.push({
        key: `bundle:${b.id}`,
        tone: state === "expired" ? "bad" : "warn",
        text: `${b.name} v${b.version} ${state === "expired" ? "has expired" : "expires within a week"}`,
        to: `/bundles/${b.id}`,
        action: "Open",
      });
  }
  const noScript = sources.filter((s) => !s.instruction);
  if (noScript.length)
    items.push({
      key: "noscript",
      tone: "warn",
      text: `${plural(noScript.length, "source")} without a script`,
      to: `/sources/${noScript[0].id}`,
      action: "Choose one",
    });
  if (!me.pilot_key_fingerprint)
    items.push({
      key: "nokey",
      tone: "bad",
      text: "This server has no signing key, so it cannot sign scripts",
      to: "/bundles",
      action: "See bundles",
    });
  if (recentLoud.length)
    items.push({
      key: "events",
      tone: "warn",
      text: `${plural(recentLoud.length, "event")} worth a look in the last day`,
      to: "/events",
      action: "Read",
    });

  const needsOnboarding =
    !me.pilot_key_fingerprint ||
    paired.length === 0 ||
    bundles.length === 0 ||
    sources.length === 0 ||
    jobs.length === 0;

  const setupSteps = [
    {
      done: Boolean(me.pilot_key_fingerprint),
      label: "Signing key configured",
      hint: "Run `vahak keys generate` (or `vahak keys install`) on the server.",
      to: "/bundles",
      cta: "View key",
    },
    {
      done: paired.length > 0,
      label: "Pair a Vahan worker",
      hint: "Generate a pairing code and run `vahan pair` on a worker host.",
      to: "/devices",
      cta: "Add device",
    },
    {
      done: bundles.length > 0,
      label: "Upload or push a signed bundle",
      hint: "Scaffold a starter recipe (`vahak bundle init`) and push (`vahak bundle push`).",
      to: "/bundles",
      cta: "Browse recipes",
    },
    {
      done: sources.length > 0 && jobs.length > 0,
      label: "Create a Source & run your first job",
      hint: "Connect a site URL to a bundle, import seeds, and launch a run.",
      to: "/sources",
      cta: "Go to sources",
    },
  ];

  return (
    <>
      <PageHeader
        title="Overview"
        description={`${me.org.name}. What is running, what is waiting on you, and what changed.`}
      />

      {needsOnboarding && (
        <section aria-labelledby="onboarding" className="mb-8">
          <div className="mb-3 flex items-baseline justify-between gap-2">
            <h2 id="onboarding" className="text-base font-semibold">
              Get started
            </h2>
            <span className="text-xs text-muted-foreground">
              {setupSteps.filter((s) => s.done).length} of {setupSteps.length} complete
            </span>
          </div>
          <ul className="divide-y divide-border overflow-hidden rounded-lg border border-border">
            {setupSteps.map((step) => (
              <li key={step.label}>
                <Link
                  to={step.to}
                  className="flex items-center gap-3 bg-card px-4 py-3 text-sm transition-colors hover:bg-accent"
                >
                  {step.done ? (
                    <CheckCircle2 aria-hidden className="size-4 shrink-0 text-good" />
                  ) : (
                    <Circle aria-hidden className="size-4 shrink-0 text-muted-foreground" />
                  )}
                  <div className="min-w-0 flex-1">
                    <div className={cn("font-medium", step.done && "text-muted-foreground line-through")}>
                      {step.label}
                    </div>
                    {!step.done && <div className="text-xs text-muted-foreground">{step.hint}</div>}
                  </div>
                  {!step.done && (
                    <span className="flex shrink-0 items-center gap-1 text-xs text-muted-foreground">
                      {step.cta} <ChevronRight aria-hidden className="size-3.5" />
                    </span>
                  )}
                </Link>
              </li>
            ))}
          </ul>
        </section>
      )}

      {(!needsOnboarding || items.length > 0) && (
        <section aria-labelledby="attention" className="mb-8">
          <h2 id="attention" className="mb-3 text-base font-semibold">
            {items.length === 0
              ? "Nothing needs a look"
              : `${items.length} ${items.length === 1 ? "thing needs" : "things need"} a look`}
          </h2>
          {items.length === 0 ? (
            <p className="flex items-center gap-2 text-sm text-muted-foreground">
              <CheckCircle2 aria-hidden className="size-4 text-good" />
              Devices are healthy, no site is holding anything back, and no job is waiting on you.
            </p>
          ) : (
            <ul className="divide-y divide-border overflow-hidden rounded-lg border border-border">
              {items.map((item) => (
                <li key={item.key}>
                  <Link
                    to={item.to}
                    className="flex items-center gap-3 bg-card px-4 py-3 text-sm transition-colors hover:bg-accent"
                  >
                    <TriangleAlert
                      aria-hidden
                      className={cn("size-4 shrink-0", item.tone === "bad" ? "text-bad" : "text-warn")}
                    />
                    <span className="flex-1">{item.text}</span>
                    <span className="flex items-center gap-1 text-muted-foreground">
                      {item.action} <ChevronRight aria-hidden className="size-4" />
                    </span>
                  </Link>
                </li>
              ))}
            </ul>
          )}
        </section>
      )}

      <div className="mb-8 grid grid-cols-2 gap-x-8 gap-y-6 border-y border-border py-6 lg:grid-cols-4">
        <Figure
          value={`${online.length}/${paired.length}`}
          label="devices online"
          hint={paired.length - usable.length > 0 && paired.length > 0 ? `${usable.length} ready for work` : undefined}
          tone={paired.length > 0 && online.length === 0 ? "warn" : undefined}
        />
        <Figure value={active.length} label="jobs in progress" hint={decide.length ? `${decide.length} need a decision` : undefined} />
        <Figure value={fetched.toLocaleString()} label="pages fetched" />
        <Figure
          value={hosts.length}
          label={hosts.length === 1 ? "site holding back" : "sites holding back"}
          tone={hosts.length ? "warn" : "good"}
        />
      </div>

      <Section title="Working now">
        {working.length === 0 ? (
          <p className="text-sm text-muted-foreground">
            {paired.length === 0 ? "No device is paired yet." : "Every device is idle."}
          </p>
        ) : (
          <ul className="flex flex-col gap-2">
            {working.map((d) => (
              <li key={d.id} className="flex flex-wrap items-center gap-x-3 gap-y-1 text-sm">
                <StatusBadge value="running" label="fetching" />
                <Link to={`/devices/${d.id}`} className="font-medium underline-offset-4 hover:underline">
                  {d.name}
                </Link>
                <span className="text-muted-foreground">on</span>
                <Link to={`/jobs/${d.current!.job_id}`} className="underline underline-offset-4" title={d.current!.url}>
                  {hostOf(d.current!.url)}
                </Link>
              </li>
            ))}
          </ul>
        )}
      </Section>

      <Section
        title="Recent jobs"
        actions={
          <Link to="/jobs" className="text-sm underline underline-offset-4">
            All jobs
          </Link>
        }
      >
        {jobs.length === 0 ? (
          <p className="text-sm text-muted-foreground">
            No jobs yet.{" "}
            <Link to="/sources" className="underline underline-offset-4">
              Start one from a source.
            </Link>
          </p>
        ) : (
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Source</TableHead>
                <TableHead>Status</TableHead>
                <TableHead>Progress</TableHead>
                <TableHead>Started</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {jobs.slice(0, 6).map((job) => (
                <TableRow key={job.id}>
                  <TableCell className="whitespace-normal">
                    <JobRowIdentity job={job} showSource />
                  </TableCell>
                  <TableCell>
                    <StatusBadge value={job.status} />
                  </TableCell>
                  <TableCell className="w-64">
                    <CountBar counts={job.counts} compact />
                  </TableCell>
                  <TableCell>
                    <Ago value={job.started_at ?? job.created_at} />
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        )}
      </Section>

      <Section
        title="Latest events"
        actions={
          <Link to="/events" className="text-sm underline underline-offset-4">
            All events
          </Link>
        }
      >
        {events.length === 0 ? (
          <p className="text-sm text-muted-foreground">Nothing has happened yet.</p>
        ) : (
          <ul className="flex flex-col divide-y divide-border">
            {events.slice(0, 6).map((e) => {
              const link = objectLink(e);
              return (
                <li key={e.id} className="flex flex-wrap items-baseline gap-x-3 gap-y-0.5 py-2 text-sm">
                  <span className="w-20 shrink-0 text-muted-foreground">
                    <Ago value={e.at} />
                  </span>
                  <span className="font-medium">{words(e.action)}</span>
                  <span className="flex-1 text-xs text-muted-foreground">
                    {EVENT_MEANING[e.action] ?? detailText(e.detail)}
                  </span>
                  {link && (
                    <Link to={link} className="text-xs underline underline-offset-4">
                      Open
                    </Link>
                  )}
                </li>
              );
            })}
          </ul>
        )}
      </Section>
    </>
  );
}
