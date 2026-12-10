import { useMemo, useState } from "react";
import { Link } from "react-router";
import { Plus } from "lucide-react";
import { DeviceStatus, SandboxBadge, StatusBadge } from "@/components/app/status";
import { Ago, WriteButton, useAction } from "@/components/app/helpers";
import { DeviceMenu, IssuedCodeDialog, NewDeviceDialog } from "@/components/app/pairing";
import { EmptyState, ErrorState, LoadingRows, PageHeader, Section } from "@/components/app/page";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { api, type Device, type IssuedCode, type PairingCode, type PairingRequest } from "@/lib/api";
import { isType, useQuery } from "@/lib/query";
import { useReadOnly } from "@/lib/session";
import { hostOf } from "@/lib/utils";

type Filter = "all" | "online" | "offline" | "revoked";

export function Devices() {
  const readOnly = useReadOnly();
  const [filter, setFilter] = useState<Filter>("all");
  const [tagFilter, setTagFilter] = useState("");
  const [adding, setAdding] = useState(false);
  // Held only while the dialog is open: the server never shows a code again.
  const [issued, setIssued] = useState<IssuedCode | null>(null);
  const [showAllCodes, setShowAllCodes] = useState(false);
  const { busy, run } = useAction();

  const { data, error, loading, reload } = useQuery(
    "devices",
    async () => {
      const [devices, requests, codes] = await Promise.all([
        api<{ devices: Device[] }>("GET", "/devices"),
        api<{ requests: PairingRequest[] }>("GET", "/pairing-requests"),
        api<{ codes: PairingCode[] }>("GET", "/pairing-codes").catch(() => ({ codes: null })),
      ]);
      return { devices: devices.devices, requests: requests.requests, codes: codes.codes };
    },
    { on: isType("device", "pairing_request", "attempt"), every: 15_000 },
  );

  const devices = data?.devices ?? [];
  const counts = useMemo(
    () => ({
      all: devices.filter((d) => d.status !== "revoked").length,
      online: devices.filter((d) => d.status === "paired" && d.online).length,
      offline: devices.filter((d) => d.status === "paired" && !d.online).length,
      revoked: devices.filter((d) => d.status === "revoked").length,
    }),
    [devices],
  );
  const shown = devices.filter((d) => {
    const cleanTag = tagFilter.trim().toLowerCase();
    if (cleanTag && !(d.tags ?? []).some((t) => t.includes(cleanTag))) return false;
    if (filter === "all") return d.status !== "revoked";
    if (filter === "revoked") return d.status === "revoked";
    if (filter === "online") return d.status === "paired" && d.online;
    return d.status === "paired" && !d.online;
  });
  const codes = data?.codes ?? [];
  const shownCodes = showAllCodes ? codes : codes.filter((c) => c.state === "active");

  return (
    <>
      <PageHeader
        title="Devices"
        description="Machines lent to this server. A device whose sandbox is not ok is given no work."
        actions={
          <WriteButton onClick={() => setAdding(true)}>
            <Plus /> Add a device
          </WriteButton>
        }
      />

      {error && !data && <ErrorState error={error} retry={reload} />}

      {data && data.requests.length > 0 && (
        <Section
          title="Waiting for your approval"
          description="Approve only people you know. No code exists until you do."
        >
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Device</TableHead>
                <TableHead>Who says they are asking</TableHead>
                <TableHead>From</TableHead>
                <TableHead>Asked</TableHead>
                <TableHead />
              </TableRow>
            </TableHeader>
            <TableBody>
              {data.requests.map((request) => (
                <TableRow key={request.id}>
                  <TableCell>
                    <div className="font-medium">{request.device_name}</div>
                    <div className="text-xs text-muted-foreground">
                      {[request.platform, request.vahan_version && `Vahan ${request.vahan_version}`]
                        .filter(Boolean)
                        .join(", ")}
                    </div>
                  </TableCell>
                  <TableCell className="whitespace-normal">
                    {[request.owner.name, request.owner.contact].filter(Boolean).join(", ") || "—"}
                    {request.owner.note && (
                      <div className="text-xs text-muted-foreground">“{request.owner.note}”</div>
                    )}
                  </TableCell>
                  <TableCell className="mono">{request.ip ?? "—"}</TableCell>
                  <TableCell>
                    <Ago value={request.requested_at} />
                  </TableCell>
                  <TableCell className="text-right">
                    <WriteButton
                      size="sm"
                      disabled={busy}
                      onClick={async () => {
                        const code = await run(
                          () => api<IssuedCode>("POST", `/pairing-requests/${request.id}/approve`),
                          `Approved ${request.device_name}.`,
                        );
                        if (code) {
                          setIssued(code);
                          void reload();
                        }
                      }}
                    >
                      Approve
                    </WriteButton>
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </Section>
      )}

      <Section
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <Input
              aria-label="Filter by tag"
              placeholder="Filter tag (e.g. us-east)"
              value={tagFilter}
              onChange={(e) => setTagFilter(e.target.value)}
              className="h-8 w-44 text-xs"
            />
            <Tabs value={filter} onValueChange={(v) => setFilter(v as Filter)}>
              <TabsList>
                <TabsTrigger value="all">All {counts.all}</TabsTrigger>
                <TabsTrigger value="online">Online {counts.online}</TabsTrigger>
                <TabsTrigger value="offline">Offline {counts.offline}</TabsTrigger>
                {counts.revoked > 0 && <TabsTrigger value="revoked">Revoked {counts.revoked}</TabsTrigger>}
              </TabsList>
            </Tabs>
          </div>
        }
      >
        {loading && !data ? (
          <LoadingRows />
        ) : shown.length === 0 ? (
          <EmptyState
            title={devices.length === 0 ? "No devices yet" : "No devices match this view"}
            action={
              devices.length === 0 && !readOnly ? (
                <Button onClick={() => setAdding(true)}>
                  <Plus /> Add a device
                </Button>
              ) : undefined
            }
          >
            {devices.length === 0 && (
              <>
                Add a device to get a pairing code, then run <code>vahan pair</code> on the machine.
              </>
            )}
          </EmptyState>
        ) : (
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Name</TableHead>
                <TableHead>Status</TableHead>
                <TableHead>Sandbox</TableHead>
                <TableHead>Egress address</TableHead>
                <TableHead>Last seen</TableHead>
                <TableHead>Working on</TableHead>
                <TableHead className="w-10" />
              </TableRow>
            </TableHeader>
            <TableBody>
              {shown.map((device) => (
                <TableRow key={device.id}>
                  <TableCell>
                    <Link to={`/devices/${device.id}`} className="font-medium underline-offset-4 hover:underline">
                      {device.name}
                    </Link>
                    <div className="text-xs text-muted-foreground">
                      {[device.platform, device.vahan_version && `Vahan ${device.vahan_version}`]
                        .filter(Boolean)
                        .join(", ") || "—"}
                    </div>
                    {(device.tags ?? []).length > 0 && (
                      <div className="mt-1 flex flex-wrap gap-1">
                        {device.tags.map((tag) => (
                          <span
                            key={tag}
                            className="rounded bg-muted px-1.5 py-0.5 font-mono text-[11px] text-muted-foreground"
                          >
                            {tag}
                          </span>
                        ))}
                      </div>
                    )}
                  </TableCell>
                  <TableCell>
                    <DeviceStatus device={device} />
                  </TableCell>
                  <TableCell>{device.status === "paired" ? <SandboxBadge value={device.sandbox_status} /> : "—"}</TableCell>
                  <TableCell className="mono">{device.egress_ip ?? "—"}</TableCell>
                  <TableCell>
                    <Ago value={device.last_seen_at} />
                  </TableCell>
                  <TableCell className="max-w-64">
                    {device.current ? (
                      <Link
                        to={`/jobs/${device.current.job_id}`}
                        title={device.current.url}
                        className="flex items-center gap-2 underline-offset-4 hover:underline"
                      >
                        <StatusBadge value="running" label="fetching" />
                        <span className="truncate">{hostOf(device.current.url)}</span>
                      </Link>
                    ) : (
                      <span className="text-muted-foreground">idle</span>
                    )}
                  </TableCell>
                  <TableCell>
                    <DeviceMenu device={device} onDone={reload} />
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        )}
      </Section>

      {data && codes.length > 0 && (
        <CodesSection
          codes={shownCodes}
          hasInactive={codes.some((c) => c.state !== "active")}
          showAll={showAllCodes}
          onToggle={() => setShowAllCodes((v) => !v)}
          onIssued={setIssued}
          onChanged={reload}
        />
      )}

      <NewDeviceDialog open={adding} onOpenChange={setAdding} onIssued={setIssued} />
      <IssuedCodeDialog issued={issued} onClose={() => setIssued(null)} />
    </>
  );
}

function CodesSection({
  codes,
  hasInactive,
  showAll,
  onToggle,
  onIssued,
  onChanged,
}: {
  codes: PairingCode[];
  hasInactive: boolean;
  showAll: boolean;
  onToggle: () => void;
  onIssued: (code: IssuedCode) => void;
  onChanged: () => void;
}) {
  const { run } = useAction();
  return (
    <Section
      title="Pairing codes"
      description="A code works once. Revoke one that was sent to the wrong person, or replace one that was lost."
      actions={
        hasInactive ? (
          <Button variant="ghost" size="sm" onClick={onToggle}>
            {showAll ? "Show only active" : "Show used and expired"}
          </Button>
        ) : undefined
      }
    >
      {codes.length === 0 ? (
        <p className="text-sm text-muted-foreground">No active codes.</p>
      ) : (
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>For device</TableHead>
              <TableHead>Made by</TableHead>
              <TableHead>State</TableHead>
              <TableHead>Expires</TableHead>
              <TableHead />
            </TableRow>
          </TableHeader>
          <TableBody>
            {codes.map((code) => (
              <TableRow key={code.id}>
                <TableCell>
                  <Link to={`/devices/${code.device_id}`} className="underline-offset-4 hover:underline">
                    {code.device_name}
                  </Link>
                </TableCell>
                <TableCell>{code.origin === "pilot" ? "you" : "the device's owner, approved by you"}</TableCell>
                <TableCell>
                  <StatusBadge value={code.state} />
                </TableCell>
                <TableCell>{code.expires_at ? new Date(code.expires_at).toLocaleTimeString() : "when used or revoked"}</TableCell>
                <TableCell className="text-right whitespace-nowrap">
                  {code.state === "active" && (
                    <span className="inline-flex gap-2">
                      <WriteButton
                        variant="outline"
                        size="sm"
                        onClick={async () => {
                          const fresh = await run(
                            () => api<IssuedCode>("POST", `/pairing-codes/${code.id}/rotate`),
                            "Made a new code.",
                          );
                          if (fresh) {
                            onIssued(fresh);
                            onChanged();
                          }
                        }}
                      >
                        Replace
                      </WriteButton>
                      <WriteButton
                        variant="outline"
                        size="sm"
                        onClick={async () => {
                          await run(() => api("POST", `/pairing-codes/${code.id}/revoke`), "Revoked the code.");
                          onChanged();
                        }}
                      >
                        Revoke
                      </WriteButton>
                    </span>
                  )}
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      )}
    </Section>
  );
}
