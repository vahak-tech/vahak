import { useState, type FormEvent } from "react";
import { Link, useNavigate } from "react-router";
import { AlertTriangle, Plus, Sparkles } from "lucide-react";
import { Ago, WriteButton } from "@/components/app/helpers";
import { EmptyState, ErrorState, LoadingRows, PageHeader } from "@/components/app/page";
import { PipelineWizardDialog } from "@/components/app/pipeline-wizard";
import { StatusBadge } from "@/components/app/status";
import { BlockPolicyField } from "@/components/app/source-fields";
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
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { api, errorText, fieldProblems, type Bundle, type Source } from "@/lib/api";
import { isType, useQuery } from "@/lib/query";
import { useReadOnly } from "@/lib/session";
import { toast } from "@/lib/toast";
import { hostOf } from "@/lib/utils";

export function describeRules(source: Source): string {
  if (source.rate_rules.length === 0) return "default: 2 s, one at a time";
  return source.rate_rules
    .map((r) => `${r.name}: ${r.min_interval_ms / 1000} s${r.max_concurrency > 1 ? `, ${r.max_concurrency} at once` : ""}`)
    .join("; ");
}

export function Sources() {
  const readOnly = useReadOnly();
  const [adding, setAdding] = useState(false);
  const [wizardOpen, setWizardOpen] = useState(false);
  const [search, setSearch] = useState("");
  const { data, error, loading, reload } = useQuery(
    "sources",
    async () => {
      const [sources, bundles] = await Promise.all([
        api<{ sources: Source[] }>("GET", "/sources"),
        api<{ bundles: Bundle[] }>("GET", "/bundles"),
      ]);
      return { sources: sources.sources, bundles: bundles.bundles };
    },
    { on: isType("source", "job") },
  );

  const sources = data?.sources ?? [];
  const bundleName = (source: Source) => {
    if (!source.instruction) return null;
    const found = data?.bundles.find((b) => b.id === source.instruction!.bundle_id);
    return found ? `${found.name} v${found.version}` : `v${source.instruction.version}`;
  };
  const q = search.trim().toLowerCase();
  const shown = q
    ? sources.filter(
        (s) =>
          s.name.toLowerCase().includes(q) ||
          s.base_url.toLowerCase().includes(q) ||
          (bundleName(s) ?? "").toLowerCase().includes(q) ||
          (s.target_tags ?? []).some((t) => t.toLowerCase().includes(q)),
      )
    : sources;

  return (
    <>
      <PageHeader
        title="Sources"
        description="A site you fetch from, the script that reads it, and how politely it is asked."
        actions={
          <div className="flex flex-wrap gap-2">
            <WriteButton variant="outline" onClick={() => setWizardOpen(true)}>
              <Sparkles /> New pipeline
            </WriteButton>
            <WriteButton onClick={() => setAdding(true)}>
              <Plus /> New source
            </WriteButton>
          </div>
        }
      />
      {error && !data && <ErrorState error={error} retry={reload} />}
      {loading && !data ? (
        <LoadingRows />
      ) : data && sources.length === 0 ? (
        <EmptyState
          title="No sources yet"
          action={
            !readOnly ? (
              <Button onClick={() => setAdding(true)}>
                <Plus /> New source
              </Button>
            ) : undefined
          }
        >
          A source is a website's address. Add one, pick a signed script for it, then paste the pages to fetch.
        </EmptyState>
      ) : (
        data && (
          <>
            <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
              <span className="text-xs text-muted-foreground">
                Showing {shown.length} of {sources.length} {sources.length === 1 ? "source" : "sources"}
              </span>
              <Input
                aria-label="Search sources, URLs, scripts, or tags"
                placeholder="Search sources, URLs, or tags"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                className="h-8 w-56 text-xs"
              />
            </div>
            {shown.length === 0 ? (
              <EmptyState title="No sources match this filter">
                Try clearing your search or checking a different tag.
              </EmptyState>
            ) : (
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>Source</TableHead>
                    <TableHead>Script</TableHead>
                    <TableHead>Politeness</TableHead>
                    <TableHead>Last run</TableHead>
                    <TableHead className="text-right">Runs</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {shown.map((source) => (
                <TableRow key={source.id}>
                  <TableCell className="max-w-72">
                    <Link to={`/sources/${source.id}`} className="font-medium underline-offset-4 hover:underline">
                      {source.name}
                    </Link>
                    <div className="truncate text-xs text-muted-foreground">{hostOf(source.base_url)}</div>
                    {(source.target_tags?.length ?? 0) > 0 && (
                      <div className="mt-1 flex flex-wrap gap-1">
                        {source.target_tags!.map((tag) => (
                          <span key={tag} className="rounded bg-muted px-1.5 py-0.5 font-mono text-[11px]">
                            {tag}
                          </span>
                        ))}
                      </div>
                    )}
                  </TableCell>
                  <TableCell>
                    {bundleName(source) ? (
                      <StatusBadge value="ok" label={bundleName(source)!} />
                    ) : (
                      <StatusBadge value="paused" label="no script yet" />
                    )}
                  </TableCell>
                  <TableCell className="max-w-72 whitespace-normal">
                    <span className="text-sm">{describeRules(source)}</span>
                    {source.warnings.length > 0 && (
                      <span className="mt-0.5 flex items-center gap-1 text-xs text-warn">
                        <AlertTriangle aria-hidden className="size-3" />
                        {source.warnings.length} {source.warnings.length === 1 ? "warning" : "warnings"}
                      </span>
                    )}
                  </TableCell>
                  <TableCell>
                    {source.last_run_status ? (
                      <span className="flex items-center gap-2">
                        <StatusBadge value={source.last_run_status} />
                        <Ago value={source.last_run_at} />
                      </span>
                    ) : (
                      <span className="text-muted-foreground">never run</span>
                    )}
                  </TableCell>
                  <TableCell className="text-right tabular-nums">{source.total_runs}</TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
            )}
          </>
        )
      )}
      <NewSourceDialog open={adding} onOpenChange={setAdding} />
      <PipelineWizardDialog
        open={wizardOpen}
        onOpenChange={setWizardOpen}
        bundles={data?.bundles ?? []}
        onCreated={reload}
      />
    </>
  );
}

function NewSourceDialog({ open, onOpenChange }: { open: boolean; onOpenChange: (open: boolean) => void }) {
  const navigate = useNavigate();
  const [busy, setBusy] = useState(false);
  const [problems, setProblems] = useState<string[]>([]);
  const [policy, setPolicy] = useState("auto");
  const [targetTagsText, setTargetTagsText] = useState("");
  const [fanoutMode, setFanoutMode] = useState<"any_one" | "per_tag">("any_one");

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    setBusy(true);
    setProblems([]);
    try {
      const created = await api<Source>("POST", "/sources", {
        name: String(form.get("name")).trim(),
        base_url: String(form.get("base_url")).trim(),
        block_policy: policy,
        target_tags: targetTagsText
          .split(",")
          .map((t) => t.trim().toLowerCase())
          .filter(Boolean),
        fanout_mode: fanoutMode,
      });
      toast.done(`Added ${created.name}.`);
      onOpenChange(false);
      navigate(`/sources/${created.id}`);
    } catch (problem) {
      setProblems([...fieldProblems(problem), ...(fieldProblems(problem).length ? [] : [errorText(problem)])]);
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-md">
        <form onSubmit={submit} className="grid gap-4">
          <DialogHeader>
            <DialogTitle>New source</DialogTitle>
            <DialogDescription>You choose its script and politeness rules on the next screen.</DialogDescription>
          </DialogHeader>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="source-name">Name</Label>
            <Input id="source-name" name="name" placeholder="Quotes" maxLength={200} required autoFocus />
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="source-url">Site address</Label>
            <Input id="source-url" name="base_url" placeholder="https://quotes.toscrape.com" required />
          </div>
          <BlockPolicyField value={policy} onChange={setPolicy} />
          <div className="grid gap-3 sm:grid-cols-2">
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="source-tags">Node tags (optional)</Label>
              <Input
                id="source-tags"
                placeholder="us-east, eu-west"
                value={targetTagsText}
                onChange={(e) => setTargetTagsText(e.target.value)}
                className="font-mono text-xs"
              />
            </div>
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="source-fanout">Regional routing</Label>
              <Select
                items={{ any_one: "Any matching node", per_tag: "Per tag fan-out" }}
                value={fanoutMode}
                onValueChange={(v) => setFanoutMode((v as "any_one" | "per_tag") || "any_one")}
              >
                <SelectTrigger id="source-fanout">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="any_one">Any matching node</SelectItem>
                  <SelectItem value="per_tag">Per tag fan-out</SelectItem>
                </SelectContent>
              </Select>
            </div>
          </div>
          {problems.map((p) => (
            <p key={p} role="alert" className="text-sm text-bad">
              {p}
            </p>
          ))}
          <DialogFooter>
            <Button type="submit" disabled={busy}>
              Add source
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
