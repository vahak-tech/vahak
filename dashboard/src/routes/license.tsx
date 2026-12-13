import { useState, type FormEvent } from "react";
import { AlertTriangle, Check, KeyRound, Terminal, Trash2, X } from "lucide-react";
import { Ago, Confirm, WriteButton, useAction } from "@/components/app/helpers";
import { McpSetupDialog } from "@/components/app/mcp-modal";
import { ErrorState, KeyValues, LoadingRows, PageHeader, Section } from "@/components/app/page";
import { StatusBadge } from "@/components/app/status";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { api, errorText, type Entitlements } from "@/lib/api";
import { isType, useQuery } from "@/lib/query";
import { useReadOnly } from "@/lib/session";
import { toast } from "@/lib/toast";
import { absolute, words } from "@/lib/utils";

type LicenseResponse = { installed: boolean; license: Entitlements };

const FEATURE_LABELS: [keyof Entitlements["features"], string][] = [
  ["scheduled_jobs", "Timezone/DST Cron, Quiet Windows & Circuit Breaker (Pro)"],
  ["alerts_webhooks", "Slack/Discord/SMTP Alerts, HMAC Webhooks & Completion Sinks (Pro)"],
  ["mcp_server", "17-Tool MCP Server: stdio & /api/mcp HTTP (Pro)"],
  ["rbac_roles", "Multi-User Role-Based Access Control / RBAC (Team)"],
  ["bundle_approvals", "Two-Person Signed-Bundle Approvals (Team)"],
  ["audit_exports", "Compliance & Execution Audit Log Exports (Team)"],
  ["org_api_keys", "Scoped Organization API Keys / Bearer (Team)"],
  ["multi_workspace", "Multi-Workspace Isolation: dev / staging / prod (Team)"],
  ["sso_oidc", "SSO / OIDC (Enterprise)"],
];

const EDITIONS = [
  {
    name: "Pro",
    badge: "Available Now",
    badgeTone: "bg-good-soft text-good",
    price: "$75/yr",
    lifetimeHighlight: "$300 lifetime · 1 operator",
    meta: "1 operator only · lifetime applies strictly to Pro",
    featured: true,
    items: [
      "Everything in Community, plus:",
      "Timezone & DST-aware cron and interval schedules",
      "Quiet windows, jitter, overlap & misfire recovery",
      "Circuit-breaker auto-pause on consecutive failures",
      "Slack, Discord & SMTP email alerts",
      "HMAC-SHA256 signed outbound webhooks",
      "Structured JSON-delta change summaries in alerts",
      "Automatic .zip / .jsonl / .csv completion sinks (S3 & webhooks)",
      "17-tool MCP server (vahak mcp stdio & /api/mcp HTTP)",
      "Supports ongoing open-source development (Starter recipes remain free in Community.)",
    ],
  },
  {
    name: "Team",
    badge: "v0.4.0 Upcoming",
    badgeTone: "bg-warn-soft text-warn",
    price: "$85/seat/yr",
    meta: "2+ seats ($170/yr min), annual only · no lifetime",
    featured: false,
    items: [
      "Everything in Pro, plus:",
      "Multi-user Role-Based Access Control (RBAC)",
      "Two-person signed-bundle approvals (author vs. prod approver)",
      "Scoped organization API keys (Bearer)",
      "Multi-workspace isolation (dev / staging / prod)",
      "Compliance & execution audit log exports",
      "Priority team support",
    ],
  },
];

