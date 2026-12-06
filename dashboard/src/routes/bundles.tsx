import { useState, type FormEvent } from "react";
import { Link } from "react-router";
import { Upload } from "lucide-react";
import { Ago, CopyButton, WriteButton } from "@/components/app/helpers";
import { EmptyState, ErrorState, LoadingRows, PageHeader } from "@/components/app/page";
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
import { api, errorText, fieldProblems, uploadBundle, type Bundle } from "@/lib/api";
import { invalidateAll, isType, useQuery } from "@/lib/query";
import { useSession } from "@/lib/session";
import { toast } from "@/lib/toast";
import { bytes } from "@/lib/utils";

const WEEK = 7 * 86_400_000;

export function expiry(value: string | null, now = Date.now()): "expired" | "soon" | "ok" | "none" {
  if (!value) return "none";
  const left = Date.parse(value) - now;
  return left <= 0 ? "expired" : left < WEEK ? "soon" : "ok";
}

export function ExpiryBadge({ value }: { value: string | null }) {
  const state = expiry(value);
  if (state === "none") return <span className="text-muted-foreground">—</span>;
  if (state === "expired") return <StatusBadge value="failed" label="expired" />;
  if (state === "soon") return <StatusBadge value="paused" label="expires soon" />;
  return <StatusBadge value="ok" label="valid" />;
}

export function Bundles() {
  const { me } = useSession();
  const [adding, setAdding] = useState(false);
  const { data, error, loading, reload } = useQuery("bundles", () => api<{ bundles: Bundle[] }>("GET", "/bundles"), {
    on: isType("bundle", "source"),
  });
  const bundles = data?.bundles ?? [];

  return (
    <>
      <PageHeader
        title="Bundles"
        description="Signed scripts. A Vahan runs a script only if your key signed it, it is for this organisation, and it has not expired."
        actions={
          <WriteButton onClick={() => setAdding(true)}>
            <Upload /> Add a bundle
          </WriteButton>
        }
      />

      <div className="mb-8 border-t border-border pt-4">
        <h2 className="text-base font-semibold">Your signing key</h2>
        {me.pilot_key_fingerprint ? (
          <div className="mt-2 flex flex-wrap items-center gap-3">
            <code className="break-all">{me.pilot_key_fingerprint}</code>
            <CopyButton text={me.pilot_key_fingerprint} />
          </div>
        ) : (
          <p className="mt-2 text-sm text-muted-foreground">
            This server has no signing key yet. Run <code>vahak keys generate</code> on the server.
          </p>
        )}
        <p className="mt-2 max-w-prose text-sm text-muted-foreground">
          Each device pins this key when it pairs. Scripts signed by any other key are refused.
        </p>
      </div>

      {error && !data && <ErrorState error={error} retry={reload} />}
      {loading && !data ? (
        <LoadingRows />
      ) : data && bundles.length === 0 ? (
        <EmptyState title="No bundles yet">
          Make one with <code>vahak bundle sign FOLDER</code>, then add the archive and its signature
          here.
        </EmptyState>
      ) : (
        data && (
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Bundle</TableHead>
                <TableHead>Entry point</TableHead>
                <TableHead>May reach</TableHead>
                <TableHead>Limits</TableHead>
                <TableHead>Signature</TableHead>
                <TableHead>Added</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {bundles.map((b) => (
                <TableRow key={b.id}>
                  <TableCell>
                    <Link to={`/bundles/${b.id}`} className="font-medium underline-offset-4 hover:underline">
                      {b.name} v{b.version}
                    </Link>
                    <div className="text-xs text-muted-foreground">{bytes(b.size_bytes)}</div>
                  </TableCell>
                  <TableCell className="mono">{b.manifest.entrypoint}</TableCell>
                  <TableCell>
                    {b.manifest.allowed_hosts.length === 0
                      ? "source host only"
                      : b.manifest.allowed_hosts.length === 1
                        ? b.manifest.allowed_hosts[0]
                        : `${b.manifest.allowed_hosts[0]} and ${b.manifest.allowed_hosts.length - 1} more`}
                  </TableCell>
                  <TableCell className="text-sm whitespace-normal">
                    {b.manifest.limits.memory_mb} MB, {b.manifest.limits.timeout_s} s
                  </TableCell>
                  <TableCell>
                    <span className="flex flex-wrap items-center gap-1.5">
                      <ExpiryBadge value={b.expires_at} />
                      {me.pilot_key_fingerprint && b.signing_key_fingerprint !== me.pilot_key_fingerprint && (
                        <StatusBadge value="failed" label="other key" />
                      )}
                    </span>
                  </TableCell>
                  <TableCell>
                    <Ago value={b.created_at} />
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        )
      )}
      <UploadDialog open={adding} onOpenChange={setAdding} onAdded={reload} />
    </>
  );
}

function UploadDialog({
  open,
  onOpenChange,
  onAdded,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onAdded: () => void;
}) {
  const [archive, setArchive] = useState<File | null>(null);
  const [signature, setSignature] = useState<File | null>(null);
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const [problems, setProblems] = useState<string[]>([]);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!archive || !signature) return;
    setBusy(true);
    setProblems([]);
    try {
      const added = await uploadBundle(name.trim() || archive.name.replace(/\.zip$/, ""), archive, await signature.text());
      invalidateAll();
      toast.done(`Added ${added.name} v${added.version}.`);
      onAdded();
      onOpenChange(false);
      setArchive(null);
      setSignature(null);
      setName("");
    } catch (problem) {
      const fields = fieldProblems(problem);
      setProblems(fields.length ? fields : [errorText(problem)]);
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-md">
        <form onSubmit={submit} className="grid gap-4">
          <DialogHeader>
            <DialogTitle>Add a bundle</DialogTitle>
            <DialogDescription>
              The server checks the signature and the archive before it keeps anything. Version numbers
              come from the signed claims inside the <code>.sig.json</code> file.
            </DialogDescription>
          </DialogHeader>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="bundle-name">Name</Label>
            <Input
              id="bundle-name"
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder={archive ? archive.name.replace(/\.zip$/, "") : "quotes"}
            />
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="bundle-archive">Archive (.zip)</Label>
            <Input
              id="bundle-archive"
              type="file"
              accept=".zip"
              onChange={(e) => setArchive(e.target.files?.[0] ?? null)}
              required
            />
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="bundle-signature">Signature (.sig.json)</Label>
            <Input
              id="bundle-signature"
              type="file"
              accept=".json"
              onChange={(e) => setSignature(e.target.files?.[0] ?? null)}
              required
            />
          </div>
          {problems.map((p) => (
            <p key={p} role="alert" className="text-sm text-bad">
              {p}
            </p>
          ))}
          <DialogFooter>
            <Button type="submit" disabled={busy || !archive || !signature}>
              Add bundle
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
