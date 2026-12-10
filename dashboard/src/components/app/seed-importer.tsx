import { useEffect, useState, type ChangeEvent } from "react";
import { Rss } from "lucide-react";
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
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Textarea } from "@/components/ui/textarea";
import { api, errorText, type SeedDiscoveryResult } from "@/lib/api";
import { plural } from "@/lib/utils";

/** Merge unique URLs line-by-line into an existing textarea value. */
export function mergeUrlLines(existingText: string, incoming: string[]): string {
  const existing = existingText
    .split("\n")
    .map((l) => l.trim())
    .filter(Boolean);
  const seen = new Set(existing);
  const combined = [...existing];
  for (const u of incoming) {
    const trimmed = u.trim();
    if (trimmed && !seen.has(trimmed)) {
      seen.add(trimmed);
      combined.push(trimmed);
    }
  }
  return combined.join("\n");
}

export function SeedImporterDialog({
  open,
  onOpenChange,
  defaultFeedUrl = "",
  onImport,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  defaultFeedUrl?: string;
  onImport: (urls: string[]) => void;
}) {
  const [mode, setMode] = useState<"url" | "xml">("url");
  const [feedUrl, setFeedUrl] = useState(defaultFeedUrl);
  const [xmlText, setXmlText] = useState("");
  const [filterContains, setFilterContains] = useState("");
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [discovered, setDiscovered] = useState<SeedDiscoveryResult | null>(null);
  const [selected, setSelected] = useState<Set<string>>(new Set());

  useEffect(() => {
    if (open) {
      setFeedUrl(defaultFeedUrl);
      setProblem(null);
      setDiscovered(null);
      setSelected(new Set());
    }
  }, [open, defaultFeedUrl]);

  async function discover() {
    setBusy(true);
    setProblem(null);
    try {
      const payload =
        mode === "url"
          ? { url: feedUrl.trim(), filter_contains: filterContains.trim(), limit: 500 }
          : { xml: xmlText, filter_contains: filterContains.trim(), limit: 500 };
      const res = await api<SeedDiscoveryResult>("POST", "/seeds/discover", payload);
      setDiscovered(res);
      setSelected(new Set(res.urls));
    } catch (err) {
      setProblem(errorText(err));
      setDiscovered(null);
    } finally {
      setBusy(false);
    }
  }

  async function handleFile(event: ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    if (!file) return;
    setXmlText(await file.text());
    setMode("xml");
  }

  function toggleAll(on: boolean) {
    if (!discovered) return;
    setSelected(on ? new Set(discovered.urls) : new Set());
  }

  function applyImport() {
    if (!discovered) return;
    const chosen = discovered.urls.filter((u) => selected.has(u));
    if (chosen.length === 0) return;
    onImport(chosen);
    onOpenChange(false);
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <Rss className="size-4" /> Import Sitemap or RSS/Atom Seeds
          </DialogTitle>
          <DialogDescription>
            Extract clean HTTP(S) page URLs from an XML sitemap, sitemap index, RSS feed, or Atom feed.
          </DialogDescription>
        </DialogHeader>

        <Tabs value={mode} onValueChange={(v) => setMode(v as "url" | "xml")}>
          <TabsList>
            <TabsTrigger value="url">Fetch Feed URL</TabsTrigger>
            <TabsTrigger value="xml">Paste or Upload XML</TabsTrigger>
          </TabsList>
        </Tabs>

        {mode === "url" ? (
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="seed-feed-url">Sitemap or RSS URL</Label>
            <Input
              id="seed-feed-url"
              type="url"
              value={feedUrl}
              onChange={(e) => setFeedUrl(e.target.value)}
              placeholder="https://example.com/sitemap.xml"
            />
          </div>
        ) : (
          <div className="grid gap-2">
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="seed-xml-file">Upload XML file (optional)</Label>
              <Input id="seed-xml-file" type="file" accept=".xml,.rss,.atom,.txt" onChange={handleFile} />
            </div>
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="seed-xml-text">XML content</Label>
              <Textarea
                id="seed-xml-text"
                value={xmlText}
                onChange={(e) => setXmlText(e.target.value)}
                placeholder="<urlset><url><loc>https://example.com/page-1</loc></url></urlset>"
                spellCheck={false}
                className="min-h-28 font-mono text-xs"
              />
            </div>
          </div>
        )}

        <div className="flex flex-wrap items-end gap-2">
          <div className="flex min-w-52 flex-1 flex-col gap-1.5">
            <Label htmlFor="seed-filter">Filter URLs containing (optional)</Label>
            <Input
              id="seed-filter"
              value={filterContains}
              onChange={(e) => setFilterContains(e.target.value)}
              placeholder="/docs/"
            />
          </div>
          <Button
            type="button"
            disabled={busy || (mode === "url" ? !feedUrl.trim() : !xmlText.trim())}
            onClick={discover}
          >
            {busy ? "Scanning..." : "Scan seeds"}
          </Button>
        </div>

        {problem && (
          <p role="alert" className="text-sm text-bad">
            {problem}
          </p>
        )}

        {discovered && (
          <div className="space-y-2 rounded-md border p-3">
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-muted-foreground">
              <span>
                Detected <strong className="text-foreground">{discovered.kind}</strong> ·{" "}
                {plural(discovered.total, "URL")} found ({selected.size} selected)
              </span>
              {discovered.urls.length > 0 && (
                <div className="flex gap-2">
                  <Button type="button" size="sm" variant="ghost" onClick={() => toggleAll(true)}>
                    Select all
                  </Button>
                  <Button type="button" size="sm" variant="ghost" onClick={() => toggleAll(false)}>
                    Clear
                  </Button>
                </div>
              )}
            </div>
            {discovered.urls.length === 0 ? (
              <p className="text-sm text-muted-foreground">No matching URLs found in feed.</p>
            ) : (
              <div className="max-h-52 space-y-1 overflow-y-auto pr-1 font-mono text-xs">
                {discovered.urls.map((u) => (
                  <label key={u} className="flex items-center gap-2 rounded px-1 py-0.5 hover:bg-muted/50">
                    <Checkbox
                      checked={selected.has(u)}
                      onCheckedChange={(checked) => {
                        setSelected((prev) => {
                          const next = new Set(prev);
                          if (checked) next.add(u);
                          else next.delete(u);
                          return next;
                        });
                      }}
                    />
                    <span className="truncate" title={u}>
                      {u}
                    </span>
                  </label>
                ))}
              </div>
            )}
          </div>
        )}

        <DialogFooter>
          <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button type="button" disabled={selected.size === 0} onClick={applyImport}>
            Add {plural(selected.size, "URL")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
