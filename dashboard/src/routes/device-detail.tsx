import { useEffect, useState, type FormEvent } from "react";
import { Link, useParams } from "react-router";
import { ArrowLeft, Pencil } from "lucide-react";
import { Ago, Fingerprint, WriteButton, useAction } from "@/components/app/helpers";
import { DeviceMenu } from "@/components/app/pairing";
import { ErrorState, KeyValues, LoadingRows, PageHeader, Section } from "@/components/app/page";
import { DeviceStatus, SandboxBadge, StatusBadge } from "@/components/app/status";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { api, ApiError, errorText, type Device, type DeviceHeartbeat } from "@/lib/api";
import { isType, useQuery } from "@/lib/query";
import { useReadOnly, useSession } from "@/lib/session";
import { toast } from "@/lib/toast";
import { absolute, bytes, shortHash, words } from "@/lib/utils";

const PURGE: Record<string, string> = {
  off: "never removes pages by itself",
  periodic: "removes old pages on a schedule",
  reactive: "removes pages when its owner asks",
};

export function DeviceDetail() {
  const { id = "" } = useParams();
  const { me } = useSession();
  const readOnly = useReadOnly();
  const [renaming, setRenaming] = useState(false);
  const [tagsText, setTagsText] = useState("");
  const { busy, run } = useAction();
  const { data: device, error, loading, reload } = useQuery(
    `device:${id}`,
    () => api<Device>("GET", `/devices/${id}`),
    { on: (c) => (c.type === "device" && c.id === id) || c.type === "attempt", every: 15_000 },
  );
  const { data: hbData } = useQuery(
    `device-heartbeats:${id}`,
    () => api<{ heartbeats: DeviceHeartbeat[] }>("GET", `/devices/${id}/heartbeats?limit=15`),
    { on: (c) => c.type === "device" && c.id === id, every: 30_000 },
  );

  useEffect(() => {
    if (device?.tags) setTagsText(device.tags.join(", "));
    else setTagsText("");
  }, [device?.tags]);

  const back = (
    <Link to="/devices" className="mb-2 inline-flex items-center gap-1 text-sm text-muted-foreground hover:text-foreground">
      <ArrowLeft className="size-3.5" /> Devices
    </Link>
  );

  if (error && !device) {
    const missing = error instanceof ApiError && error.status === 404;
    return (
      <>
        <PageHeader title={missing ? "No such device" : "Device"} back={back} />
        {missing ? (
          <p className="text-sm text-muted-foreground">It may have been removed, or the address is wrong.</p>
        ) : (
          <ErrorState error={error} retry={reload} />
        )}
      </>
    );
  }
  if (loading || !device) {
    return (
      <>
        <PageHeader title="Device" back={back} />
        <LoadingRows />
      </>
    );
  }

  const pinned = device.pinned_key_fingerprint;
  const wrongKey = pinned && me.pilot_key_fingerprint && pinned !== me.pilot_key_fingerprint;
  const sandboxBad = device.status === "paired" && device.sandbox_status && device.sandbox_status !== "ok";

  return (
    <>
      <PageHeader
        back={back}
        title={
          <span className="flex flex-wrap items-center gap-3">
            {device.name}
            <DeviceStatus device={device} />
          </span>
        }
        description={[device.platform, device.vahan_version && `Vahan ${device.vahan_version}`].filter(Boolean).join(", ")}
        actions={
          <div className="flex items-center gap-2">
            {!readOnly && (
              <Button variant="outline" size="sm" onClick={() => setRenaming(true)}>
                <Pencil /> Rename
              </Button>
            )}
            <DeviceMenu device={device} onDone={reload} />
          </div>
        }
      />

      <div className="mb-6 flex flex-col gap-3">
        {sandboxBad && (
          <Alert variant="bad">
            <AlertTitle>This device is given no work</AlertTitle>
            <AlertDescription>
              Its sandbox reports “{words(device.sandbox_status!)}”. The Vahan repeats the self-test
              on every start and every ten minutes. Ask its owner to run <code>vahan sandbox check</code>{" "}
              and send you the full output.
            </AlertDescription>
          </Alert>
        )}
        {wrongKey && (
          <Alert variant="bad">
            <AlertTitle>It pinned a different key</AlertTitle>
            <AlertDescription>
              This device trusts a key that is not your current one, so it refuses your scripts.
            </AlertDescription>
          </Alert>
        )}
        {device.status === "paired" && !device.online && (
          <Alert variant="warn">
            <AlertTitle>Offline</AlertTitle>
            <AlertDescription>
              Last heard from <Ago value={device.last_seen_at} />. It is marked offline after three
              missed heartbeats. Pages it was fetching are retried elsewhere once it has been silent for
              five minutes.
            </AlertDescription>
          </Alert>
        )}
      </div>

      <Section title="Right now">
        {device.current ? (
          <p className="flex flex-wrap items-center gap-3 text-sm">
            <StatusBadge value="running" label="fetching" />
            <span className="break-all">{device.current.url}</span>
            <Link to={`/jobs/${device.current.job_id}`} className="underline underline-offset-4">
              Open the job
            </Link>
          </p>
        ) : (
          <p className="text-sm text-muted-foreground">
            {device.paused ? "Paused. It takes no new pages until you resume it." : "Idle. It asks for a page whenever there is work."}
          </p>
        )}
        {device.assigned_job_id && (
          <p className="mt-3 flex flex-wrap items-center gap-3 text-sm text-muted-foreground">
            <span>
              Pinned to job{" "}
              <Link to={`/jobs/${device.assigned_job_id}`} className="mono underline underline-offset-4 text-foreground">
                {shortHash(device.assigned_job_id)}
              </Link>
            </span>
            {!readOnly && (
              <WriteButton
                variant="outline"
                size="xs"
                disabled={busy}
                onClick={async () => {
                  await run(
                    () => api("PATCH", `/devices/${device.id}`, { assigned_job_id: null }),
                    "Cleared pinned job.",
                  );
                  reload();
                }}
              >
                Clear pin
              </WriteButton>
            )}
          </p>
        )}
      </Section>
      <RenameDeviceDialog device={device} open={renaming} onOpenChange={setRenaming} onSaved={reload} />

      <Section
        title="Node tags"
        description="Routing capability or region labels (e.g. us-east, eu-west) matched against job target_tags."
      >
        <form
          className="flex flex-wrap items-center gap-2"
          onSubmit={async (e) => {
            e.preventDefault();
            const tags = tagsText
              .split(",")
              .map((t) => t.trim().toLowerCase())
              .filter(Boolean);
            await run(
              () => api("PATCH", `/devices/${device.id}`, { tags }),
              "Saved device tags.",
            );
            reload();
          }}
        >
          <Input
            aria-label="Device tags"
            placeholder="us-east, residential"
            value={tagsText}
            onChange={(e) => setTagsText(e.target.value)}
            disabled={readOnly || busy}
            className="max-w-sm font-mono text-xs"
          />
          {!readOnly && (
            <WriteButton type="submit" size="sm" disabled={busy}>
              Save tags
            </WriteButton>
          )}
        </form>
      </Section>

      <Section title="Connection">
        <KeyValues
          items={[
            ["Last seen", <Ago key="s" value={device.last_seen_at} />],
            ["Live channel", device.stream_open ? "open" : "closed"],
            ["Egress address", device.egress_ip ? <code key="i">{device.egress_ip}</code> : "—"],
            ["Sandbox", <SandboxBadge key="b" value={device.sandbox_status} />],
            ["Protocol", device.protocol_version ?? "—"],
            ["Paired", absolute(device.paired_at)],
          ]}
        />
        <p className="mt-3 max-w-prose text-xs text-muted-foreground">
          The egress address is the public address sites see. Rate limits are shared by every device
          behind it.
        </p>
      </Section>

      <Section title="Trust">
        <KeyValues
          items={[
            [
              "Pinned signing key",
              pinned ? <Fingerprint key="f" value={pinned} compare={me.pilot_key_fingerprint} /> : "not pinned yet",
            ],
            ["Page copies", device.purge_mode ? (PURGE[device.purge_mode] ?? words(device.purge_mode)) : "—"],
            ["Page content", "stays on the device; the server sees status, size, timing and links"],
          ]}
        />
      </Section>

      {(device.owner.name || device.owner.contact || device.owner.note) && (
        <Section title="Owner">
          <KeyValues
            items={[
              ["Name", device.owner.name],
              ["Contact", device.owner.contact],
              ["Note", device.owner.note],
            ]}
          />
        </Section>
      )}

      {Object.keys(device.capabilities).length > 0 && (
        <Section title="Reported capabilities">
          <CapabilityRows capabilities={device.capabilities} />
        </Section>
      )}

      {hbData && hbData.heartbeats.length > 0 && (
        <Section title="Recent heartbeats" description="CPU and memory usage reported over the last 48 hours.">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Time</TableHead>
                <TableHead className="text-right">CPU</TableHead>
                <TableHead className="text-right">RAM</TableHead>
                <TableHead>Active job</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {hbData.heartbeats.map((h) => (
                <TableRow key={h.id}>
                  <TableCell title={absolute(h.at)}>
                    <Ago value={h.at} />
                  </TableCell>
                  <TableCell className="text-right tabular-nums">{h.cpu_percent.toFixed(1)}%</TableCell>
                  <TableCell className="text-right tabular-nums">{h.ram_percent.toFixed(1)}%</TableCell>
                  <TableCell>
                    {h.active_job_id ? (
                      <Link to={`/jobs/${h.active_job_id}`} className="mono text-xs underline underline-offset-4">
                        {shortHash(h.active_job_id)}
                      </Link>
                    ) : (
                      "—"
                    )}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </Section>
      )}
    </>
  );
}

function CapabilityRows({ capabilities }: { capabilities: Record<string, unknown> }) {
  const sandbox = capabilities.sandbox as
    | {
        podman_version?: string | null;
        image_digest?: string | null;
        limits_enforced?: Record<string, boolean>;
      }
    | undefined;
  const network = capabilities.network as { local_ip?: string | null; public_ip?: string | null } | undefined;
  const disk = typeof capabilities.disk_free_bytes === "number" ? capabilities.disk_free_bytes : null;
  const items: [string, React.ReactNode][] = [];
  if (sandbox?.podman_version) items.push(["Podman", sandbox.podman_version]);
  if (sandbox?.image_digest) {
    items.push([
      "Runtime image",
      <code key="img" title={sandbox.image_digest}>
        {shortHash(sandbox.image_digest, 16)}
      </code>,
    ]);
  }
  if (sandbox?.limits_enforced) {
    const active = Object.entries(sandbox.limits_enforced)
      .filter(([, ok]) => ok)
      .map(([name]) => name);
    items.push(["Enforced limits", active.length ? active.join(", ") : "none"]);
  }
  if (network?.local_ip) items.push(["Local address", <code key="lip">{network.local_ip}</code>]);
  if (disk !== null) items.push(["Disk free", bytes(disk)]);
  for (const [k, v] of Object.entries(capabilities)) {
    if (k === "sandbox" || k === "network" || k === "disk_free_bytes") continue;
    items.push([
      words(k),
      typeof v === "string" || typeof v === "number" || typeof v === "boolean" ? String(v) : JSON.stringify(v),
    ]);
  }
  return <KeyValues items={items} />;
}

function RenameDeviceDialog({
  device,
  open,
  onOpenChange,
  onSaved,
}: {
  device: Device;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onSaved: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const name = String(new FormData(event.currentTarget).get("name")).trim();
    if (!name || name === device.name) {
      onOpenChange(false);
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await api("PATCH", `/devices/${device.id}`, { name });
      toast.done("Device renamed.");
      onSaved();
      onOpenChange(false);
    } catch (problem) {
      setError(errorText(problem));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-md">
        <form onSubmit={submit} className="grid gap-4">
          <DialogHeader>
            <DialogTitle>Rename device</DialogTitle>
          </DialogHeader>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="rename-device">Name</Label>
            <Input id="rename-device" name="name" defaultValue={device.name} maxLength={100} required autoFocus />
          </div>
          {error && (
            <p role="alert" className="text-sm text-bad">
              {error}
            </p>
          )}
          <DialogFooter>
            <Button type="submit" disabled={busy}>
              Save name
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
