import { useState, type FormEvent } from "react";
import { Link } from "react-router";
import { KeyRound, Plus, Send, Trash2 } from "lucide-react";
import { Ago, WriteButton, useAction } from "@/components/app/helpers";
import { EmptyState, ErrorState, LoadingRows, PageHeader, Section } from "@/components/app/page";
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
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { api, errorText, type AlertChannel, type Source } from "@/lib/api";
import { isType, useQuery } from "@/lib/query";
import { useReadOnly, useSession } from "@/lib/session";
import { toast } from "@/lib/toast";
import { words } from "@/lib/utils";

const ALL_EVENTS = [
  { id: "content_changed", label: "Content changed" },
  { id: "job_completed", label: "Job completed" },
  { id: "job_failed", label: "Job failed / partial" },
  { id: "host_blocked", label: "Host blocked" },
  { id: "device_offline", label: "Device offline" },
  { id: "schedule_failed", label: "Schedule run failed" },
  { id: "schedule_paused", label: "Schedule auto-paused" },
  { id: "schedule_skipped", label: "Schedule run skipped" },
];

export function Alerts() {
  const { me } = useSession();
  const readOnly = useReadOnly();
  const licensed = Boolean(me.entitlements?.features.alerts_webhooks);
  const [creating, setCreating] = useState(false);
  const { busy, run } = useAction();

  const { data, error, loading, reload } = useQuery(
    "alerts-page",
    async () => {
      if (!licensed) return { alerts: [], sources: [] };
      const [alertsRes, sourcesRes] = await Promise.all([
        api<{ alerts: AlertChannel[] }>("GET", "/alerts"),
        api<{ sources: Source[] }>("GET", "/sources"),
      ]);
      return { alerts: alertsRes.alerts, sources: sourcesRes.sources };
    },
    { on: isType("alert", "source", "license") },
  );

  return (
    <>
      <PageHeader
        title="Alerts & Webhooks"
        description="Send signed webhooks, Slack/Discord messages, or email alerts when content changes, jobs end, hosts block, or devices drop offline."
        actions={
          !readOnly &&
          licensed && (
            <WriteButton onClick={() => setCreating(true)}>
              <Plus /> Add alert channel
            </WriteButton>
          )
        }
      />

      {!licensed ? (
        <Alert>
          <KeyRound />
          <AlertTitle>Pro feature — signed webhooks, Slack, Discord & email alerts</AlertTitle>
          <AlertDescription>
            Outbound alert channels require a Vahak Pro, Team, or Enterprise license. Core jobs,
            Vahans, S3 offload, exports, and purges remain free in Community ($0).{" "}
            <Link to="/license" className="underline underline-offset-4">
              Manage license
            </Link>
          </AlertDescription>
        </Alert>
      ) : (
        <>
          {error && !data && <ErrorState error={error} retry={reload} />}
          {loading && !data && <LoadingRows />}

          {data && (
            <Section title="Configured channels">
          {data.alerts.length === 0 ? (
            <EmptyState title="No alert channels yet">
              Add a webhook, Slack, Discord, or SMTP email channel to react automatically when pipelines run.
            </EmptyState>
          ) : (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Name</TableHead>
                  <TableHead>Kind</TableHead>
                  <TableHead>Events</TableHead>
                  <TableHead>Enabled</TableHead>
                  <TableHead>Created</TableHead>
                  <TableHead />
                </TableRow>
              </TableHeader>
              <TableBody>
                {data.alerts.map((ch) => (
                  <TableRow key={ch.id}>
                    <TableCell className="font-medium">
                      <div>{ch.name}</div>
                      {ch.endpoint_url && (
                        <div className="mono text-xs text-muted-foreground truncate max-w-xs">
                          {ch.endpoint_url}
                        </div>
                      )}
                    </TableCell>
                    <TableCell>
                      <StatusBadge value="active" label={words(ch.kind)} />
                    </TableCell>
                    <TableCell className="text-xs text-muted-foreground">
                      {ch.events.map((e) => words(e)).join(", ")}
                    </TableCell>
                    <TableCell>
                      <Switch
                        checked={ch.enabled}
                        disabled={busy || readOnly}
                        onCheckedChange={async (checked) => {
                          await run(
                            () => api("PATCH", `/alerts/${ch.id}`, { enabled: checked }),
                            checked ? "Channel enabled." : "Channel paused.",
                          );
                          reload();
                        }}
                      />
                    </TableCell>
                    <TableCell>
                      <Ago value={ch.created_at} />
                    </TableCell>
                    <TableCell className="text-right">
                      {!readOnly && (
                        <div className="inline-flex gap-1">
                          <Button
                            size="sm"
                            variant="outline"
                            disabled={busy}
                            onClick={async () => {
                              const res = await run(
                                () => api<{ delivery?: { status: string; error?: string | null } }>("POST", `/alerts/${ch.id}/test`),
                                "Sent test alert.",
                              );
                              if (res?.delivery?.status === "failed") {
                                toast.fail(res.delivery.error ?? "Delivery failed.");
                              }
                            }}
                          >
                            <Send className="size-3.5" /> Test
                          </Button>
                          <Button
                            size="sm"
                            variant="ghost"
                            disabled={busy}
                            onClick={async () => {
                              await run(() => api("DELETE", `/alerts/${ch.id}`), "Alert channel deleted.");
                              reload();
                            }}
                            aria-label={`Delete ${ch.name}`}
                          >
                            <Trash2 className="size-3.5" />
                          </Button>
                        </div>
                      )}
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}
            </Section>
          )}
        </>
      )}

      <NewAlertDialog
        open={creating}
        onOpenChange={setCreating}
        sources={data?.sources ?? []}
        onCreated={reload}
      />
    </>
  );
}

function NewAlertDialog({
  open,
  onOpenChange,
  sources,
  onCreated,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  sources: Source[];
  onCreated: () => void;
}) {
  const [name, setName] = useState("");
  const [kind, setKind] = useState<"webhook" | "slack" | "discord" | "email">("webhook");
  const [sourceId, setSourceId] = useState<string>("all");
  const [endpointUrl, setEndpointUrl] = useState("");
  const [secret, setSecret] = useState("");
  const [smtpHost, setSmtpHost] = useState("");
  const [smtpPort, setSmtpPort] = useState("587");
  const [fromEmail, setFromEmail] = useState("");
  const [toEmails, setToEmails] = useState("");
  const [smtpUsername, setSmtpUsername] = useState("");
  const [events, setEvents] = useState<string[]>(["content_changed", "job_failed"]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  function toggleEvent(ev: string) {
    setEvents((cur) => (cur.includes(ev) ? cur.filter((x) => x !== ev) : [...cur, ev]));
  }

  async function submit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    setBusy(true);
    try {
      const payload: Record<string, unknown> = {
        name: name.trim(),
        kind,
        events,
        ...(sourceId !== "all" ? { source_id: sourceId } : {}),
      };
      if (kind === "email") {
        payload.config = {
          smtp_host: smtpHost.trim(),
          smtp_port: Number(smtpPort) || 587,
          from_email: fromEmail.trim(),
          to_emails: toEmails.split(",").map((s) => s.trim()).filter(Boolean),
          ...(smtpUsername.trim() ? { smtp_username: smtpUsername.trim() } : {}),
        };
        if (secret.trim()) payload.secret = secret.trim();
      } else {
        payload.endpoint_url = endpointUrl.trim();
        if (kind === "webhook" && secret.trim()) payload.secret = secret.trim();
      }
      await api("POST", "/alerts", payload);
      toast.done("Alert channel created.");
      onCreated();
      onOpenChange(false);
      setName("");
      setEndpointUrl("");
      setSecret("");
    } catch (problem) {
      setError(errorText(problem));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-lg">
        <form onSubmit={submit} className="grid gap-4">
          <DialogHeader>
            <DialogTitle>Add alert channel</DialogTitle>
            <DialogDescription>Choose where Vahak sends alerts and which events trigger it.</DialogDescription>
          </DialogHeader>
          <div className="grid gap-3 sm:grid-cols-2">
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="alert-name">Name</Label>
              <Input id="alert-name" value={name} onChange={(e) => setName(e.target.value)} placeholder="RAG sync webhook" required />
            </div>
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="alert-kind">Channel type</Label>
              <Select
                items={{ webhook: "Signed Webhook", slack: "Slack", discord: "Discord", email: "Email (SMTP)" }}
                value={kind}
                onValueChange={(v) => v && setKind(v as typeof kind)}
              >
                <SelectTrigger id="alert-kind">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="webhook">Signed Webhook</SelectItem>
                  <SelectItem value="slack">Slack</SelectItem>
                  <SelectItem value="discord">Discord</SelectItem>
                  <SelectItem value="email">Email (SMTP)</SelectItem>
                </SelectContent>
              </Select>
            </div>
          </div>

          <div className="flex flex-col gap-1.5">
            <Label htmlFor="alert-source">Source filter</Label>
            <Select
              items={{ all: "All sources", ...Object.fromEntries(sources.map((s) => [s.id, s.name])) }}
              value={sourceId}
              onValueChange={(v) => v && setSourceId(v as string)}
            >
              <SelectTrigger id="alert-source">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="all">All sources</SelectItem>
                {sources.map((s) => (
                  <SelectItem key={s.id} value={s.id}>
                    {s.name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>

          {kind === "email" ? (
            <div className="grid gap-3 sm:grid-cols-2">
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="smtp-host">SMTP host</Label>
                <Input id="smtp-host" value={smtpHost} onChange={(e) => setSmtpHost(e.target.value)} placeholder="smtp.example.com" required />
              </div>
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="smtp-port">Port</Label>
                <Input id="smtp-port" value={smtpPort} onChange={(e) => setSmtpPort(e.target.value)} />
              </div>
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="from-email">From email</Label>
                <Input id="from-email" value={fromEmail} onChange={(e) => setFromEmail(e.target.value)} placeholder="alerts@example.com" required />
              </div>
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="to-emails">To (comma-separated)</Label>
                <Input id="to-emails" value={toEmails} onChange={(e) => setToEmails(e.target.value)} placeholder="team@example.com" required />
              </div>
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="smtp-user">SMTP username (optional)</Label>
                <Input id="smtp-user" value={smtpUsername} onChange={(e) => setSmtpUsername(e.target.value)} />
              </div>
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="smtp-pass">SMTP password (optional)</Label>
                <Input id="smtp-pass" type="password" value={secret} onChange={(e) => setSecret(e.target.value)} />
              </div>
            </div>
          ) : (
            <div className="grid gap-3">
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="alert-url">Endpoint URL</Label>
                <Input id="alert-url" value={endpointUrl} onChange={(e) => setEndpointUrl(e.target.value)} placeholder="https://hooks.example.com/vahak" required />
              </div>
              {kind === "webhook" && (
                <div className="flex flex-col gap-1.5">
                  <Label htmlFor="alert-secret">HMAC signing secret (optional)</Label>
                  <Input id="alert-secret" type="password" value={secret} onChange={(e) => setSecret(e.target.value)} placeholder="Shared secret for X-Vahak-Signature-256" />
                </div>
              )}
            </div>
          )}

          <div className="flex flex-col gap-2">
            <Label>Trigger events</Label>
            <div className="grid grid-cols-2 gap-2">
              {ALL_EVENTS.map((ev) => (
                <label key={ev.id} className="flex items-center gap-2 text-sm">
                  <Checkbox checked={events.includes(ev.id)} onCheckedChange={() => toggleEvent(ev.id)} />
                  {ev.label}
                </label>
              ))}
            </div>
          </div>

          {error && (
            <p role="alert" className="text-sm text-bad">
              {error}
            </p>
          )}
          <DialogFooter>
            <Button type="submit" disabled={busy || events.length === 0}>
              Save channel
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
