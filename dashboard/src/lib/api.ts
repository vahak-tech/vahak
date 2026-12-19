// The dashboard calls only /api. The session lives in an HttpOnly cookie, and the
// CSRF token is kept in memory, never in browser storage.

export type LicenseFeatures = {
  scheduled_jobs: boolean;
  alerts_webhooks: boolean;
  mcp_server: boolean;
  pro_recipes: boolean;
  rbac_roles: boolean;
  bundle_approvals: boolean;
  audit_exports: boolean;
  org_api_keys: boolean;
  multi_workspace: boolean;
  sso_oidc: boolean;
};

export type Entitlements = {
  edition: "community" | "pro" | "team" | "enterprise";
  status: "unlicensed" | "active" | "grace" | "expired";
  license_id: string | null;
  holder: string | null;
  email: string | null;
  seats: number | null;
  max_users: number | null;
  lifetime: boolean;
  issued_at: string | null;
  expires_at: string | null;
  grace_until: string | null;
  days_remaining: number | null;
  features: LicenseFeatures;
};

export type Me = {
  user: { email: string; name: string | null; read_only: boolean };
  org: { id: string; name: string };
  csrf_token: string;
  pilot_key_fingerprint: string | null;
  entitlements?: Entitlements;
  docs_url?: string;
};

export type Owner = { name: string | null; contact: string | null; note: string | null };

export type Device = {
  id: string;
  name: string;
  status: "pending" | "paired" | "revoked";
  online: boolean;
  stream_open: boolean;
  paused: boolean;
  platform: string | null;
  vahan_version: string | null;
  protocol_version: string | null;
  egress_ip: string | null;
  last_seen_at: string | null;
  sandbox_status: string | null;
  pinned_key_fingerprint: string | null;
  purge_mode: string | null;
  paired_at: string | null;
  revoked_at: string | null;
  created_at: string;
  owner: Owner;
  capabilities: Record<string, unknown>;
  tags: string[];
  assigned_job_id: string | null;
  current: { attempt_id: string; job_id: string; url: string } | null;
};

export type PairingRequest = {
  id: string;
  device_name: string;
  platform: string | null;
  vahan_version: string | null;
  ip: string | null;
  requested_at: string;
  owner: Owner;
};

export type PairingCode = {
  id: string;
  device_id: string;
  device_name: string;
  origin: "pilot" | "owner_request";
  state: "active" | "used" | "revoked" | "expired";
  expires_at: string | null;
  used_at: string | null;
  created_at: string;
};

export type IssuedCode = PairingCode & { code: string; send_to?: string | null };

export type Job = {
  id: string;
  source_id: string;
  source_name: string;
  name: string | null;
  auto_follow_up?: boolean;
  bundle_id?: string | null;
  parent_job_id: string | null;
  follow_up_job_id?: string | null;
  start_mode: "after_endpoints" | "as_they_arrive";
  parameters?: Record<string, unknown>;
  schedule_id?: string | null;
  on_complete_export_format?: "zip" | "jsonl" | "csv" | null;
  on_complete_storage_target_id?: string | null;
  on_complete_webhook_url?: string | null;
  on_complete_changed_only?: boolean;
  on_complete_unwrap_json?: boolean;
  target_tags?: string[];
  fanout_mode?: "any_one" | "per_tag";
  status: string;
  counts: Record<string, number>;
  discovered_count?: number;
  requests_count?: number;
  first_target_url?: string | null;
  total_pages: number;
  total_failed_urls: number;
  has_instruction: boolean;
  last_error: string | null;
  queued_at: string | null;
  started_at: string | null;
  finished_at: string | null;
  created_at: string;
};

export type DiscoveredLink = {
  id: string;
  url: string;
  discovered_from_url: string | null;
  source_attempt_id: string | null;
  created_at: string;
  already_seen_in_chain: boolean;
};

export type Target = {
  id: string;
  url: string;
  status: string;
  attempts_made: number;
  origin: string | null;
  required_tag?: string | null;
  updated_at: string;
};

export type Attempt = {
  id: string;
  target_id: string;
  device_id: string;
  device_name: string;
  url: string;
  number: number;
  retry_of: string | null;
  status: string;
  http_status: number | null;
  egress_ip: string | null;
  started_at: string;
  scheduled_start_at?: string | null;
  finished_at: string | null;
  error: string | null;
  kind: string;
  bytes_in: number | null;
  bytes_out: number | null;
  navigations_seen: number | null;
  sandbox_exit_code?: number | null;
  sandbox_killed_by_limit?: string | null;
  logs?: string[];
};

