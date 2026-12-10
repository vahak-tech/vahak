import { useEffect, useMemo, useState, type ReactNode } from "react";
import { Download } from "lucide-react";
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
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { api, fetchBinary, type PageDiffResponse, type PageRecord } from "@/lib/api";
import { downloadBlob } from "@/lib/download";
import { bytes, shortHash } from "@/lib/utils";

export type ChangeFilter = "all" | "changed" | "new" | "same";
export type PreviewMode = "json" | "table" | "markdown" | "raw";

export type PagePreviewState = {
  page: PageRecord;
  text: string;
  artifacts?: { name: string; text: string }[];
};

export type PageDiffState = {
  page: PageRecord;
  serverDiff: PageDiffResponse;
};

export const CHANGE_FILTERS: { value: ChangeFilter; label: string }[] = [
  { value: "all", label: "All" },
  { value: "changed", label: "Changed" },
  { value: "new", label: "New" },
  { value: "same", label: "Same" },
];

export function filterPagesByChange(pages: PageRecord[], filter: ChangeFilter): PageRecord[] {
  if (filter === "changed") return pages.filter((p) => p.changed === true && Boolean(p.previous_hash));
  if (filter === "new") return pages.filter((p) => p.changed === true && !p.previous_hash);
  if (filter === "same") return pages.filter((p) => p.changed === false);
  return pages;
}

export function changeQuerySuffix(filter: ChangeFilter): string {
  if (filter === "changed" || filter === "new") return "&changed=true";
  if (filter === "same") return "&changed=false";
  return "";
}

export function ChangeBadge({ page }: { page: PageRecord }) {
  if (page.changed === true && page.previous_hash) return <StatusBadge value="changed" label="Changed" />;
  if (page.changed === false) return <StatusBadge value="unchanged" label="Same" />;
  if (page.changed === true && !page.previous_hash) return <StatusBadge value="ready" label="New" />;
  return null;
}

export function ChangeFilterBar({
  filter,
  onChange,
}: {
  filter: ChangeFilter;
  onChange: (next: ChangeFilter) => void;
}) {
  return (
    <div className="flex flex-wrap gap-1.5" role="group" aria-label="Filter pages by change status">
      {CHANGE_FILTERS.map((f) => (
        <Button
          key={f.value}
          type="button"
          size="sm"
          variant={filter === f.value ? "secondary" : "ghost"}
          onClick={() => onChange(f.value)}
        >
          {f.label}
        </Button>
      ))}
    </div>
  );
}

function tryParseJson(text: string): { ok: true; value: unknown } | { ok: false } {
  const trimmed = text.trim();
  if (!trimmed || (!trimmed.startsWith("{") && !trimmed.startsWith("["))) {
    return { ok: false };
  }
  try {
    return { ok: true, value: JSON.parse(trimmed) };
  } catch {
    return { ok: false };
  }
}

type TableData = {
  columns: string[];
  rows: string[][];
  note?: string;
};

function formatCell(value: unknown): string {
  if (value === null || value === undefined) return "—";
  if (typeof value === "string") return value;
  if (typeof value === "number" || typeof value === "boolean") return String(value);
  return JSON.stringify(value);
}

function isPlainRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function parsePipeTableRows(lines: string[]): TableData | null {
  const tableLines = lines.map((l) => l.trim()).filter((l) => l.startsWith("|") && l.endsWith("|"));
  if (tableLines.length < 2) return null;
  const splitRow = (line: string) =>
    line
      .slice(1, -1)
      .split("|")
      .map((cell) => cell.trim());
  const headers = splitRow(tableLines[0]);
  const maybeSep = splitRow(tableLines[1]);
  const hasSep = maybeSep.every((cell) => /^:?-{2,}:?$/.test(cell));
  const bodyLines = tableLines.slice(hasSep ? 2 : 1);
  if (headers.length === 0) return null;
  return {
    columns: headers,
    rows: bodyLines.map((line) => {
      const cells = splitRow(line);
      return headers.map((_, idx) => cells[idx] ?? "");
    }),
  };
}

