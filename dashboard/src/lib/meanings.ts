// Plain-language meanings for the codes the server and the Vahans report. They come from the
// server guide ("Things you will see") and the design documents.

export const ERROR_MEANING: Record<string, string> = {
  blocked_by_robots: "robots.txt forbids that page, so no request was made.",
  robots_unavailable: "robots.txt could not be read, so the site waits and is tried again later.",
  blocked_by_owner: "The Vahan's owner does not allow that site.",
  extra_navigation: "The script tried a second page load. One navigation per attempt is allowed.",
  bundle_rejected: "A Vahan refused the script: wrong key, wrong organisation or expired.",
  sandbox_unsafe: "The device's box failed its own test and ran nothing. Another device takes the page.",
  challenge_page: "The site returned a bot check. Vahak will not try to get past it.",
  render_unavailable: "The script asked for a browser, which this runtime does not have.",
};

export const meaningOf = (code: string | null | undefined) => (code ? ERROR_MEANING[code] : undefined);

/** Events worth a look, and what each one means. */
export const WORTH_A_LOOK = new Set([
  "ungranted_request",
  "sandbox_unsafe",
  "sandbox_limit_exceeded",
  "bundle_rejected",
  "execution_disabled_by_owner",
  "host_blocked",
  "job_paused_by_policy",
  "completion_sink_failed",
  "attempt_lost",
  "command_failed",
  "login_failed",
]);

export const EVENT_MEANING: Record<string, string> = {
  ungranted_request: "A script made a request outside its one granted navigation.",
  sandbox_unsafe: "A device's box failed its own test, so it ran nothing.",
  sandbox_limit_exceeded: "A script exceeded its container resource limit (CPU, memory, or timeout).",
  bundle_rejected: "A device refused a script: the signature or archive did not check out.",
  host_blocked: "A site refused a device repeatedly, so the host is paused for that address.",
  host_unblocked: "A pilot lifted the pause on a host.",
  attempt_lost: "A device went silent mid-attempt, so the attempt was closed and the page goes back in the queue.",
  command_failed: "A device could not carry out a command.",
  login_failed: "A sign-in with a wrong email or password.",
  device_paired: "A device finished pairing and pinned the pilot's key.",
  device_revoked: "A device was removed and is refused from now on.",
  device_pause: "A pilot paused a device.",
  device_resume: "A pilot resumed a device.",
  device_updated: "A device's name or assigned job was updated.",
  pilot_key_rotated: "The pilot signing key was rotated and pushed to paired devices.",
  pairing_requested: "Someone asked to lend a device.",
  pairing_approved: "A pilot approved a request and a code was made.",
  pairing_code_created: "A pairing code was made for a new device.",
  pairing_code_revoked: "A pairing code was cancelled.",
  pairing_code_rotated: "A pairing code was replaced by a new one.",
  token_rotated: "A device replaced its access token.",
  bundle_added: "A signed script was added.",
  job_created: "A job was created.",
  job_paused_by_policy: "A job was paused automatically because its source policy pauses on blocks.",
  job_aborted: "A job was aborted.",
  storage_target_created: "An S3 storage target was configured.",
  export_created: "An export archive was built.",
  purge_requested: "A purge request was issued for collected copies.",
  schedule_created: "A recurring cron/interval job schedule was created.",
  schedule_triggered: "A scheduled job run started.",
  schedule_skipped: "A scheduled run was skipped (archived/unbundled source, quiet window, overlap, or misfire).",
  schedule_queued: "A scheduled run was queued behind an active run.",
  schedule_paused: "A schedule was auto-paused after reaching consecutive failure limits.",
  alert_channel_created: "An outbound alert or webhook channel was added.",
  completion_sink_failed: "A job completion export or webhook sink failed.",
  license_installed: "A commercial license key was installed.",
  license_removed: "A commercial license key was removed; reverted to Community.",
  login: "A pilot signed in.",
};

export type EventGroup = "needs_a_look" | "devices" | "jobs" | "access";

export function eventGroup(action: string): EventGroup {
  if (WORTH_A_LOOK.has(action) && action !== "login_failed") return "needs_a_look";
  if (action === "login_failed") return "access";
  if (/^(device_|pairing_|token_)/.test(action)) return "devices";
  if (/^(job_|bundle_|host_|attempt_|export_|purge_|storage_|schedule_|completion_)/.test(action)) return "jobs";
  if (/^(alert_|license_)/.test(action)) return "access";
  return "access";
}
