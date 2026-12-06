import { useState } from "react";
import { Confirm, WriteButton } from "@/components/app/helpers";
import { EmptyState, ErrorState, LoadingRows, PageHeader } from "@/components/app/page";
import { StatusBadge } from "@/components/app/status";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { api, errorText, type HostState } from "@/lib/api";
import { isType, useQuery, useNow } from "@/lib/query";
import { toast } from "@/lib/toast";
import { until } from "@/lib/utils";

export function Hosts() {
  const now = useNow(5000);
  const [lifting, setLifting] = useState<HostState | null>(null);
  const { data, error, loading, reload } = useQuery("hosts", () => api<{ entries: HostState[] }>("GET", "/rate-state"), {
    on: isType("host", "source", "device"),
    every: 20_000,
    pollWhenLive: true,
  });
  const entries = data?.entries ?? [];

  return (
    <>
      <PageHeader
        title="Hosts"
        description="Sites that asked a device to slow down or keep refusing it. Pages for these hosts wait, and other sites carry on."
      />
      {error && !data && <ErrorState error={error} retry={reload} />}
      {loading && !data ? (
        <LoadingRows rows={2} />
      ) : data && entries.length === 0 ? (
        <EmptyState title="No site is holding anything back">
          When a site answers 429 or 503, or refuses a device again and again, it shows up here with the
          time it lifts.
        </EmptyState>
      ) : (
        data && (
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Host</TableHead>
                <TableHead>Egress address</TableHead>
                <TableHead>State</TableHead>
                <TableHead>Lifts</TableHead>
                <TableHead />
              </TableRow>
            </TableHeader>
            <TableBody>
              {entries.map((h) => (
                <TableRow key={`${h.host}|${h.egress_ip}`}>
                  <TableCell className="font-medium">{h.host}</TableCell>
                  <TableCell className="mono">{h.egress_ip}</TableCell>
                  <TableCell>
                    <StatusBadge value={h.state} label={h.state === "blocked" ? "blocked" : "backing off"} />
                  </TableCell>
                  <TableCell title={h.backoff_until ?? undefined}>{until(h.backoff_until, now)}</TableCell>
                  <TableCell className="text-right">
                    <WriteButton variant="outline" size="sm" onClick={() => setLifting(h)}>
                      Lift now
                    </WriteButton>
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        )
      )}
      <Confirm
        open={lifting !== null}
        onOpenChange={(open) => !open && setLifting(null)}
        title={lifting ? `Lift the pause on ${lifting.host}?` : ""}
        confirm="Lift it"
        onConfirm={async () => {
          if (!lifting) return;
          try {
            await api("POST", "/rate-state/unblock", { host: lifting.host, egress_ip: lifting.egress_ip });
            toast.done(`${lifting.host} can be asked again.`);
            void reload();
          } catch (problem) {
            toast.fail(errorText(problem));
          }
        }}
      >
        Devices behind {lifting?.egress_ip} may ask this site again straight away. If it refuses again,
        the pause returns. Lifting it early is polite only if you know why the site objected.
      </Confirm>
    </>
  );
}