export function License() {
  const readOnly = useReadOnly();
  const [token, setToken] = useState("");
  const [removing, setRemoving] = useState(false);
  const [mcpOpen, setMcpOpen] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);
  const { busy, run } = useAction();

  const { data, error, loading, reload } = useQuery(
    "license",
    () => api<LicenseResponse>("GET", "/license"),
    { on: isType("license") },
  );

  async function install(e: FormEvent) {
    e.preventDefault();
    setFormError(null);
    const trimmed = token.trim();
    if (!trimmed) return;
    await run(async () => {
      try {
        await api<LicenseResponse>("PUT", "/license", { license_key: trimmed });
        setToken("");
      } catch (problem) {
        setFormError(errorText(problem));
        throw problem;
      }
    }, "Commercial license installed.");
    reload();
  }

  const lic = data?.license;

  return (
    <>
      <PageHeader
        title="License"
        description="Community ($0) includes unlimited Vahans, runs, S3 storage, Data Relay, exports, and starter recipes. Pro ($75/yr or $300 lifetime) and upcoming Team ($85/seat/yr) unlock commercial capabilities via offline signed keys."
        actions={
          <div className="flex flex-wrap gap-2">
            <Button type="button" variant="outline" onClick={() => setMcpOpen(true)}>
              <Terminal /> MCP setup
            </Button>
            {data?.installed && !readOnly && (
              <WriteButton variant="outline" disabled={busy} onClick={() => setRemoving(true)}>
                <Trash2 /> Remove license
              </WriteButton>
            )}
          </div>
        }
      />

      {error && !data && <ErrorState error={error} retry={reload} />}
      {loading && !data && <LoadingRows />}

      {lic && (
        <>
          <div className="mb-6 flex flex-col gap-3">
            {lic.status === "grace" && (
              <Alert variant="warn">
                <AlertTriangle />
                <AlertTitle>License in 14-day grace period</AlertTitle>
                <AlertDescription>
                  Your {words(lic.edition)} license expired <Ago value={lic.expires_at} />. Paid
                  features remain active until {absolute(lic.grace_until)} ({lic.days_remaining ?? 0}{" "}
                  day(s) remaining) before falling back to Community.
                </AlertDescription>
              </Alert>
            )}
            {lic.status === "expired" && (
              <Alert variant="bad">
                <AlertTriangle />
                <AlertTitle>License expired — running in Community mode</AlertTitle>
                <AlertDescription>
                  Your {words(lic.edition)} license passed its grace period on{" "}
                  {absolute(lic.grace_until)}. Core jobs, Vahans, S3 offload, exports, and existing
                  accounts continue working normally; paid features are disabled until renewed.
                </AlertDescription>
              </Alert>
            )}
          </div>

          <Section title="Active license">
            <KeyValues
              items={[
                [
                  "Edition",
                  <span key="ed" className="inline-flex items-center gap-2 font-medium">
                    {words(lic.edition)}
                    <StatusBadge value={lic.status} />
                  </span>,
                ],
                ["Holder", lic.holder ? `${lic.holder}${lic.email ? ` <${lic.email}>` : ""}` : "Community ($0, single operator)"],
                ["Seats (non-read-only)", lic.max_users === null ? "Unlimited" : String(lic.max_users)],
                [
                  "Expiration",
                  lic.lifetime
                    ? "Lifetime"
                    : lic.expires_at
                      ? absolute(lic.expires_at)
                      : "Never (Community)",
                ],
              ]}
            />
          </Section>

          <Section title="Capabilities">
            <div className="grid max-w-2xl gap-2 sm:grid-cols-2">
              {FEATURE_LABELS.map(([key, label]) => {
                const enabled = lic.features[key];
                return (
                  <div key={key} className="flex items-center gap-2 rounded-md border border-border px-3 py-2 text-sm">
                    {enabled ? (
                      <Check className="size-4 text-good shrink-0" />
                    ) : (
                      <X className="size-4 text-muted-foreground shrink-0" />
                    )}
                    <span className={enabled ? "text-foreground" : "text-muted-foreground"}>
                      {label}
                    </span>
                  </div>
                );
              })}
            </div>
          </Section>

          <Section
            title="Editions & pricing"
            description="Community ($0 forever) keeps core pipelines and all starter recipes free. Upgrade with an offline Ed25519 key when you need Pro automation or upcoming Team governance."
          >
            <div className="grid max-w-4xl gap-4 md:grid-cols-2">
              {EDITIONS.map((tier) => (
                <div
                  key={tier.name}
                  className={
                    tier.featured
                      ? "rounded-lg border border-good/50 bg-card p-5 ring-1 ring-good/20"
                      : "rounded-lg border border-border bg-card p-5"
                  }
                >
                  <div className="flex items-center justify-between gap-2">
                    <h3 className="text-base font-semibold text-foreground">{tier.name}</h3>
                    <span className={`rounded-full px-2 py-0.5 font-mono text-[11px] font-medium ${tier.badgeTone}`}>
                      {tier.badge}
                    </span>
                  </div>
                  <div className="mt-2.5 flex flex-wrap items-center gap-2">
                    <span className="text-xl font-bold tabular-nums text-foreground">{tier.price}</span>
                    {tier.lifetimeHighlight && (
                      <span className="rounded-md border border-good/35 bg-good-soft px-2.5 py-0.5 text-xs font-bold tabular-nums text-good">
                        or {tier.lifetimeHighlight}
                      </span>
                    )}
                  </div>
                  <p className="mt-1 text-xs text-muted-foreground">{tier.meta}</p>
                  <ul className="mt-3.5 space-y-1.5 border-t border-border pt-3 text-sm">
                    {tier.items.map((item) => (
                      <li key={item} className="flex items-start gap-2">
                        <Check className="mt-0.5 size-4 shrink-0 text-good" />
                        <span className="text-foreground/85">{item}</span>
                      </li>
                    ))}
                  </ul>
                </div>
              ))}
            </div>
          </Section>

          <Section
            title="Install or replace key"
            description="Paste an offline signed `vhk_lic_...` key. Keys are verified locally using the embedded Ed25519 vendor public key with no phone-home."
          >
            <form onSubmit={install} className="grid max-w-2xl gap-3">
              <Textarea
                aria-label="Commercial license key"
                value={token}
                onChange={(e) => setToken(e.target.value)}
                placeholder="vhk_lic_..."
                spellCheck={false}
                className="min-h-24 font-mono text-xs"
                disabled={readOnly}
              />
              {formError && (
                <p role="alert" className="text-sm text-bad">
                  {formError}
                </p>
              )}
              <div>
                <WriteButton type="submit" disabled={busy || readOnly || !token.trim()}>
                  <KeyRound /> Install license key
                </WriteButton>
              </div>
            </form>
          </Section>
        </>
      )}

      <McpSetupDialog open={mcpOpen} onOpenChange={setMcpOpen} />

      <Confirm
        open={removing}
        onOpenChange={setRemoving}
        title="Remove commercial license?"
        confirm="Remove license"
        destructive
        onConfirm={async () => {
          try {
            await api("DELETE", "/license");
            toast.done("Reverted to Community ($0).");
            reload();
          } catch (problem) {
            toast.fail(errorText(problem));
          }
        }}
      >
        Core jobs, Vahans, storage targets, exports, and existing accounts keep working. Paid Pro
        and Team features will turn off.
      </Confirm>
    </>
  );
}
