import { useEffect, useState } from "react";
import { NavLink, Outlet } from "react-router";
import {
  Bell,
  CalendarClock,
  ExternalLink,
  KeyRound,
  LayoutDashboard,
  ListChecks,
  Menu,
  Monitor,
  Moon,
  Globe,
  HardDrive,
  LogOut,
  PackageCheck,
  ScrollText,
  ShieldAlert,
  Sun,
  SunMoon,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Sheet, SheetContent, SheetTitle } from "@/components/ui/sheet";
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from "@/components/ui/tooltip";
import { api, type HostState, type Job, type PairingRequest } from "@/lib/api";
import { useConnection, useOnline } from "@/lib/live";
import { isType, useQuery } from "@/lib/query";
import { useSession } from "@/lib/session";
import { setTheme, useTheme } from "@/lib/theme";
import { dismiss, useToasts } from "@/lib/toast";
import { cn } from "@/lib/utils";
import { CommandPalette } from "./palette";
import { StatusBadge } from "./status";
import { ThemeToggle } from "./theme-toggle";

export function Banner() {
  return (
    <p className="shrink-0 border-b border-border bg-secondary px-3 py-1 text-center text-xs text-secondary-foreground sm:px-4 sm:py-1.5 sm:text-sm">
      Vahak is polite by design: it honours robots.txt, and it does not rotate proxies or hide traffic.
    </p>
  );
}

/** Three ticks, evenly spaced: the pace of a polite crawl. */
export function Mark({ className }: { className?: string }) {
  return (
    <svg viewBox="0 0 24 24" aria-hidden className={cn("size-6", className)}>
      <rect x="1.5" y="6" width="4" height="12" rx="1.5" fill="currentColor" />
      <rect x="10" y="6" width="4" height="12" rx="1.5" fill="currentColor" />
      <rect x="18.5" y="6" width="4" height="12" rx="1.5" fill="currentColor" />
    </svg>
  );
}

type NavItem = {
  to: string;
  label: string;
  icon: typeof LayoutDashboard;
  end?: boolean;
  count?: "devices" | "jobs" | "hosts";
  key: string;
  group: "Fleet" | "Automation" | "System";
};

const NAV: NavItem[] = [
  { to: "/", label: "Overview", icon: LayoutDashboard, key: "o", end: true, group: "Fleet" },
  { to: "/devices", label: "Devices", icon: Monitor, key: "d", count: "devices", group: "Fleet" },
  { to: "/sources", label: "Sources", icon: Globe, key: "s", group: "Fleet" },
  { to: "/bundles", label: "Bundles", icon: PackageCheck, key: "b", group: "Fleet" },
  { to: "/jobs", label: "Jobs", icon: ListChecks, key: "j", count: "jobs", group: "Fleet" },
  { to: "/schedules", label: "Schedules", icon: CalendarClock, key: "r", group: "Automation" },
  { to: "/hosts", label: "Hosts", icon: ShieldAlert, key: "h", count: "hosts", group: "Automation" },
  { to: "/storage", label: "Storage", icon: HardDrive, key: "t", group: "Automation" },
  { to: "/alerts", label: "Alerts", icon: Bell, key: "a", group: "Automation" },
  { to: "/events", label: "Events", icon: ScrollText, key: "e", group: "System" },
  { to: "/license", label: "License", icon: KeyRound, key: "l", group: "System" },
];

const NAV_GROUPS: ("Fleet" | "Automation" | "System")[] = ["Fleet", "Automation", "System"];

function useNavCounts() {
  const { data } = useQuery(
    "nav-counts",
    async () => {
      const [requests, jobs, hosts] = await Promise.all([
        api<{ requests: PairingRequest[] }>("GET", "/pairing-requests"),
        api<{ jobs: Job[] }>("GET", "/jobs"),
        api<{ entries: HostState[] }>("GET", "/rate-state"),
      ]);
      return {
        devices: requests.requests.length,
        jobs: jobs.jobs.filter((j) => j.status === "running" || j.status === "queued").length,
        hosts: hosts.entries.length,
        decide: jobs.jobs.filter((j) => j.status === "partially_completed").length,
      };
    },
    { on: isType("pairing_request", "device", "job", "source", "host"), every: 30_000 },
  );
  return data;
}

/** The tab title carries what waits on you, so it shows from another tab. */
function useAttentionTitle() {
  const counts = useNavCounts();
  const waiting = counts ? counts.devices + counts.decide : 0;
  useEffect(() => {
    document.title = waiting ? `(${waiting}) Vahak` : "Vahak";
    return () => void (document.title = "Vahak");
  }, [waiting]);
}

function OfflineNotice() {
  const online = useOnline();
  if (online) return null;
  return (
    <p role="alert" className="shrink-0 border-b border-warn/30 bg-warn-soft px-4 py-1.5 text-center text-sm text-warn">
      This computer is offline. Changes stop appearing and nothing can be saved until it is back.
    </p>
  );
}

