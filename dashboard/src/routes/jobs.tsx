import { useMemo, useState } from "react";
import { Link } from "react-router";
import { Ago } from "@/components/app/helpers";
import { EmptyState, ErrorState, LoadingRows, PageHeader } from "@/components/app/page";
import { StatusBadge } from "@/components/app/status";
import { CountBar } from "@/components/app/visuals";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { api, type Job } from "@/lib/api";
import { isType, useQuery } from "@/lib/query";
import { plural } from "@/lib/utils";

type View = "all" | "active" | "decide" | "done";
const ACTIVE = ["prepared", "queued", "running", "paused"];
const DONE = ["completed", "aborted"];

export const jobTotal = (job: Job) => Object.values(job.counts).reduce((a, b) => a + b, 0);

export function Jobs() {
  const [view, setView] = useState<View>("all");
  const [search, setSearch] = useState("");
  const { data, error, loading, reload } = useQuery("jobs", () => api<{ jobs: Job[] }>("GET", "/jobs"), {
    on: isType("job", "source"),
    every: 30_000,
  });
  const jobs = data?.jobs ?? [];

  const counts = useMemo(
    () => ({
      all: jobs.length,
      active: jobs.filter((j) => ACTIVE.includes(j.status)).length,
      decide: jobs.filter((j) => j.status === "partially_completed").length,
      done: jobs.filter((j) => DONE.includes(j.status)).length,
    }),
    [jobs],
  );
  const shown = jobs.filter((j) => {
    if (view === "active" && !ACTIVE.includes(j.status)) return false;
    if (view === "decide" && j.status !== "partially_completed") return false;
    if (view === "done" && !DONE.includes(j.status)) return false;
    return !search || j.source_name.toLowerCase().includes(search.toLowerCase());
  });

  return (
    <>
      <PageHeader
        title="Jobs"
        description="Each job is a list of pages. A page is one request, and a failed page waits for your decision."
        actions={
          <Button variant="outline" render={<Link to="/sources" />} nativeButton={false}>
            Start one from a source
          </Button>
        }
      />
      <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
        <Tabs value={view} onValueChange={(v) => setView(v as View)}>
          <TabsList>
            <TabsTrigger value="all">All {counts.all}</TabsTrigger>
            <TabsTrigger value="active">Active {counts.active}</TabsTrigger>
            <TabsTrigger value="decide">Needs a decision {counts.decide}</TabsTrigger>
            <TabsTrigger value="done">Ended {counts.done}</TabsTrigger>
          </TabsList>
        </Tabs>
        <Input
          aria-label="Search by source name"
          placeholder="Search by source"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          className="h-8 w-56"
        />
      </div>

      {error && !data && <ErrorState error={error} retry={reload} />}
      {loading && !data ? (
        <LoadingRows />
      ) : data && shown.length === 0 ? (
        <EmptyState title={jobs.length === 0 ? "No jobs yet" : "No jobs match this view"}>
          {jobs.length === 0 && (
            <>
              Open a source, paste the pages to fetch and start a job.{" "}
              <Link to="/sources" className="underline underline-offset-4">
                Go to sources
              </Link>
            </>
          )}
        </EmptyState>
      ) : (
        data && (
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Source</TableHead>
                <TableHead>Status</TableHead>
                <TableHead>Progress</TableHead>
                <TableHead>Pages</TableHead>
                <TableHead>Started</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {shown.map((job) => (
                <TableRow key={job.id}>
                  <TableCell>
                    <Link to={`/jobs/${job.id}`} className="font-medium underline-offset-4 hover:underline">
                      {job.source_name}
                    </Link>
                    <div className="flex items-center gap-1.5 text-xs text-muted-foreground">
                      <span className="mono">{job.id.slice(0, 8)}</span>
                      {job.parent_job_id && (
                        <span>
                          · follow-up to{" "}
                          <Link to={`/jobs/${job.parent_job_id}`} className="underline underline-offset-2">
                            {job.parent_job_id.slice(0, 8)}
                          </Link>
                        </span>
                      )}
                    </div>
                  </TableCell>
                  <TableCell>
                    <StatusBadge value={job.status} />
                  </TableCell>
                  <TableCell className="w-64">
                    <CountBar counts={job.counts} compact />
                  </TableCell>
                  <TableCell className="tabular-nums">{plural(jobTotal(job), "page")}</TableCell>
                  <TableCell>
                    <Ago value={job.started_at ?? job.created_at} />
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        )
      )}
    </>
  );
}
