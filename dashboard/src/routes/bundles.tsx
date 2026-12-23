import { useState, type FormEvent } from "react";
import { Link } from "react-router";
import { Code2, Download, Sparkles, Upload } from "lucide-react";
import { Ago, CopyButton, WriteButton } from "@/components/app/helpers";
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
import { api, errorText, fieldProblems, uploadBundle, type Bundle, type BundleRecipe } from "@/lib/api";
import { download } from "@/lib/download";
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
  const [search, setSearch] = useState("");
  const [activeRecipe, setActiveRecipe] = useState<BundleRecipe | null>(null);
  const { data, error, loading, reload } = useQuery("bundles", () => api<{ bundles: Bundle[] }>("GET", "/bundles"), {
    on: isType("bundle", "source"),
  });
  const { data: recipesData } = useQuery(
    "bundle-recipes",
    () => api<{ recipes: BundleRecipe[] }>("GET", "/bundles/recipes"),
  );
  const bundles = data?.bundles ?? [];
  const recipes = recipesData?.recipes ?? [];
  const q = search.trim().toLowerCase();
  const shownBundles = q
    ? bundles.filter(
        (b) =>
          b.name.toLowerCase().includes(q) ||
          b.sha256.toLowerCase().includes(q) ||
          b.manifest.entrypoint.toLowerCase().includes(q) ||
          b.manifest.allowed_hosts.some((h) => h.toLowerCase().includes(q)),
      )
    : bundles;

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
          Scaffold a recipe with <code>vahak bundle init &lt;template&gt;</code>, then run{" "}
          <code>vahak bundle push FOLDER</code> (or <code>vahak bundle sign FOLDER</code> for offline signing).
        </EmptyState>
      ) : (
        data && (
          <>
            <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
              <h2 className="text-base font-semibold">
                Uploaded bundles ({shownBundles.length}
                {q ? ` of ${bundles.length}` : ""})
              </h2>
              <Input
                aria-label="Filter bundles by name, entrypoint, host, or hash"
                placeholder="Filter bundles"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                className="h-8 w-52 text-xs"
              />
            </div>
            {shownBundles.length === 0 ? (
              <p className="mb-6 text-sm text-muted-foreground">No bundles match “{search}”.</p>
            ) : (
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
                  {shownBundles.map((b) => (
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
            )}
          </>
        )
      )}
      <Section
        title="Starter Recipes"
        description="Official templates compatible with Vahan 0.3+ nodes. Initialize locally with `vahak bundle init <template>`, dry-run with `vahan sandbox test`, then run `vahak bundle push <folder>`."
      >
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
          {recipes.map((recipe) => (
            <div key={recipe.id} className="flex flex-col justify-between gap-3 rounded-lg border border-border bg-card p-4">
              <div className="space-y-2">
                <div className="flex items-start justify-between gap-2">
                  <h3 className="text-sm font-semibold">{recipe.title}</h3>
                  <StatusBadge
                    value={recipe.runtime === "browser" ? "live" : "ok"}
                    label={recipe.runtime === "browser" ? "Chromium" : "Standard"}
                  />
                </div>
                <p className="text-xs text-muted-foreground">{recipe.summary}</p>
                <div className="flex flex-wrap gap-1">
                  {recipe.tags.map((tag) => (
                    <span key={tag} className="rounded bg-muted px-1.5 py-0.5 font-mono text-[11px] text-muted-foreground">
                      {tag}
                    </span>
                  ))}
                </div>
              </div>
              <div className="space-y-2 border-t border-border pt-2.5">
                <div className="flex items-center justify-between gap-2 rounded bg-muted/60 px-2 py-1 font-mono text-[11px]">
                  <span className="truncate">vahak bundle init {recipe.id}</span>
                  <CopyButton text={`vahak bundle init ${recipe.id}`} />
                </div>
                <div className="flex items-center justify-between gap-2">
                  <Button type="button" size="sm" variant="outline" onClick={() => setActiveRecipe(recipe)}>
                    <Code2 className="size-3.5" /> Inspect &amp; Download
                  </Button>
                  <Link to="/sources" className="inline-flex items-center gap-1 text-xs text-muted-foreground hover:text-foreground">
                    <Sparkles className="size-3" /> Sources
                  </Link>
                </div>
              </div>
            </div>
          ))}
        </div>
      </Section>

      <UploadDialog open={adding} onOpenChange={setAdding} onAdded={reload} />
      <RecipeDialog recipe={activeRecipe} onClose={() => setActiveRecipe(null)} />
    </>
  );
}

function RecipeDialog({ recipe, onClose }: { recipe: BundleRecipe | null; onClose: () => void }) {
  const [fileTab, setFileTab] = useState<"script" | "manifest" | "readme">("script");
  const manifestText = recipe ? JSON.stringify(recipe.manifest, null, 2) + "\n" : "";
  const shown =
    fileTab === "script" ? recipe?.script ?? "" : fileTab === "manifest" ? manifestText : recipe?.readme ?? "";

  return (
    <Dialog open={recipe !== null} onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="sm:max-w-3xl">
        <DialogHeader>
          <DialogTitle>{recipe?.title}</DialogTitle>
          <DialogDescription>
            Scaffold locally with <code>vahak bundle init {recipe?.id}</code>, or download the starter files below and run{" "}
            <code>vahak bundle sign .</code>.
          </DialogDescription>
        </DialogHeader>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <Tabs value={fileTab} onValueChange={(v) => setFileTab(v as "script" | "manifest" | "readme")}>
            <TabsList>
              <TabsTrigger value="script">script.py</TabsTrigger>
              <TabsTrigger value="manifest">manifest.json</TabsTrigger>
              <TabsTrigger value="readme">README.md</TabsTrigger>
            </TabsList>
          </Tabs>
          <CopyButton text={shown} />
        </div>
        <pre className="max-h-[55vh] overflow-auto rounded-md border bg-muted/40 p-3 font-mono text-xs">
          {shown}
        </pre>
        <DialogFooter>
          {recipe && (
            <>
              <Button
                type="button"
                variant="outline"
                onClick={() => download(`${recipe.id}-script.py`, recipe.script, "text/x-python")}
              >
                <Download className="size-3.5" /> script.py
              </Button>
              <Button
                type="button"
                variant="outline"
                onClick={() => download(`${recipe.id}-manifest.json`, manifestText, "application/json")}
              >
                <Download className="size-3.5" /> manifest.json
              </Button>
            </>
          )}
          <Button type="button" onClick={onClose}>
            Close
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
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
