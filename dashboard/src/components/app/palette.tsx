import { useEffect, useMemo, useRef, useState, type ComponentType } from "react";
import { useNavigate } from "react-router";
import { Globe, ListChecks, Monitor, PackageCheck, Search } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/dialog";
import { api, type Bundle, type Device, type Job, type Source } from "@/lib/api";
import { isType, useQuery } from "@/lib/query";
import { cn, shortHash } from "@/lib/utils";

export type Screen = { to: string; label: string; icon: ComponentType<{ className?: string }>; key: string };

type Result = {
  id: string;
  group: string;
  label: string;
  hint?: string;
  searchText?: string;
  icon: ComponentType<{ className?: string }>;
  to: string;
};

const typing = (target: EventTarget | null) =>
  target instanceof HTMLElement && (target.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(target.tagName));

/** Ctrl or Cmd+K opens it, "/" too. "g" then a letter jumps to a screen. */
export function CommandPalette({ screens }: { screens: Screen[] }) {
  const navigate = useNavigate();
  const [open, setOpen] = useState(false);
  const [text, setText] = useState("");
  const [at, setAt] = useState(0);
  const list = useRef<HTMLUListElement>(null);

  useEffect(() => {
    let pending = 0;
    const onKey = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setOpen((o) => !o);
        return;
      }
      if (e.ctrlKey || e.metaKey || e.altKey || typing(e.target) || document.querySelector("[role=dialog]")) return;
      if (e.key === "/") {
        e.preventDefault();
        setOpen(true);
      } else if (e.key === "g") {
        pending = Date.now();
      } else if (pending && Date.now() - pending < 1200) {
        const screen = screens.find((s) => s.key === e.key);
        pending = 0;
        if (screen) navigate(screen.to);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [navigate, screens]);

  // Looked up only while it is open; the answers are shared with the screens, so this is cheap.
  const { data } = useQuery(
    "palette",
    async () => {
      const [jobs, sources, devices, bundles] = await Promise.all([
        api<{ jobs: Job[] }>("GET", "/jobs"),
        api<{ sources: Source[] }>("GET", "/sources"),
        api<{ devices: Device[] }>("GET", "/devices"),
        api<{ bundles: Bundle[] }>("GET", "/bundles"),
      ]);
      return { jobs: jobs.jobs, sources: sources.sources, devices: devices.devices, bundles: bundles.bundles };
    },
    { on: isType("job", "source", "device", "bundle"), enabled: open },
  );

  const results = useMemo(() => {
    const all: Result[] = screens.map((s) => ({
      id: `screen:${s.to}`,
      group: "Screens",
      label: s.label,
      hint: `g ${s.key}`,
      icon: s.icon,
      to: s.to,
    }));
    if (data) {
      for (const j of data.jobs) {
        const customName = j.name?.trim();
        const hintParts = [
          customName ? j.source_name : null,
          j.status.replaceAll("_", " "),
          `#${j.id.slice(0, 8)}`,
        ].filter(Boolean);
        all.push({
          id: `job:${j.id}`,
          group: "Jobs",
          label: customName || j.source_name,
          hint: hintParts.join(" · "),
          searchText: `${j.source_name} ${j.first_target_url ?? ""} ${j.id}`,
          icon: ListChecks,
          to: `/jobs/${j.id}`,
        });
      }
      for (const s of data.sources)
        all.push({
          id: `source:${s.id}`,
          group: "Sources",
          label: s.name,
          hint: s.base_url,
          icon: Globe,
          to: `/sources/${s.id}`,
        });
      for (const d of data.devices)
        all.push({
          id: `device:${d.id}`,
          group: "Devices",
          label: d.name,
          hint: `${d.online ? "online" : "offline"}${d.tags?.length ? ` · ${d.tags.join(", ")}` : ""}`,
          icon: Monitor,
          to: `/devices/${d.id}`,
        });
      for (const b of data.bundles)
        all.push({
          id: `bundle:${b.id}`,
          group: "Bundles",
          label: b.name,
          hint: `v${b.version} · ${shortHash(b.sha256, 8)}`,
          icon: PackageCheck,
          to: `/bundles/${b.id}`,
        });
    }
    const q = text.trim().toLowerCase();
    if (!q) return all.filter((r) => r.group === "Screens" || all.filter((x) => x.group === r.group).indexOf(r) < 4);
    const score = (r: Result) => {
      const label = r.label.toLowerCase();
      if (label.startsWith(q)) return 0;
      if (label.includes(q)) return 1;
      return `${r.hint ?? ""} ${r.searchText ?? ""} ${r.id}`.toLowerCase().includes(q) ? 2 : 9;
    };
    return all
      .map((r) => [score(r), r] as const)
      .filter(([n]) => n < 9)
      .sort((a, b) => a[0] - b[0])
      .slice(0, 24)
      .map(([, r]) => r);
  }, [data, screens, text]);

  useEffect(() => setAt(0), [text, open]);
  useEffect(() => {
    list.current?.querySelector("[aria-selected=true]")?.scrollIntoView({ block: "nearest" });
  }, [at]);

  const go = (r: Result | undefined) => {
    if (!r) return;
    setOpen(false);
    setText("");
    navigate(r.to);
  };

  let lastGroup = "";
  return (
    <>
      <Button
        variant="outline"
        size="sm"
        className="hidden w-52 justify-start gap-2 font-normal text-muted-foreground sm:inline-flex"
        onClick={() => setOpen(true)}
      >
        <Search aria-hidden />
        <span className="flex-1 text-left">Search</span>
        <kbd className="rounded border border-border px-1.5 text-xs">{/Mac|iPhone|iPad/.test(navigator.platform) ? "⌘ K" : "Ctrl K"}</kbd>
      </Button>
      <Button
        variant="ghost"
        size="icon"
        className="sm:hidden"
        aria-label="Search jobs, sources and devices"
        onClick={() => setOpen(true)}
      >
        <Search />
      </Button>
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent showCloseButton={false} className="top-[20%] translate-y-0 gap-0 p-0 sm:max-w-lg">
          <DialogTitle className="sr-only">Search</DialogTitle>
          <DialogDescription className="sr-only">
            Find a screen, job, source, device or bundle. Use the arrow keys and Enter.
          </DialogDescription>
          <input
            autoFocus
            role="combobox"
            aria-expanded
            aria-controls="palette-results"
            aria-activedescendant={results[at] ? `palette-${results[at].id}` : undefined}
            aria-label="Search"
            placeholder="Go to a screen, job, source, device or bundle"
            value={text}
            onChange={(e) => setText(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "ArrowDown") {
                e.preventDefault();
                setAt((n) => Math.min(n + 1, results.length - 1));
              } else if (e.key === "ArrowUp") {
                e.preventDefault();
                setAt((n) => Math.max(n - 1, 0));
              } else if (e.key === "Enter") {
                e.preventDefault();
                go(results[at]);
              }
            }}
            className="h-12 w-full border-b border-border bg-transparent px-4 text-base outline-none placeholder:text-muted-foreground"
          />
          <ul id="palette-results" role="listbox" ref={list} className="max-h-80 overflow-y-auto p-2">
            {results.length === 0 && <li className="px-3 py-6 text-center text-muted-foreground">Nothing matches.</li>}
            {results.map((r, i) => {
              const heading = r.group !== lastGroup;
              lastGroup = r.group;
              return (
                <li key={r.id} role="presentation">
                  {heading && <div className="px-3 pt-2 pb-1 text-xs text-muted-foreground">{r.group}</div>}
                  <div
                    id={`palette-${r.id}`}
                    role="option"
                    aria-selected={i === at}
                    onMouseMove={() => setAt(i)}
                    onClick={() => go(r)}
                    className={cn(
                      "flex cursor-pointer items-center gap-2.5 rounded-md px-3 py-2",
                      i === at && "bg-accent text-accent-foreground",
                    )}
                  >
                    <r.icon aria-hidden className="size-4 shrink-0 text-muted-foreground" />
                    <span className="truncate font-medium">{r.label}</span>
                    {r.hint && <span className="ml-auto truncate text-xs text-muted-foreground">{r.hint}</span>}
                  </div>
                </li>
              );
            })}
          </ul>
        </DialogContent>
      </Dialog>
    </>
  );
}
