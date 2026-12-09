import { useState } from "react";
import { Plus } from "lucide-react";
import { WriteButton } from "@/components/app/helpers";
import { EmptyState, ErrorState, LoadingRows, PageHeader, Section } from "@/components/app/page";
import {
  ProScheduleNotice,
  ScheduleFormDialog,
  ScheduleRunsDialog,
  SchedulesTable,
} from "@/components/app/schedules";
import { api, type JobSchedule, type Source, type StorageTarget } from "@/lib/api";
import { isType, useQuery } from "@/lib/query";
import { useReadOnly, useSession } from "@/lib/session";

export function Schedules() {
  const { me } = useSession();
  const readOnly = useReadOnly();
  const licensed = Boolean(me.entitlements?.features.scheduled_jobs);
  const [formOpen, setFormOpen] = useState(false);
  const [editing, setEditing] = useState<JobSchedule | null>(null);
  const [historyFor, setHistoryFor] = useState<JobSchedule | null>(null);

  const { data, error, loading, reload } = useQuery(
    "schedules-page",
    async () => {
      if (!licensed) {
        return {
          schedules: [] as JobSchedule[],
          sources: [] as Source[],
          targets: [] as StorageTarget[],
        };
      }
      const [schedRes, srcRes, tgtRes] = await Promise.all([
        api<{ schedules: JobSchedule[] }>("GET", "/schedules"),
        api<{ sources: Source[] }>("GET", "/sources"),
        api<{ targets: StorageTarget[] }>("GET", "/storage-targets"),
      ]);
      return {
        schedules: schedRes.schedules,
        sources: srcRes.sources,
        targets: tgtRes.targets,
      };
    },
    { on: isType("schedule", "source", "license", "storage_target") },
  );

  return (
    <>
      <PageHeader
        title="Schedules"
        description="Timezone-aware cron and interval job schedules with quiet windows, misfire recovery, and run history."
        actions={
          !readOnly &&
          licensed &&
          data &&
          data.sources.length > 0 && (
            <WriteButton
              onClick={() => {
                setEditing(null);
                setFormOpen(true);
              }}
            >
              <Plus /> Add schedule
            </WriteButton>
          )
        }
      />

      {!licensed ? (
        <ProScheduleNotice />
      ) : (
        <>
          {error && !data && <ErrorState error={error} retry={reload} />}
          {loading && !data && <LoadingRows />}

          {data && (
            <Section title="All schedules">
              {data.schedules.length === 0 ? (
                <EmptyState title="No recurring schedules yet">
                  Create a cron or interval schedule to run your pipelines automatically.
                </EmptyState>
              ) : (
                <SchedulesTable
                  schedules={data.schedules}
                  sources={data.sources}
                  showSource
                  readOnly={readOnly}
                  onChanged={reload}
                  onEdit={(s) => {
                    setEditing(s);
                    setFormOpen(true);
                  }}
                  onHistory={(s) => setHistoryFor(s)}
                />
              )}
            </Section>
          )}

          {data && (
            <ScheduleFormDialog
              sources={data.sources}
              targets={data.targets}
              editing={editing}
              open={formOpen}
              onOpenChange={setFormOpen}
              onSaved={reload}
            />
          )}
          <ScheduleRunsDialog schedule={historyFor} onOpenChange={(o) => !o && setHistoryFor(null)} />
        </>
      )}
    </>
  );
}