export type DeviceHeartbeat = {
  id: string;
  at: string;
  cpu_percent: number;
  ram_percent: number;
  active_job_id: string | null;
};

export type JobDetail = Job & {
  targets: Target[];
  attempts: Attempt[];
  discovered_links?: DiscoveredLink[];
};

export type PageCopy = {
  id: string;
  location: "device" | "s3" | "server";
  status: "pending" | "stored" | "failed";
  device_id: string | null;
  storage_target_id: string | null;
  export_id: string | null;
  purge_request_id: string | null;
  object_key: string | null;
  size_bytes: number | null;
  stored_at: string | null;
  downloaded_at: string | null;
  deleted_at: string | null;
};

export type PageRecord = {
  id: string;
  job_id: string;
  attempt_id: string;
  device_id: string;
  client_uid?: string;
  url: string;
  final_url: string | null;
  http_status: number | null;
  error: string | null;
  fetched_at: string;
  content_hash: string | null;
  previous_page_id?: string | null;
  previous_hash?: string | null;
  changed?: boolean | null;
  required_tag?: string | null;
  size_bytes: number | null;
  locations?: ("device" | "s3" | "server")[];
  copies?: PageCopy[];
};

export type PageDiffResponse = {
  page_id: string;
  url: string;
  required_tag: string | null;
  changed: boolean | null;
  content_hash: string | null;
  previous_hash: string | null;
  previous_page_id: string | null;
  has_previous: boolean;
  mode: "none" | "unavailable" | "binary" | "text" | "json";
  artifacts?: string[];
  previous_artifacts?: string[];
  added_lines?: number;
  removed_lines?: number;
  hunks: string[];
  truncated?: boolean;
  delta_summary?: string | null;
  json_diff: {
    added: { key: string; new: unknown }[];
    removed: { key: string; old: unknown }[];
    modified: { key: string; old: unknown; new: unknown }[];
    total_changes: number;
  } | null;
};

export type JobSchedule = {
  id: string;
  source_id: string;
  source_name: string;
  name: string;
  enabled: boolean;
  kind: "interval" | "cron";
  interval_seconds: number | null;
  cron_expr: string | null;
  timezone: string;
  jitter_seconds: number;
  starts_at: string | null;
  ends_at: string | null;
  max_runs: number | null;
  run_count: number;
  quiet_window_start: string | null;
  quiet_window_end: string | null;
  quiet_window_policy: "skip" | "defer";
  urls: string[];
  parameters: Record<string, unknown>;
  allow_concurrent: boolean;
  overlap_policy: "skip" | "allow" | "queue" | "cancel_previous";
  misfire_policy: "skip" | "run_once" | "catchup";
  misfire_grace_seconds: number | null;
  queued_runs: number;
  max_consecutive_failures: number | null;
  consecutive_failures: number;
  last_status: string | null;
  last_error: string | null;
  paused_reason: string | null;
  on_complete_export_format: "zip" | "jsonl" | "csv" | null;
  on_complete_storage_target_id: string | null;
  on_complete_webhook_url: string | null;
  on_complete_changed_only?: boolean;
  on_complete_unwrap_json?: boolean;
  target_tags?: string[];
  fanout_mode?: "any_one" | "per_tag";
  has_webhook_secret: boolean;
  next_slot_at: string | null;
  next_run_at: string;
  last_run_at: string | null;
  last_job_id: string | null;
  created_at: string;
};

export type ScheduleRun = {
  id: string;
  schedule_id: string;
  job_id: string | null;
  scheduled_for: string;
  triggered_at: string;
  finished_at: string | null;
  trigger_kind: "scheduled" | "manual" | "catchup" | "queued";
  outcome: "triggered" | "completed" | "partially_completed" | "failed" | "aborted" | "skipped";
  skip_reason: string | null;
  drift_ms: number | null;
  resolved_parameters: Record<string, unknown>;
  error: string | null;
  created_at: string;
};

export type SchedulePreviewSlot = {
  scheduled_for: string;
  run_at: string;
  local_time: string;
};

export type AlertChannel = {
  id: string;
  name: string;
  kind: "webhook" | "slack" | "discord" | "email";
  enabled: boolean;
  events: string[];
  source_id: string | null;
  endpoint_url: string | null;
  has_secret: boolean;
  config: Record<string, unknown>;
  created_at: string;
};