function extractTable(parsed: { ok: true; value: unknown } | { ok: false }, text: string): TableData | null {
  if (parsed.ok) {
    const val = parsed.value;
    if (Array.isArray(val)) {
      if (val.length === 0) return { columns: ["Value"], rows: [], note: "Empty JSON array." };
      if (val.every(isPlainRecord)) {
        const slice = val.slice(0, 200);
        const cols: string[] = [];
        const seen = new Set<string>();
        for (const item of slice) {
          for (const key of Object.keys(item)) {
            if (!seen.has(key)) {
              seen.add(key);
              cols.push(key);
            }
          }
        }
        return {
          columns: cols.slice(0, 24),
          rows: slice.map((item) => cols.slice(0, 24).map((c) => formatCell(item[c]))),
          note: val.length > 200 ? `Showing first 200 of ${val.length} rows.` : undefined,
        };
      }
      return {
        columns: ["#", "Value"],
        rows: val.slice(0, 200).map((item, i) => [String(i + 1), formatCell(item)]),
      };
    }
    if (isPlainRecord(val)) {
      // Check if top-level record wraps an array of objects (e.g. { items: [...] } or { results: [...] }).
      const arrayEntry = Object.entries(val).find(
        ([, v]) => Array.isArray(v) && v.length > 0 && v.every(isPlainRecord),
      );
      if (arrayEntry) {
        const [fieldName, arr] = arrayEntry as [string, Record<string, unknown>[]];
        const nested = extractTable({ ok: true, value: arr }, text);
        if (nested) {
          return {
            ...nested,
            note: nested.note ? `${fieldName} (${nested.note})` : `Showing array field "${fieldName}" (${arr.length} rows).`,
          };
        }
      }
      return {
        columns: ["Key", "Value"],
        rows: Object.entries(val).map(([k, v]) => [k, formatCell(v)]),
      };
    }
  }
  const pipe = parsePipeTableRows(text.split(/\r?\n/));
  if (pipe) return pipe;
  return null;
}

