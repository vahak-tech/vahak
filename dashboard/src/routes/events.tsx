import { useMemo, useState } from "react";
import { Link } from "react-router";
import { Download } from "lucide-react";
import { Button } from "@/components/ui/button";
import { download, toCsv } from "@/lib/download";
import { Ago } from "@/components/app/helpers";
import { EmptyState, ErrorState, LoadingRows, PageHeader } from "@/components/app/page";
import { StatusBadge } from "@/components/app/status";
import { Input } from "@/components/ui/input";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { api, type TrailEvent } from "@/lib/api";
import { EVENT_MEANING, WORTH_A_LOOK, eventGroup, type EventGroup } from "@/lib/meanings";
import { isType, useQuery } from "@/lib/query";
import { words } from "@/lib/utils";

type View = "all" | EventGroup;

export function objectLink(event: Pick<TrailEvent, "object_type" | "object_id">): string | null {
  if (!event.object_id) return null;
  switch (event.object_type) {
    case "job":
      return `/jobs/${event.object_id}`;
    case "device":
      return `/devices/${event.object_id}`;
    case "source":
      return `/sources/${event.object_id}`;
    case "bundle":
      return `/bundles/${event.object_id}`;
    default:
      return null;
  }
}

export function detailText(detail: Record<string, unknown>): string {
  return Object.entries(detail)
    .filter(([, v]) => v !== null && v !== undefined && v !== "")
    .map(([k, v]) => `${words(k)}: ${typeof v === "object" ? JSON.stringify(v) : String(v)}`)
    .join(" · ");
}

export function Events() {
  const [view, setView] = useState<View>("all");
  const [search, setSearch] = useState("");
  const [actionFilter, setActionFilter] = useState("");
  const [sinceFilter, setSinceFilter] = useState("");
  const [untilFilter, setUntilFilter] = useState("");

  const trailPath = useMemo(() => {
    const q = new URLSearchParams();
    if (actionFilter.trim()) q.set("action", actionFilter.trim());
    if (sinceFilter) q.set("since", new Date(sinceFilter).toISOString());
    if (untilFilter) q.set("until", new Date(untilFilter).toISOString());
    const qs = q.toString();
    return qs ? `/trail?${qs}` : "/trail";
  }, [actionFilter, sinceFilter, untilFilter]);

  const { data, error, loading, reload } = useQuery(`events:${trailPath}`, () => api<{ events: TrailEvent[] }>("GET", trailPath), {
    on: isType("device", "pairing_request", "job", "source", "bundle", "host"),
    every: 30_000,
  });
  const events = data?.events ?? [];
  const counts = useMemo(() => {
    const c: Record<View, number> = { all: events.length, needs_a_look: 0, devices: 0, jobs: 0, access: 0 };
    for (const e of events) c[eventGroup(e.action)]++;
    return c;
  }, [events]);
  const shown = events.filter((e) => {
    if (view !== "all" && eventGroup(e.action) !== view) return false;
    if (!search) return true;
    const hay = `${e.action} ${words(e.action)} ${detailText(e.detail)} ${e.object_id ?? ""}`.toLowerCase();
    return hay.includes(search.toLowerCase());
  });

  return (
    <>
      <PageHeader
        title="Events"
        description="The newest 200 things that happened, from sign-ins to a script stepping outside its grant."
        actions={
          shown.length > 0 ? (
            <Button
              variant="outline"
              onClick={() =>
                download(
                  "vahak-events.csv",
                  toCsv(
                    ["when", "action", "who", "object_type", "object_id", "details"],
                    shown.map((e) => [e.at, e.action, e.actor_type, e.object_type, e.object_id, detailText(e.detail)]),
                  ),
                  "text/csv",
                )
              }
            >
              <Download /> Export CSV
            </Button>
          ) : null
        }
      />
      <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
        <Tabs value={view} onValueChange={(v) => setView(v as View)}>
          <TabsList>
            <TabsTrigger value="all">All {counts.all}</TabsTrigger>
            <TabsTrigger value="needs_a_look">Needs a look {counts.needs_a_look}</TabsTrigger>
            <TabsTrigger value="devices">Devices {counts.devices}</TabsTrigger>
            <TabsTrigger value="jobs">Jobs {counts.jobs}</TabsTrigger>
            <TabsTrigger value="access">Sign-ins {counts.access}</TabsTrigger>
          </TabsList>
        </Tabs>
        <div className="flex flex-wrap items-center gap-2">
          <Input
            aria-label="Action filter"
            placeholder="Action (e.g. job_created)"
            value={actionFilter}
            onChange={(e) => setActionFilter(e.target.value)}
            className="h-8 w-44 text-xs"
          />
          <Input
            aria-label="Since date"
            type="datetime-local"
            value={sinceFilter}
            onChange={(e) => setSinceFilter(e.target.value)}
            className="h-8 w-44 text-xs"
          />
          <Input
            aria-label="Until date"
            type="datetime-local"
            value={untilFilter}
            onChange={(e) => setUntilFilter(e.target.value)}
            className="h-8 w-44 text-xs"
          />
          <Input
            aria-label="Search events"
            placeholder="Search events"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            className="h-8 w-48"
          />
        </div>
      </div>
      {error && !data && <ErrorState error={error} retry={reload} />}
      {loading && !data ? (
        <LoadingRows />
      ) : data && shown.length === 0 ? (
        <EmptyState title="No events here" />
      ) : (
        data && (
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>When</TableHead>
                <TableHead>What happened</TableHead>
                <TableHead>Who</TableHead>
                <TableHead>Details</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {shown.map((e) => {
                const link = objectLink(e);
                const loud = WORTH_A_LOOK.has(e.action) && e.action !== "login_failed";
                return (
                  <TableRow key={e.id}>
                    <TableCell>
                      <Ago value={e.at} />
                    </TableCell>
                    <TableCell className="max-w-80 whitespace-normal">
                      <StatusBadge value={e.action} tone={loud ? "warn" : "idle"} label={words(e.action)} />
                      {EVENT_MEANING[e.action] && (
                        <span className="mt-1 block text-xs text-muted-foreground">{EVENT_MEANING[e.action]}</span>
                      )}
                    </TableCell>
                    <TableCell>{e.actor_type}</TableCell>
                    <TableCell className="max-w-96 text-xs whitespace-normal text-muted-foreground">
                      {detailText(e.detail)}
                      {link && (
                        <Link to={link} className="ml-2 text-foreground underline underline-offset-4">
                          Open {e.object_type}
                        </Link>
                      )}
                    </TableCell>
                  </TableRow>
                );
              })}
            </TableBody>
          </Table>
        )
      )}
    </>
  );
}