export type AlertDelivery = {
  id: string;
  channel_id: string;
  event_type: string;
  status: "sent" | "failed";
  http_status: number | null;
  error: string | null;
  payload: Record<string, unknown>;
  created_at: string;
};

export type StorageTarget = {
  id: string;
  name: string;
  kind: "s3";
  endpoint_url: string | null;
  region: string;
  bucket: string;
  prefix: string;
  access_key_preview: string;
  created_at: string;
  archived_at: string | null;
};

export type BundleRecipe = {
  id: string;
  title: string;
  summary: string;
  runtime: "standard" | "browser";
  tags: string[];
  manifest: Record<string, unknown>;
  script: string;
  readme: string;
};

export type SeedDiscoveryResult = {
  kind: "sitemap" | "sitemapindex" | "rss" | "atom";
  urls: string[];
  total: number;
};

export type ExportRecord = {
  id: string;
  job_id: string | null;
  source_id: string | null;
  storage_target_id: string | null;
  format: "zip" | "jsonl" | "csv";
  status: "pending" | "ready" | "failed";
  object_key: string | null;
  stored_locally: boolean;
  total_pages: number;
  size_bytes: number | null;
  changed_only?: boolean;
  unwrap_json?: boolean;
  error: string | null;
  completed_at: string | null;
  expires_at: string | null;
  created_at: string;
};

export type PurgeRecord = {
  id: string;
  scope: "page" | "job" | "source" | "device";
  target_id: string;
  status: "pending" | "completed" | "partial" | "failed";
  include_offloaded: boolean;
  total_requested: number;
  deleted_count: number;
  completed_at: string | null;
  created_at: string;
};

export type RateRule = {
  id: string;
  scope: "host" | "registrable_domain";
  name: string;
  min_interval_ms: number;
  max_concurrency: number;
};

export type Source = {
  id: string;
  name: string;
  base_url: string;
  instruction: {
    bundle_id: string;
    sha256: string;
    version: number;
    entrypoint: string;
    params?: Record<string, unknown>;
  } | null;
  block_policy: string;
  store_on_server: boolean;
  storage_target_id: string | null;
  storage_mode: "reactive" | "periodic" | "one_time" | null;
  storage_interval: number | null;
  target_tags?: string[];
  fanout_mode?: "any_one" | "per_tag";
  total_runs: number;
  last_run_at: string | null;
  last_run_status: string | null;
  created_at: string;
  archived_at: string | null;
  rate_rules: RateRule[];
  warnings: { rule_id: string; kind: string; message?: string }[];
};

export type Bundle = {
  id: string;
  name: string;
  version: number;
  sha256: string;
  size_bytes: number;
  manifest: {
    entrypoint: string;
    python_version?: string;
    packages?: string[];
    allowed_hosts: string[];
    needs_browser?: boolean;
    parameters_schema?: Record<string, unknown> | null;
    limits: {
      memory_mb: number;
      cpus: number;
      pids: number;
      timeout_s: number;
      output_bytes?: number;
    };
  };
  signing_key_fingerprint: string;
  expires_at: string | null;
  created_at: string;
};

export type HostState = {
  host: string;
  egress_ip: string;
  state: "backing_off" | "blocked" | "healthy";
  backoff_until: string | null;
};

export type TrailEvent = {
  id: string;
  at: string;
  actor_type: string;
  actor_id: string | null;
  action: string;
  object_type: string | null;
  object_id: string | null;
  detail: Record<string, unknown>;
};

export class ApiError extends Error {
  constructor(
    public status: number,
    public code: string,
    message: string,
    public details: Record<string, unknown> = {},
  ) {
    super(message);
  }
}

let csrf = "";
let onSignedOut = () => {};
export const whenSignedOut = (handler: () => void) => {
  onSignedOut = handler;
};
export const signedOut = () => onSignedOut();

export const errorText = (problem: unknown) =>
  problem instanceof Error ? problem.message : "Something went wrong.";

/** Field-level problems the server sends on a 400, as readable lines. */
export function fieldProblems(problem: unknown): string[] {
  if (!(problem instanceof ApiError)) return [];
  const fields = problem.details?.fields;
  if (!Array.isArray(fields)) return [];
  return fields.map((f) => `${f.field}: ${f.problem}`);
}

const TIMEOUT_MS = 20_000;
const sleep = (ms: number) => new Promise((resolve) => window.setTimeout(resolve, ms));

/** Identical reads that overlap share one request: a burst of live changes asks once. */
const reading = new Map<string, Promise<unknown>>();