function looksLikeMarkdown(text: string): boolean {
  const sample = text.slice(0, 4000);
  return /(^|\n)\s*(#{1,6}\s+\S|[-*+]\s+\S|\d+\.\s+\S|```|>\s+\S)/m.test(sample);
}

function detectInitialMode(text: string): PreviewMode {
  const parsed = tryParseJson(text);
  if (parsed.ok) return "json";
  if (looksLikeMarkdown(text)) return "markdown";
  return "raw";
}

function renderInlineMarkdown(text: string): ReactNode[] {
  const tokens: ReactNode[] = [];
  const pattern = /(\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)|`([^`]+)`|\*\*([^*]+)\*\*|\*([^*]+)\*)/g;
  let last = 0;
  let key = 0;
  for (const match of text.matchAll(pattern)) {
    const idx = match.index ?? 0;
    if (idx > last) tokens.push(text.slice(last, idx));
    if (match[2] && match[3]) {
      tokens.push(
        <a
          key={key++}
          href={match[3]}
          target="_blank"
          rel="noreferrer noopener"
          className="text-primary underline underline-offset-4"
        >
          {match[2]}
        </a>,
      );
    } else if (match[4]) {
      tokens.push(
        <code key={key++} className="rounded bg-muted px-1 py-0.5 font-mono text-[0.85em]">
          {match[4]}
        </code>,
      );
    } else if (match[5]) {
      tokens.push(<strong key={key++}>{match[5]}</strong>);
    } else if (match[6]) {
      tokens.push(<em key={key++}>{match[6]}</em>);
    }
    last = idx + match[0].length;
  }
  if (last < text.length) tokens.push(text.slice(last));
  return tokens;
}

function MarkdownView({ text }: { text: string }) {
  const lines = text.split(/\r?\n/);
  const blocks: ReactNode[] = [];
  let i = 0;
  let key = 0;

  while (i < lines.length) {
    const line = lines[i];
    const trimmed = line.trim();

    if (!trimmed) {
      i++;
      continue;
    }

    if (trimmed.startsWith("```")) {
      const codeLines: string[] = [];
      i++;
      while (i < lines.length && !lines[i].trim().startsWith("```")) {
        codeLines.push(lines[i]);
        i++;
      }
      if (i < lines.length) i++;
      blocks.push(
        <pre key={key++} className="overflow-x-auto rounded-md border bg-muted/50 p-3 font-mono text-xs">
          {codeLines.join("\n")}
        </pre>,
      );
      continue;
    }

    const heading = /^(#{1,6})\s+(.+)$/.exec(trimmed);
    if (heading) {
      const level = heading[1].length;
      const cls =
        level === 1
          ? "text-lg font-semibold"
          : level === 2
            ? "text-base font-semibold"
            : "text-sm font-semibold";
      blocks.push(
        <p key={key++} className={cls}>
          {renderInlineMarkdown(heading[2])}
        </p>,
      );
      i++;
      continue;
    }

    if (/^([-*_]){3,}$/.test(trimmed)) {
      blocks.push(<hr key={key++} className="border-border" />);
      i++;
      continue;
    }

    if (trimmed.startsWith(">")) {
      const quoteLines: string[] = [];
      while (i < lines.length && lines[i].trim().startsWith(">")) {
        quoteLines.push(lines[i].trim().replace(/^>\s?/, ""));
        i++;
      }
      blocks.push(
        <blockquote key={key++} className="border-l-2 border-border pl-3 text-muted-foreground italic">
          {quoteLines.map((ql, idx) => (
            <p key={idx}>{renderInlineMarkdown(ql)}</p>
          ))}
        </blockquote>,
      );
      continue;
    }

    if (trimmed.startsWith("|") && trimmed.endsWith("|")) {
      const tLines: string[] = [];
      while (i < lines.length && lines[i].trim().startsWith("|") && lines[i].trim().endsWith("|")) {
        tLines.push(lines[i]);
        i++;
      }
      const parsedTable = parsePipeTableRows(tLines);
      if (parsedTable) {
        blocks.push(
          <div key={key++} className="overflow-x-auto rounded-md border">
            <Table>
              <TableHeader>
                <TableRow>
                  {parsedTable.columns.map((c, ci) => (
                    <TableHead key={ci}>{c}</TableHead>
                  ))}
                </TableRow>
              </TableHeader>
              <TableBody>
                {parsedTable.rows.map((r, ri) => (
                  <TableRow key={ri}>
                    {r.map((cell, ci) => (
                      <TableCell key={ci}>{renderInlineMarkdown(cell)}</TableCell>
                    ))}
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </div>,
        );
        continue;
      }
    }

    if (/^[-*+]\s+/.test(trimmed)) {
      const items: string[] = [];
      while (i < lines.length && /^[-*+]\s+/.test(lines[i].trim())) {
        items.push(lines[i].trim().replace(/^[-*+]\s+/, ""));
        i++;
      }
      blocks.push(
        <ul key={key++} className="list-disc space-y-1 pl-5">
          {items.map((it, idx) => (
            <li key={idx}>{renderInlineMarkdown(it)}</li>
          ))}
        </ul>,
      );
      continue;
    }

    if (/^\d+\.\s+/.test(trimmed)) {
      const items: string[] = [];
      while (i < lines.length && /^\d+\.\s+/.test(lines[i].trim())) {
        items.push(lines[i].trim().replace(/^\d+\.\s+/, ""));
        i++;
      }
      blocks.push(
        <ol key={key++} className="list-decimal space-y-1 pl-5">
          {items.map((it, idx) => (
            <li key={idx}>{renderInlineMarkdown(it)}</li>
          ))}
        </ol>,
      );
      continue;
    }

    const para: string[] = [];
    while (
      i < lines.length &&
      lines[i].trim() &&
      !/^(#{1,6}\s|```|>|[-*+]\s|\d+\.\s|\|)/.test(lines[i].trim())
    ) {
      para.push(lines[i].trim());
      i++;
    }
    blocks.push(
      <p key={key++} className="leading-relaxed">
        {renderInlineMarkdown(para.join(" "))}
      </p>,
    );
  }

  return <div className="space-y-3 text-sm">{blocks}</div>;
}

export function PagePreviewDialog({
  preview,
  onClose,
  onDownload,
}: {
  preview: PagePreviewState | null;
  onClose: () => void;
  onDownload: (page: PageRecord) => void;
}) {
  const [mode, setMode] = useState<PreviewMode>("raw");
  const [activeArtifact, setActiveArtifact] = useState<string>("primary");

  useEffect(() => {
    if (preview) {
      setActiveArtifact(preview.artifacts?.[0]?.name ?? "primary");
      setMode(detectInitialMode(preview.artifacts?.[0]?.text ?? preview.text));
    }
  }, [preview]);

  const activeText = useMemo(() => {
    if (!preview) return "";
    if (preview.artifacts?.length) {
      const found = preview.artifacts.find((a) => a.name === activeArtifact);
      if (found) return found.text;
    }
    return preview.text;
  }, [preview, activeArtifact]);

  const parsed = useMemo(() => (preview ? tryParseJson(activeText) : { ok: false as const }), [preview, activeText]);
  const prettyJson = useMemo(() => (parsed.ok ? JSON.stringify(parsed.value, null, 2) : null), [parsed]);
  const tableData = useMemo(() => (preview ? extractTable(parsed, activeText) : null), [parsed, preview, activeText]);
  const markdownSource = useMemo(() => {
    if (!preview) return "";
    if (parsed.ok && isPlainRecord(parsed.value)) {
      for (const candidate of ["markdown", "md", "content", "text", "body"]) {
        const val = parsed.value[candidate];
        if (typeof val === "string" && val.trim()) return val;
      }
    }
    return activeText;
  }, [parsed, preview, activeText]);

  return (
    <Dialog open={preview !== null} onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="sm:max-w-4xl">
        <DialogHeader>
          <DialogTitle className="truncate">{preview?.page.final_url ?? preview?.page.url}</DialogTitle>
          <DialogDescription className="flex flex-wrap items-center gap-2">
            <span>{bytes(preview?.page.size_bytes ?? null)}</span>
            {preview?.page.content_hash && <span className="mono">{shortHash(preview.page.content_hash)}</span>}
            {preview?.page && <ChangeBadge page={preview.page} />}
          </DialogDescription>
        </DialogHeader>

        <Tabs value={mode} onValueChange={(v) => setMode(v as PreviewMode)}>
          <TabsList>
            <TabsTrigger value="json">Pretty JSON</TabsTrigger>
            <TabsTrigger value="table">Table</TabsTrigger>
            <TabsTrigger value="markdown">Markdown</TabsTrigger>
            <TabsTrigger value="raw">Raw</TabsTrigger>
          </TabsList>
        </Tabs>

        {preview?.artifacts && preview.artifacts.length > 1 && (
          <div className="flex flex-wrap items-center gap-1.5 text-xs">
            <span className="text-muted-foreground">Artifact:</span>
            {preview.artifacts.map((art) => (
              <Button
                key={art.name}
                type="button"
                size="xs"
                variant={activeArtifact === art.name ? "default" : "outline"}
                onClick={() => {
                  setActiveArtifact(art.name);
                  setMode(detectInitialMode(art.text));
                }}
              >
                {art.name}
              </Button>
            ))}
          </div>
        )}

        {mode === "json" && (
          prettyJson !== null ? (
            <pre className="max-h-[58vh] overflow-auto rounded-md border bg-muted/40 p-3 font-mono text-xs whitespace-pre-wrap">
              {prettyJson}
            </pre>
          ) : (
            <div className="space-y-2">
              <p className="text-xs text-muted-foreground">Payload is not valid JSON. Showing raw text.</p>
              <pre className="max-h-[54vh] overflow-auto rounded-md border bg-muted/40 p-3 font-mono text-xs whitespace-pre-wrap">
                {activeText}
              </pre>
            </div>
          )
        )}

        {mode === "table" && (
          tableData ? (
            <div className="space-y-2">
              {tableData.note && <p className="text-xs text-muted-foreground">{tableData.note}</p>}
              {tableData.rows.length === 0 ? (
                <p className="text-sm text-muted-foreground">No rows to display.</p>
              ) : (
                <div className="max-h-[56vh] overflow-auto rounded-md border">
                  <Table>
                    <TableHeader>
                      <TableRow>
                        {tableData.columns.map((c) => (
                          <TableHead key={c} className="whitespace-nowrap">
                            {c}
                          </TableHead>
                        ))}
                      </TableRow>
                    </TableHeader>
                    <TableBody>
                      {tableData.rows.map((row, rIdx) => (
                        <TableRow key={rIdx}>
                          {row.map((cell, cIdx) => (
                            <TableCell key={cIdx} className="max-w-xs truncate text-xs" title={cell}>
                              {cell}
                            </TableCell>
                          ))}
                        </TableRow>
                      ))}
                    </TableBody>
                  </Table>
                </div>
              )}
            </div>
          ) : (
            <p className="rounded-md border p-4 text-sm text-muted-foreground">
              Payload is not a JSON object/array or Markdown table. Switch to Markdown or Raw view.
            </p>
          )
        )}

        {mode === "markdown" && (
          <div className="max-h-[58vh] overflow-auto rounded-md border bg-card p-4">
            <MarkdownView text={markdownSource} />
          </div>
        )}

        {mode === "raw" && (
          <pre className="max-h-[58vh] overflow-auto rounded-md border bg-muted/40 p-3 font-mono text-xs whitespace-pre-wrap">
            {activeText}
          </pre>
        )}

        <DialogFooter>
          {preview && (
            <Button variant="outline" onClick={() => onDownload(preview.page)}>
              <Download /> Download
            </Button>
          )}
          <Button onClick={onClose}>Close</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

export async function loadPagePreview(page: PageRecord): Promise<PagePreviewState> {
  const { blob, contentType } = await fetchBinary(`/pages/${page.id}/content`);
  if (contentType.includes("application/zip")) {
    const candidates = ["result.json", "document.md", "content.md"];
    const settled = await Promise.all(
      candidates.map(async (name) => {
        try {
          const part = await fetchBinary(`/pages/${page.id}/content?file=${encodeURIComponent(name)}`);
          return { name, text: await part.blob.text() };
        } catch {
          return null;
        }
      }),
    );
    const artifacts = settled.filter((item): item is { name: string; text: string } => item !== null);
    if (artifacts.length > 0) {
      return { page, text: artifacts[0].text, artifacts };
    }
  }
  return { page, text: await blob.text() };
}

export async function loadPageDiff(page: PageRecord): Promise<PageDiffState> {
  if (!page.previous_page_id) {
    throw new Error("No previous version recorded for this page.");
  }
  const serverDiff = await api<PageDiffResponse>("GET", `/pages/${page.id}/diff?context=3`);
  return { page, serverDiff };
}

export async function downloadPageContent(page: PageRecord): Promise<void> {
  const { blob, filename } = await fetchBinary(`/pages/${page.id}/content?download=true`);
  downloadBlob(filename ?? `page-${page.id.slice(0, 8)}.bin`, blob);
}

export function PageDiffDialog({
  diff,
  onClose,
  onDownload,
}: {
  diff: PageDiffState | null;
  onClose: () => void;
  onDownload: (page: PageRecord) => void;
}) {
  const d = diff?.serverDiff ?? null;
  const added = d?.added_lines ?? 0;
  const removed = d?.removed_lines ?? 0;
  const jsonDiff = d?.json_diff ?? null;

  return (
    <Dialog open={diff !== null} onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="sm:max-w-4xl">
        <DialogHeader>
          <DialogTitle className="truncate">
            Diff: {diff?.page.final_url ?? diff?.page.url}
          </DialogTitle>
          <DialogDescription className="flex flex-wrap items-center gap-2 text-xs">
            <span className="mono">
              {diff?.page.previous_hash ? shortHash(diff.page.previous_hash) : "prev"} →{" "}
              {diff?.page.content_hash ? shortHash(diff.page.content_hash) : "curr"}
            </span>
            {diff?.page.required_tag && (
              <span className="rounded bg-muted px-1.5 py-0.5 font-mono">
                [{diff.page.required_tag}]
              </span>
            )}
            <span className="text-good">+{added} added</span>
            <span className="text-bad">-{removed} removed</span>
            {d?.truncated && <span>(truncated)</span>}
          </DialogDescription>
        </DialogHeader>

        {jsonDiff && jsonDiff.total_changes > 0 && (
          <div className="max-h-48 overflow-auto rounded-md border">
            <div className="border-b bg-muted/40 px-3 py-1.5 text-xs font-medium">
              JSON field changes ({jsonDiff.total_changes})
            </div>
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Key</TableHead>
                  <TableHead>Change</TableHead>
                  <TableHead>Previous</TableHead>
                  <TableHead>Current</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {jsonDiff.modified.map((m) => (
                  <TableRow key={`m:${m.key}`}>
                    <TableCell className="mono text-xs">{m.key}</TableCell>
                    <TableCell className="text-xs text-amber-600">modified</TableCell>
                    <TableCell className="mono text-xs">{JSON.stringify(m.old)}</TableCell>
                    <TableCell className="mono text-xs">{JSON.stringify(m.new)}</TableCell>
                  </TableRow>
                ))}
                {jsonDiff.added.map((a) => (
                  <TableRow key={`a:${a.key}`}>
                    <TableCell className="mono text-xs">{a.key}</TableCell>
                    <TableCell className="text-xs text-good">added</TableCell>
                    <TableCell className="text-xs text-muted-foreground">—</TableCell>
                    <TableCell className="mono text-xs">{JSON.stringify(a.new)}</TableCell>
                  </TableRow>
                ))}
                {jsonDiff.removed.map((r) => (
                  <TableRow key={`r:${r.key}`}>
                    <TableCell className="mono text-xs">{r.key}</TableCell>
                    <TableCell className="text-xs text-bad">removed</TableCell>
                    <TableCell className="mono text-xs">{JSON.stringify(r.old)}</TableCell>
                    <TableCell className="text-xs text-muted-foreground">—</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </div>
        )}

        <div className="max-h-[48vh] overflow-auto rounded-md border bg-muted/30 font-mono text-xs">
          {d?.mode === "unavailable" ? (
            <p className="p-4 text-sm text-muted-foreground">
              One or both page snapshots are no longer available to diff.
            </p>
          ) : d?.mode === "binary" ? (
            <p className="p-4 text-sm text-muted-foreground">
              Binary artifacts changed (text line diff not applicable).
            </p>
          ) : !d?.hunks.length ? (
            <p className="p-4 text-sm text-muted-foreground">No line differences found.</p>
          ) : (
            <div className="divide-y divide-border/40">
              {d.hunks.map((line, idx) => {
                const isAdd = line.startsWith("+") && !line.startsWith("+++");
                const isRem = line.startsWith("-") && !line.startsWith("---");
                const isHunk = line.startsWith("@@");
                return (
                  <div
                    key={idx}
                    className={
                      isAdd
                        ? "bg-good-soft px-3 py-0.5 text-good whitespace-pre-wrap"
                        : isRem
                          ? "bg-bad-soft px-3 py-0.5 text-bad whitespace-pre-wrap"
                          : isHunk
                            ? "bg-muted px-3 py-0.5 font-semibold text-foreground whitespace-pre-wrap"
                            : "px-3 py-0.5 text-muted-foreground whitespace-pre-wrap"
                    }
                  >
                    {line || " "}
                  </div>
                );
              })}
            </div>
          )}
        </div>

        <DialogFooter>
          {diff && (
            <Button variant="outline" onClick={() => onDownload(diff.page)}>
              <Download /> Download current
            </Button>
          )}
          <Button onClick={onClose}>Close</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
