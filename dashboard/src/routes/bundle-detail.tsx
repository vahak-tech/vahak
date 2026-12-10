import { Link, useParams } from "react-router";
import { ArrowLeft } from "lucide-react";
import { Ago, CopyButton, Fingerprint } from "@/components/app/helpers";
import { ErrorState, KeyValues, LoadingRows, PageHeader, Section } from "@/components/app/page";
import { StatusBadge } from "@/components/app/status";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { api, type Bundle, type Source } from "@/lib/api";
import { isType, useQuery } from "@/lib/query";
import { useSession } from "@/lib/session";
import { absolute, bytes } from "@/lib/utils";
import { ExpiryBadge, expiry } from "./bundles";

export function BundleDetail() {
  const { id = "" } = useParams();
  const { me } = useSession();
  const { data, error, loading, reload } = useQuery(
    `bundle:${id}`,
    async () => {
      const [bundles, sources] = await Promise.all([
        api<{ bundles: Bundle[] }>("GET", "/bundles"),
        api<{ sources: Source[] }>("GET", "/sources"),
      ]);
      return { bundles: bundles.bundles, sources: sources.sources };
    },
    { on: isType("bundle", "source") },
  );

  const back = (
    <Link to="/bundles" className="mb-2 inline-flex items-center gap-1 text-sm text-muted-foreground hover:text-foreground">
      <ArrowLeft className="size-3.5" /> Bundles
    </Link>
  );

  if (error && !data) {
    return (
      <>
        <PageHeader title="Bundle" back={back} />
        <ErrorState error={error} retry={reload} />
      </>
    );
  }
  if (loading || !data) {
    return (
      <>
        <PageHeader title="Bundle" back={back} />
        <LoadingRows />
      </>
    );
  }

  const bundle = data.bundles.find((b) => b.id === id);
  if (!bundle) {
    return (
      <>
        <PageHeader title="No such bundle" back={back} />
        <p className="text-sm text-muted-foreground">The address may be wrong.</p>
      </>
    );
  }

  const others = data.bundles
    .filter((b) => b.name === bundle.name && b.id !== bundle.id)
    .sort((a, b) => b.version - a.version);
  const users = data.sources.filter((s) => s.instruction?.bundle_id === bundle.id);
  const m = bundle.manifest;
  const otherKey = me.pilot_key_fingerprint && bundle.signing_key_fingerprint !== me.pilot_key_fingerprint;
  const state = expiry(bundle.expires_at);

  return (
    <>
      <PageHeader
        back={back}
        title={
          <span className="flex flex-wrap items-center gap-3">
            {bundle.name} v{bundle.version}
            <ExpiryBadge value={bundle.expires_at} />
          </span>
        }
        description={`${bytes(bundle.size_bytes)}, added`}
      />
      <p className="-mt-5 mb-6 text-sm text-muted-foreground">
        <Ago value={bundle.created_at} />
      </p>

      <div className="mb-6 flex flex-col gap-3">
        {state === "expired" && (
          <Alert variant="bad">
            <AlertTitle>This script has expired</AlertTitle>
            <AlertDescription>Devices refuse it. Sign it again and add the new version.</AlertDescription>
          </Alert>
        )}
        {state === "soon" && (
          <Alert variant="warn">
            <AlertTitle>This script expires soon</AlertTitle>
            <AlertDescription>
              It stops working on {absolute(bundle.expires_at)}. Sign it again before then.
            </AlertDescription>
          </Alert>
        )}
        {otherKey && (
          <Alert variant="bad">
            <AlertTitle>Signed by a different key</AlertTitle>
            <AlertDescription>
              Devices that pinned your current key refuse this script.
            </AlertDescription>
          </Alert>
        )}
        {m.needs_browser && (
          <Alert variant="warn">
            <AlertTitle>Requires a browser runtime</AlertTitle>
            <AlertDescription>
              This script calls <code>ctx.render()</code>. Devices need a browser-enabled runtime built
              with <code>vahan sandbox install --browser</code>.
            </AlertDescription>
          </Alert>
        )}
      </div>

      <Section title="What it is">
        <KeyValues
          items={[
            ["Entry point", <code key="e">{m.entrypoint}</code>],
            ["Python", m.python_version ?? "—"],
            ["Packages", m.packages?.length ? m.packages.join(", ") : "none"],
            ["Expires", absolute(bundle.expires_at)],
            ["Signed by", <Fingerprint key="f" value={bundle.signing_key_fingerprint} compare={me.pilot_key_fingerprint} />],
          ]}
        />
        <div className="mt-4 flex flex-wrap items-center gap-3 text-sm">
          <span className="text-muted-foreground">Content hash</span>
          <code className="break-all">{bundle.sha256}</code>
          <CopyButton text={bundle.sha256} />
        </div>
      </Section>

      <Section
        title="What it may do"
        description="The sandbox enforces these. A script cannot reach any other site, and it gets one page load per attempt."
      >
        <KeyValues
          items={[
            [
              "Sites it may reach",
              m.allowed_hosts.length ? (
                <ul key="h" className="flex flex-col gap-0.5">
                  {m.allowed_hosts.map((h) => (
                    <li key={h}>
                      <code>{h}</code>
                    </li>
                  ))}
                </ul>
              ) : (
                "source host only"
              ),
            ],
            ["Memory", `${m.limits.memory_mb} MB`],
            ["Processors", String(m.limits.cpus)],
            ["Processes", String(m.limits.pids)],
            ["Time", `${m.limits.timeout_s} s per attempt`],
            ["Output", m.limits.output_bytes ? bytes(m.limits.output_bytes) : "—"],
          ]}
        />
      </Section>

      {m.parameters_schema && (
        <Section
          title="Parameters schema"
          description="Typed inputs rendered automatically when running jobs or schedules with this bundle."
        >
          <pre className="overflow-x-auto rounded-md border bg-muted/40 p-3 font-mono text-xs">
            {JSON.stringify(m.parameters_schema, null, 2)}
          </pre>
        </Section>
      )}

      <Section title="Used by">
        {users.length === 0 ? (
          <p className="text-sm text-muted-foreground">No source uses this version.</p>
        ) : (
          <ul className="flex flex-col gap-1 text-sm">
            {users.map((s) => (
              <li key={s.id}>
                <Link to={`/sources/${s.id}`} className="underline underline-offset-4">
                  {s.name}
                </Link>
              </li>
            ))}
          </ul>
        )}
      </Section>

      {others.length > 0 && (
        <Section title="Other versions">
          <ul className="flex flex-wrap gap-2">
            {others.map((b) => (
              <li key={b.id}>
                <Link to={`/bundles/${b.id}`}>
                  <StatusBadge value="idle" tone="idle" label={`v${b.version}`} />
                </Link>
              </li>
            ))}
          </ul>
        </Section>
      )}
    </>
  );
}