function NavItems({ onNavigate }: { onNavigate?: () => void }) {
  const counts = useNavCounts();
  return (
    <nav aria-label="Screens" className="flex flex-col gap-4">
      {NAV_GROUPS.map((group) => (
        <div key={group} className="flex flex-col gap-0.5">
          <div className="px-3 pb-1 text-[11px] font-medium tracking-wider text-rail-muted/75 uppercase">
            {group}
          </div>
          {NAV.filter((item) => item.group === group).map((item) => {
            const n = item.count ? counts?.[item.count] : undefined;
            return (
              <NavLink
                key={item.to}
                to={item.to}
                end={item.end ?? false}
                onClick={onNavigate}
                className={({ isActive }) =>
                  cn(
                    "flex h-9 items-center gap-3 rounded-md px-3 text-sm transition-colors",
                    isActive
                      ? "bg-rail-active font-medium text-rail-foreground"
                      : "text-rail-muted hover:bg-rail-active/60 hover:text-rail-foreground",
                  )
                }
              >
                <item.icon aria-hidden className="size-4 shrink-0" />
                <span className="flex-1">{item.label}</span>
                {n ? (
                  <span
                    className={cn(
                      "min-w-5 rounded-full px-1.5 text-center text-xs tabular-nums",
                      item.count === "jobs" ? "bg-rail-border text-rail-foreground" : "bg-warn-soft text-warn",
                    )}
                    aria-label={`${n} ${item.count === "devices" ? "waiting for approval" : item.count === "jobs" ? "active" : "backing off or blocked"}`}
                  >
                    {n}
                  </span>
                ) : null}
              </NavLink>
            );
          })}
        </div>
      ))}
    </nav>
  );
}

function RailBody({ onNavigate }: { onNavigate?: () => void }) {
  const { me } = useSession();
  const edition = me.entitlements?.edition ?? "community";
  return (
    <div className="flex h-full flex-col gap-5 p-3">
      <div className="flex items-center gap-2.5 px-3 pt-2 text-rail-foreground">
        <Mark className="text-good" />
        <span className="text-lg font-semibold tracking-tight">Vahak</span>
        <span className="ml-auto rounded border border-rail-border px-1.5 py-0.5 font-mono text-[10px] tracking-wide text-rail-muted uppercase">
          {edition}
        </span>
      </div>
      <NavItems onNavigate={onNavigate} />
      <div className="mt-auto border-t border-rail-border px-3 pt-3 text-xs text-rail-muted">
        <div className="truncate font-medium text-rail-foreground">{me.org.name}</div>
        {me.pilot_key_fingerprint ? (
          <div className="mt-1 flex items-center gap-1.5">
            <KeyRound aria-hidden className="size-3 shrink-0" />
            <span className="truncate mono" title={me.pilot_key_fingerprint}>
              {me.pilot_key_fingerprint.replace("sha256:", "").slice(0, 16)}
            </span>
          </div>
        ) : (
          <div className="mt-1">No signing key yet</div>
        )}
      </div>
    </div>
  );
}

function LiveIndicator() {
  const online = useOnline();
  const state = useConnection();
  const text = !online ? "Offline" : state === "live" ? "Live" : state === "connecting" ? "Connecting" : "Reconnecting";
  const tip = !online
    ? "This computer has no network."
    : state === "live"
      ? "Changes appear as they happen."
      : state === "connecting"
        ? "Opening the live connection."
        : "The live connection dropped. What you see may be out of date until it returns.";
  return (
    <Tooltip>
      <TooltipTrigger
        render={
          <span
            role="status"
            className="inline-flex items-center gap-2 rounded-full px-2.5 py-1 text-xs text-muted-foreground"
          />
        }
      >
        <span
          aria-hidden
          className={cn(
            "size-2 rounded-full",
            online && state === "live" ? "bg-good" : "bg-warn tick-running",
          )}
        />
        {text}
      </TooltipTrigger>
      <TooltipContent>{tip}</TooltipContent>
    </Tooltip>
  );
}