async function send<T>(method: string, path: string, body?: unknown): Promise<T> {
  const headers: Record<string, string> = {};
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (method !== "GET" && csrf) headers["X-CSRF-Token"] = csrf;
  let response: Response;
  try {
    response = await fetch(`/api${path}`, {
      method,
      headers,
      credentials: "same-origin",
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: AbortSignal.timeout(TIMEOUT_MS),
    });
  } catch (problem) {
    const slow = problem instanceof DOMException && problem.name === "TimeoutError";
    throw new ApiError(
      0,
      slow ? "timeout" : "unreachable",
      slow ? "The server took too long to answer." : "The server cannot be reached.",
    );
  }
  if (!response.ok) {
    const error = (await response.json().catch(() => null))?.error;
    if (response.status === 401 && path !== "/auth/login") onSignedOut();
    const wait = response.headers.get("Retry-After");
    throw new ApiError(
      response.status,
      error?.code ?? "unknown",
      (error?.message ?? `HTTP ${response.status}`) + (wait ? ` Try again in ${wait} seconds.` : ""),
      { ...(error?.details ?? {}), retry_after: wait ? Number(wait) : undefined },
    );
  }
  const data = response.status === 204 ? undefined : await response.json();
  if (data?.csrf_token) csrf = data.csrf_token;
  return data as T;
}

/** A read worth repeating: the network dropped or the server was briefly unavailable. */
const transient = (problem: unknown) =>
  problem instanceof ApiError && (problem.status === 0 || [502, 503, 504].includes(problem.status));

export function api<T = void>(method: string, path: string, body?: unknown): Promise<T> {
  if (method !== "GET") return send<T>(method, path, body);
  const shared = reading.get(path);
  if (shared) return shared as Promise<T>;
  const read = (async () => {
    for (let attempt = 0; ; attempt++) {
      try {
        return await send<T>(method, path);
      } catch (problem) {
        // Reads are safe to repeat. Two quick retries hide a blip; a real outage still shows.
        if (attempt >= 2 || !transient(problem)) throw problem;
        await sleep(400 * 3 ** attempt);
      }
    }
  })().finally(() => reading.delete(path));
  reading.set(path, read);
  return read;
}

const toBase64 = (text: string) =>
  btoa(Array.from(new TextEncoder().encode(text), (b) => String.fromCharCode(b)).join(""));

/** Upload an archive with its signature file, as the raw request body. */
export async function uploadBundle(name: string, archive: File, signature: string): Promise<Bundle> {
  let response: Response;
  try {
    response = await fetch("/api/bundles", {
      method: "POST",
      credentials: "same-origin",
      headers: {
        "Content-Type": "application/zip",
        "X-CSRF-Token": csrf,
        "X-Vahak-Bundle-Name": encodeURIComponent(name),
        "X-Vahak-Signature": toBase64(signature),
      },
      body: archive,
    });
  } catch {
    throw new ApiError(0, "unreachable", "The server cannot be reached.");
  }
  const data = await response.json().catch(() => null);
  if (!response.ok) {
    throw new ApiError(
      response.status,
      data?.error?.code ?? "unknown",
      data?.error?.message ?? `HTTP ${response.status}`,
      data?.error?.details ?? {},
    );
  }
  return data as Bundle;
}

/** Fetch raw page content or export archives through /api with ApiError handling. */
export async function fetchBinary(path: string): Promise<{ blob: Blob; filename?: string; contentType: string }> {
  let response: Response;
  try {
    response = await fetch(`/api${path}`, {
      method: "GET",
      credentials: "same-origin",
      signal: AbortSignal.timeout(45_000),
    });
  } catch (problem) {
    const slow = problem instanceof DOMException && problem.name === "TimeoutError";
    throw new ApiError(
      0,
      slow ? "timeout" : "unreachable",
      slow ? "Timed out waiting for page content." : "The server cannot be reached.",
    );
  }
  if (!response.ok) {
    const error = (await response.json().catch(() => null))?.error;
    if (response.status === 401) onSignedOut();
    throw new ApiError(
      response.status,
      error?.code ?? "unknown",
      error?.message ?? `HTTP ${response.status}`,
      error?.details ?? {},
    );
  }
  const disp = response.headers.get("Content-Disposition") ?? "";
  const match = /filename="?([^";]+)"?/i.exec(disp);
  return {
    blob: await response.blob(),
    filename: match?.[1],
    contentType: response.headers.get("Content-Type") ?? "application/octet-stream",
  };
}
