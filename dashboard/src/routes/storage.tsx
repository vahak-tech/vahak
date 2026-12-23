import { useState, type FormEvent } from "react";
import { Link } from "react-router";
import { Archive, CheckCircle2, Download, Plus } from "lucide-react";
import { Ago, Confirm, WriteButton, useAction } from "@/components/app/helpers";
import { EmptyState, ErrorState, LoadingRows, PageHeader, Section } from "@/components/app/page";
import { StatusBadge } from "@/components/app/status";
import { Button } from "@/components/ui/button";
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
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import {
  api,
  errorText,
  fetchBinary,
  type ExportRecord,
  type PurgeRecord,
  type StorageTarget,
} from "@/lib/api";
import { downloadBlob } from "@/lib/download";
import { isType, useQuery } from "@/lib/query";
import { useReadOnly } from "@/lib/session";
import { toast } from "@/lib/toast";
import { bytes, plural, shortHash, words } from "@/lib/utils";

type Pane = "targets" | "exports" | "purges";

export function Storage() {
  const readOnly = useReadOnly();
  const [pane, setPane] = useState<Pane>("targets");
  const [creating, setCreating] = useState(false);
  const [archiveTarget, setArchiveTarget] = useState<StorageTarget | null>(null);
  const { busy, run } = useAction();

  const { data, error, loading, reload } = useQuery(
    "storage",
    async () => {
      const [targets, exportsRes, purgesRes] = await Promise.all([
        api<{ targets: StorageTarget[] }>("GET", "/storage-targets"),
        api<{ exports: ExportRecord[] }>("GET", "/exports"),
        api<{ purges: PurgeRecord[] }>("GET", "/purges"),
      ]);
      return {
        targets: targets.targets,
        exports: exportsRes.exports,
        purges: purgesRes.purges,
      };
    },
    { on: isType("storage_target", "export", "purge") },
  );

  async function downloadExport(exp: ExportRecord) {
    try {
      const { blob, filename } = await fetchBinary(`/exports/${exp.id}/download`);
      downloadBlob(filename ?? `export-${exp.id.slice(0, 8)}.${exp.format}`, blob);
    } catch (problem) {
      toast.fail(errorText(problem));
    }
  }

  return (
    <>
      <PageHeader
        title="Storage, Exports & Purges"
        description="Pages stay on the Vahan by default for on-demand relay. Add S3 targets for reactive, periodic, or one-time offload, build downloadable exports, or purge local device copies."
        actions={
          !readOnly && (
            <Button size="sm" onClick={() => setCreating(true)}>
              <Plus /> Add S3 target
            </Button>
          )
        }
      />

      {error && !data && <ErrorState error={error} retry={reload} />}
      {loading && !data && <LoadingRows />}

      {data && (
        <>
          <Tabs value={pane} onValueChange={(v) => setPane(v as Pane)} className="mb-4">
            <TabsList>
              <TabsTrigger value="targets">S3 targets ({data.targets.length})</TabsTrigger>
              <TabsTrigger value="exports">Exports ({data.exports.length})</TabsTrigger>
              <TabsTrigger value="purges">Purges ({data.purges.length})</TabsTrigger>
            </TabsList>
          </Tabs>

          {pane === "targets" && (
            <Section
              title="S3-compatible targets"
              description="Credentials are encrypted at rest on the server and are never exposed to paired devices."
            >
              {data.targets.length === 0 ? (
                <EmptyState
                  title="No storage targets yet"
                  action={
                    !readOnly && (
                      <Button size="sm" variant="outline" onClick={() => setCreating(true)}>
                        <Plus /> Add S3 target
                      </Button>
                    )
                  }
                >
                  Without a storage target, collected pages remain in the Vahan's local buffer and are streamed via Data Relay when viewed.
                </EmptyState>
              ) : (
                <Table>
                  <TableHeader>
                    <TableRow>
                      <TableHead>Name</TableHead>
                      <TableHead>Bucket</TableHead>
                      <TableHead>Endpoint & region</TableHead>
                      <TableHead>Key</TableHead>
                      <TableHead>Added</TableHead>
                      <TableHead />
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {data.targets.map((t) => (
                      <TableRow key={t.id}>
                        <TableCell className="font-medium">{t.name}</TableCell>
                        <TableCell className="mono text-xs">
                          {t.bucket}
                          {t.prefix ? `/${t.prefix}` : ""}
                        </TableCell>
                        <TableCell className="text-xs text-muted-foreground">
                          <div>{t.endpoint_url ?? "—"}</div>
                          <div>{t.region}</div>
                        </TableCell>
                        <TableCell className="mono text-xs">{t.access_key_preview}</TableCell>
                        <TableCell>
                          <Ago value={t.created_at} />
                        </TableCell>
                        <TableCell className="text-right">
                          <div className="inline-flex gap-1.5">
                            <WriteButton
                              size="sm"
                              variant="outline"
                              disabled={busy}
                              onClick={() =>
                                run(
                                  () => api("POST", `/storage-targets/${t.id}/test`),
                                  `Connected to ${t.bucket}.`,
                                )
                              }
                            >
                              <CheckCircle2 /> Test
                            </WriteButton>
                            <WriteButton
                              size="sm"
                              variant="ghost"
                              disabled={busy}
                              onClick={() => setArchiveTarget(t)}
                              aria-label={`Archive ${t.name}`}
                            >
                              <Archive className="size-3.5" />
                            </WriteButton>
                          </div>
                        </TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              )}
            </Section>
          )}

          {pane === "exports" && (
            <Section title="Exports" description="ZIP, JSONL, or CSV archives assembled from offloaded or relayed pages.">
              {data.exports.length === 0 ? (
                <p className="text-sm text-muted-foreground">
                  No exports yet. Create one from a job's Fetched tab or a source detail screen.
                </p>
              ) : (
                <Table>
                  <TableHeader>
                    <TableRow>
                      <TableHead>Scope</TableHead>
                      <TableHead>Format</TableHead>
                      <TableHead>Status</TableHead>
                      <TableHead className="text-right">Pages</TableHead>
                      <TableHead className="text-right">Size</TableHead>
                      <TableHead>Created</TableHead>
                      <TableHead />
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {data.exports.map((e) => (
                      <TableRow key={e.id}>
                        <TableCell>
                          {e.job_id ? (
                            <Link to={`/jobs/${e.job_id}`} className="underline underline-offset-4">
                              Job {shortHash(e.job_id)}
                            </Link>
                          ) : e.source_id ? (
                            <Link to={`/sources/${e.source_id}`} className="underline underline-offset-4">
                              Source {shortHash(e.source_id)}
                            </Link>
                          ) : (
                            shortHash(e.id)
                          )}
                        </TableCell>
                        <TableCell>
                          <div className="flex flex-wrap items-center gap-1.5">
                            <span className="uppercase">{e.format}</span>
                            {e.changed_only && (
                              <span className="rounded bg-muted px-1.5 py-0.5 text-[11px] text-muted-foreground">
                                changed only
                              </span>
                            )}
                            {e.unwrap_json && (
                              <span className="rounded bg-muted px-1.5 py-0.5 text-[11px] text-muted-foreground">
                                unwrapped
                              </span>
                            )}
                          </div>
                        </TableCell>
                        <TableCell>
                          <StatusBadge value={e.status} />
                          {e.error && <span className="ml-2 text-xs text-bad">{e.error}</span>}
                        </TableCell>
                        <TableCell className="text-right tabular-nums">{plural(e.total_pages, "page")}</TableCell>
                        <TableCell className="text-right tabular-nums">{bytes(e.size_bytes)}</TableCell>
                        <TableCell>
                          <Ago value={e.created_at} />
                        </TableCell>
                        <TableCell className="text-right">
                          {e.status === "ready" && (
                            <Button size="sm" variant="outline" onClick={() => downloadExport(e)}>
                              <Download /> Download
                            </Button>
                          )}
                        </TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              )}
            </Section>
          )}

          {pane === "purges" && (
            <Section title="Purges" description="Requests to delete local device copies (and optionally offloaded copies).">
              {data.purges.length === 0 ? (
                <p className="text-sm text-muted-foreground">No purge requests yet.</p>
              ) : (
                <Table>
                  <TableHeader>
                    <TableRow>
                      <TableHead>Scope</TableHead>
                      <TableHead>Status</TableHead>
                      <TableHead className="text-right">Deleted / Requested</TableHead>
                      <TableHead>Offloaded included</TableHead>
                      <TableHead>Created</TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {data.purges.map((p) => (
                      <TableRow key={p.id}>
                        <TableCell>
                          {words(p.scope)} <span className="mono text-xs text-muted-foreground">{shortHash(p.target_id)}</span>
                        </TableCell>
                        <TableCell>
                          <StatusBadge value={p.status} />
                        </TableCell>
                        <TableCell className="text-right tabular-nums">
                          {p.deleted_count} / {p.total_requested}
                        </TableCell>
                        <TableCell>{p.include_offloaded ? "Yes" : "No"}</TableCell>
                        <TableCell>
                          <Ago value={p.created_at} />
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

      <NewTargetDialog open={creating} onOpenChange={setCreating} onCreated={reload} />

      <Confirm
        open={archiveTarget !== null}
        onOpenChange={(open) => !open && setArchiveTarget(null)}
        title={`Archive ${archiveTarget?.name ?? "target"}?`}
        confirm="Archive target"
        destructive
        onConfirm={async () => {
          if (!archiveTarget) return;
          try {
            await api("POST", `/storage-targets/${archiveTarget.id}/archive`);
            toast.done(`Archived ${archiveTarget.name}.`);
            setArchiveTarget(null);
            reload();
          } catch (problem) {
            toast.fail(errorText(problem));
          }
        }}
      >
        Sources must detach this target before it can be archived. Existing objects in your bucket remain untouched.
      </Confirm>
    </>
  );
}

function NewTargetDialog({
  open,
  onOpenChange,
  onCreated,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onCreated: () => void;
}) {
  const [name, setName] = useState("");
  const [endpointUrl, setEndpointUrl] = useState("");
  const [region, setRegion] = useState("us-east-1");
  const [bucket, setBucket] = useState("");
  const [prefix, setPrefix] = useState("");
  const [accessKeyId, setAccessKeyId] = useState("");
  const [secretAccessKey, setSecretAccessKey] = useState("");
  const [problem, setProblem] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setProblem(null);
    try {
      await api("POST", "/storage-targets", {
        name,
        endpoint_url: endpointUrl,
        region,
        bucket,
        prefix,
        access_key_id: accessKeyId,
        secret_access_key: secretAccessKey,
      });
      toast.done(`Added storage target ${name}.`);
      setName("");
      setEndpointUrl("");
      setBucket("");
      setPrefix("");
      setAccessKeyId("");
      setSecretAccessKey("");
      onCreated();
      onOpenChange(false);
    } catch (err) {
      setProblem(errorText(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>Add S3 storage target</DialogTitle>
          <DialogDescription>
            Connect any S3-compatible bucket (AWS S3, R2, MinIO). Keys stay encrypted on the server.
          </DialogDescription>
        </DialogHeader>
        <form onSubmit={submit} className="grid gap-3">
          <div className="grid gap-1.5">
            <Label htmlFor="tgt-name">Name</Label>
            <Input id="tgt-name" value={name} onChange={(e) => setName(e.target.value)} placeholder="Production R2" required />
          </div>
          <div className="grid gap-1.5">
            <Label htmlFor="tgt-endpoint">Endpoint URL</Label>
            <Input
              id="tgt-endpoint"
              value={endpointUrl}
              onChange={(e) => setEndpointUrl(e.target.value)}
              placeholder="https://s3.us-east-1.amazonaws.com"
              required
            />
          </div>
          <div className="grid grid-cols-2 gap-3">
            <div className="grid gap-1.5">
              <Label htmlFor="tgt-region">Region</Label>
              <Input id="tgt-region" value={region} onChange={(e) => setRegion(e.target.value)} required />
            </div>
            <div className="grid gap-1.5">
              <Label htmlFor="tgt-bucket">Bucket</Label>
              <Input id="tgt-bucket" value={bucket} onChange={(e) => setBucket(e.target.value)} required />
            </div>
          </div>
          <div className="grid gap-1.5">
            <Label htmlFor="tgt-prefix">Key prefix (optional)</Label>
            <Input id="tgt-prefix" value={prefix} onChange={(e) => setPrefix(e.target.value)} placeholder="vahak/pages" />
          </div>
          <div className="grid gap-1.5">
            <Label htmlFor="tgt-ak">Access key ID</Label>
            <Input id="tgt-ak" value={accessKeyId} onChange={(e) => setAccessKeyId(e.target.value)} required />
          </div>
          <div className="grid gap-1.5">
            <Label htmlFor="tgt-sk">Secret access key</Label>
            <Input
              id="tgt-sk"
              type="password"
              value={secretAccessKey}
              onChange={(e) => setSecretAccessKey(e.target.value)}
              required
            />
          </div>
          {problem && (
            <p role="alert" className="text-sm text-bad">
              {problem}
            </p>
          )}
          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
              Cancel
            </Button>
            <Button type="submit" disabled={busy}>
              {busy ? "Saving…" : "Save target"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