function UserMenu() {
  const { me, signOut } = useSession();
  const { theme } = useTheme();
  const choose = setTheme;
  return (
    <DropdownMenu>
      <DropdownMenuTrigger render={<Button variant="ghost" size="sm" aria-label="Account menu" />}>
        <span className="max-w-24 truncate sm:max-w-40">{me.user.email}</span>
      </DropdownMenuTrigger>
      <DropdownMenuContent className="w-60">
        <DropdownMenuLabel>
          <div className="text-sm font-medium text-foreground">{me.user.name ?? me.user.email}</div>
          <div className="text-xs">{me.org.name}</div>
          {me.user.read_only && (
            <div className="mt-1.5">
              <StatusBadge value="read-only" tone="warn" label="read-only login" />
            </div>
          )}
        </DropdownMenuLabel>
        <DropdownMenuSeparator />
        <DropdownMenuItem onClick={() => choose("light")}>
          <Sun /> Light {theme === "light" && <span className="ml-auto text-xs">on</span>}
        </DropdownMenuItem>
        <DropdownMenuItem onClick={() => choose("dark")}>
          <Moon /> Dark {theme === "dark" && <span className="ml-auto text-xs">on</span>}
        </DropdownMenuItem>
        <DropdownMenuItem onClick={() => choose("system")}>
          <SunMoon /> Match system {theme === "system" && <span className="ml-auto text-xs">on</span>}
        </DropdownMenuItem>
        <DropdownMenuSeparator />
        <DropdownMenuItem onClick={() => void signOut()}>
          <LogOut /> Sign out
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

function Toaster() {
  const toasts = useToasts();
  return (
    <div
      aria-live="polite"
      className="pointer-events-none fixed right-4 bottom-4 z-[60] flex w-[min(24rem,calc(100vw-2rem))] flex-col gap-2"
    >
      {toasts.map((t) => (
        <div
          key={t.id}
          role={t.tone === "bad" ? "alert" : "status"}
          className={cn(
            "pointer-events-auto flex items-start gap-3 rounded-lg border px-3.5 py-2.5 text-sm shadow-lg animate-in fade-in-0 slide-in-from-bottom-2",
            t.tone === "good" && "border-good/30 bg-card text-foreground",
            t.tone === "bad" && "border-bad/40 bg-bad-soft text-bad",
            t.tone === "info" && "border-border bg-card",
          )}
        >
          <span aria-hidden className={cn("mt-1.5 size-2 shrink-0 rounded-full", t.tone === "good" ? "bg-good" : t.tone === "bad" ? "bg-bad" : "bg-idle")} />
          <span className="flex-1">{t.text}</span>
          <button
            type="button"
            className="text-xs underline underline-offset-2 opacity-70 hover:opacity-100"
            onClick={() => dismiss(t.id)}
          >
            Dismiss
          </button>
        </div>
      ))}
    </div>
  );
}

export function AppShell() {
  const [open, setOpen] = useState(false);
  const { me } = useSession();
  useAttentionTitle();
  return (
    <TooltipProvider>
      <a
        href="#main"
        className="sr-only z-[70] rounded-md bg-primary px-3 py-2 text-primary-foreground focus:not-sr-only focus:absolute focus:top-2 focus:left-2"
      >
        Skip to content
      </a>
      <div className="flex min-h-0 flex-1">
        <aside className="hidden w-56 shrink-0 overflow-y-auto border-r border-rail-border bg-rail text-rail-foreground md:block">
          <RailBody />
        </aside>
        <div className="flex min-w-0 flex-1 flex-col">
          <OfflineNotice />
          <div className="flex h-12 shrink-0 items-center gap-2 border-b border-border bg-background px-3 md:px-6">
            <Sheet open={open} onOpenChange={setOpen}>
              <Button
                variant="ghost"
                size="icon"
                className="md:hidden"
                aria-label="Open the menu"
                onClick={() => setOpen(true)}
              >
                <Menu />
              </Button>
              <SheetContent side="left" className="bg-rail text-rail-foreground">
                <SheetTitle className="sr-only">Menu</SheetTitle>
                <RailBody onNavigate={() => setOpen(false)} />
              </SheetContent>
            </Sheet>
            <span className="hidden items-center gap-2 font-semibold min-[420px]:flex md:hidden">
              <Mark className="size-5 text-good" /> Vahak
            </span>
            <div className="ml-auto flex items-center gap-1.5">
              <CommandPalette screens={NAV} />
              <LiveIndicator />
              {me.user.read_only && (
                <>
                  <Tooltip>
                    <TooltipTrigger
                      render={
                        <span className="hidden items-center gap-1.5 rounded-full border border-warn/40 bg-warn-soft px-2.5 py-0.5 text-xs font-medium text-warn sm:inline-flex">
                          <span aria-hidden className="size-1.5 rounded-full bg-warn" />
                          Demo · Read-only
                        </span>
                      }
                    />
                    <TooltipContent>Live fleet view with write actions disabled.</TooltipContent>
                  </Tooltip>
                  <Button
                    variant="default"
                    size="sm"
                    className="h-7 px-2.5 text-xs"
                    render={
                      <a
                        href={me.docs_url ?? "https://vahak.tech/docs/"}
                        target="_blank"
                        rel="noopener noreferrer"
                      >
                        Get Vahak
                        <ExternalLink className="ml-1 size-3" />
                      </a>
                    }
                  />
                </>
              )}
              <ThemeToggle />
              <UserMenu />
            </div>
          </div>
          <main id="main" className="min-h-0 flex-1 overflow-y-auto px-4 py-6 md:px-8 md:py-8">
            <div className="mx-auto max-w-6xl">
              <Outlet />
            </div>
          </main>
        </div>
      </div>
      <Toaster />
    </TooltipProvider>
  );
}
