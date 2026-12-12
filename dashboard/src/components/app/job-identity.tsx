import { Link } from "react-router";
import { Badge } from "@/components/ui/badge";
import type { Job } from "@/lib/api";
import { words } from "@/lib/utils";

export const jobTotal = (job: Job) => Object.values(job.counts).reduce((a, b) => a + b, 0);

export const jobHasUnresolvedErrors = (job: Job) =>
  job.status !== "completed" && ((job.counts.failed ?? 0) > 0 || (job.counts.blocked ?? 0) > 0);

export function jobDisplayName(job: Job): string {
  const custom = job.name?.trim();
  if (custom) return custom;
  return `${job.source_name} #${job.id.slice(0, 8)}`;
}

export function JobRowIdentity({ job, showSource = false }: { job: Job; showSource?: boolean }) {
  const totalPages = jobTotal(job);
  const requests = job.requests_count ?? 0;
  const discovered = job.discovered_count ?? 0;
  const hasTags = (job.target_tags?.length ?? 0) > 0 || job.fanout_mode === "per_tag";
  const showError = jobHasUnresolvedErrors(job) && Boolean(job.last_error);

  return (
    <div className="flex min-w-0 flex-col gap-1">
      <div className="flex flex-wrap items-center gap-1.5">
        <Link to={`/jobs/${job.id}`} className="font-medium underline-offset-4 hover:underline">
          {jobDisplayName(job)}
        </Link>
        {showSource && job.name?.trim() && (
          <Link to={`/sources/${job.source_id}`} className="text-xs text-muted-foreground underline-offset-2 hover:underline">
            {job.source_name}
          </Link>
        )}
        <span className="mono text-xs text-muted-foreground">#{job.id.slice(0, 8)}</span>
        {job.parent_job_id && (
          <Badge variant="secondary" className="gap-1 font-normal">
            <span>Follow-up</span>
            <Link to={`/jobs/${job.parent_job_id}`} className="mono underline underline-offset-2">
              ← #{job.parent_job_id.slice(0, 8)}
            </Link>
          </Badge>
        )}
      </div>

      {job.first_target_url && (
        <span className="max-w-md truncate font-mono text-[11px] text-muted-foreground" title={job.first_target_url}>
          {job.first_target_url}
        </span>
      )}

      <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-muted-foreground">
        <span className="tabular-nums">
          {totalPages.toLocaleString()} {totalPages === 1 ? "page" : "pages"} · {requests.toLocaleString()}{" "}
          {requests === 1 ? "request" : "requests"} · {job.total_pages.toLocaleString()} fetched ·{" "}
          {discovered.toLocaleString()} discovered
        </span>
        {hasTags && (
          <span className="inline-flex flex-wrap items-center gap-1">
            {job.fanout_mode === "per_tag" && (
              <span className="rounded bg-muted px-1.5 py-0.5 font-mono text-[11px] text-foreground">
                per_tag
              </span>
            )}
            {(job.target_tags ?? []).map((tag) => (
              <span key={tag} className="rounded bg-muted px-1.5 py-0.5 font-mono text-[11px] text-foreground">
                {tag}
              </span>
            ))}
          </span>
        )}
        {showError && job.last_error && (
          <span className="rounded bg-destructive/10 px-1.5 py-0.5 text-[11px] font-medium text-destructive">
            {words(job.last_error)}
          </span>
        )}
      </div>
    </div>
  );
}
