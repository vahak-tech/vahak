import { useMemo, useState } from "react";
import { Link } from "react-router";
import { Terminal } from "lucide-react";
import { CopyButton } from "@/components/app/helpers";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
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
import { useSession } from "@/lib/session";

const MCP_TOOLS = [
  "list_bundles",
  "list_sources",
  "create_source",
  "update_source",
  "list_jobs",
  "get_job",
  "create_job",
  "list_pages",
  "get_page_content",
  "get_page_diff",
  "search_pages",
  "list_schedules",
  "create_schedule",
  "trigger_schedule",
  "list_schedule_runs",
  "list_alerts",
  "create_export",
];

export function McpSetupDialog({
  open,
  onOpenChange,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const { me } = useSession();
  const licensed = Boolean(me.entitlements?.features.mcp_server);
  const readOnly = Boolean(me.user.read_only);
  const [client, setClient] = useState<"claude" | "cursor">("claude");
  const [dataDir, setDataDir] = useState("./vahak-data");
  const [serverUrl, setServerUrl] = useState("");
  const [includeOrg, setIncludeOrg] = useState(false);

  const snippet = useMemo(() => {
    const args = includeOrg ? ["mcp", "--org-id", me.org.id] : ["mcp"];
    if (serverUrl.trim()) {
      args.push("--server-url", serverUrl.trim());
    }
    const serverEntry = {
      command: "vahak",
      args,
      env: {
        VAHAK_DATA_DIR: dataDir.trim() || "./vahak-data",
        PYTHONUTF8: "1",
        PYTHONIOENCODING: "utf-8",
      },
    };
    return JSON.stringify({ mcpServers: { vahak: serverEntry } }, null, 2);
  }, [dataDir, includeOrg, me.org.id, serverUrl]);

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <Terminal className="size-4" /> Connect Vahak MCP Server
          </DialogTitle>
          <DialogDescription>
            Configure Claude Desktop or Cursor to inspect sources, pages, schedules, and exports via{" "}
            <code>vahak mcp</code> (stdio) or <code>POST /api/mcp</code>.
          </DialogDescription>
        </DialogHeader>

        {readOnly && (
          <Alert variant="warn">
            <AlertTitle>Read-only demo mode</AlertTitle>
            <AlertDescription>
              <code>vahak mcp</code> / <code>POST /api/mcp</code> runs against your own self-hosted
              Pro+ server, and HTTP <code>/api/mcp</code> is disabled in read-only demo mode.
            </AlertDescription>
          </Alert>
        )}

        {!licensed && (
          <Alert variant="warn">
            <AlertTitle>Pro license required</AlertTitle>
            <AlertDescription>
              The MCP server unlocks with Vahak Pro, Team, or Enterprise. Install a key under{" "}
              <Link to="/license" onClick={() => onOpenChange(false)} className="underline underline-offset-4">
                License
              </Link>{" "}
              before invoking tools.
            </AlertDescription>
          </Alert>
        )}

        <Tabs value={client} onValueChange={(v) => setClient(v as "claude" | "cursor")}>
          <TabsList>
            <TabsTrigger value="claude">Claude Desktop</TabsTrigger>
            <TabsTrigger value="cursor">Cursor</TabsTrigger>
          </TabsList>
        </Tabs>

        <div className="grid gap-3 sm:grid-cols-2">
          <div className="flex flex-col gap-1.5">
            <div className="flex items-center justify-between gap-2">
              <Label htmlFor="mcp-data-dir">VAHAK_DATA_DIR path</Label>
              <div className="flex gap-1">
                <button
                  type="button"
                  onClick={() => setDataDir("./vahak-data")}
                  className="rounded border border-border px-1.5 py-0.5 text-[11px] text-muted-foreground hover:text-foreground"
                >
                  Local
                </button>
                <button
                  type="button"
                  onClick={() => setDataDir("/var/lib/vahak")}
                  className="rounded border border-border px-1.5 py-0.5 text-[11px] text-muted-foreground hover:text-foreground"
                >
                  systemd
                </button>
              </div>
            </div>
            <Input
              id="mcp-data-dir"
              value={dataDir}
              onChange={(e) => setDataDir(e.target.value)}
              placeholder="/var/lib/vahak"
            />
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="mcp-server-url">Coordinator URL (optional nudge)</Label>
            <Input
              id="mcp-server-url"
              value={serverUrl}
              onChange={(e) => setServerUrl(e.target.value)}
              placeholder="http://127.0.0.1:8000"
            />
          </div>
          <label className="flex items-center gap-2 text-sm sm:col-span-2">
            <Checkbox checked={includeOrg} onCheckedChange={(v) => setIncludeOrg(v === true)} />
            Pin <code>--org-id</code> ({me.org.id.slice(0, 8)}) · or send authenticated JSON-RPC directly to{" "}
            <code>POST /api/mcp</code>
          </label>
        </div>

        <div className="space-y-2">
          <div className="flex items-center justify-between gap-2 text-xs text-muted-foreground">
            <span>
              {client === "claude"
                ? "Paste into claude_desktop_config.json:"
                : "Paste into ~/.cursor/mcp.json (or project .cursor/mcp.json):"}
            </span>
            <CopyButton text={snippet} />
          </div>
          <pre className="max-h-56 overflow-auto rounded-md border bg-muted/40 p-3 font-mono text-xs">
            {snippet}
          </pre>
        </div>

        <div className="space-y-1.5">
          <p className="text-xs font-medium text-muted-foreground">Exposed JSON-RPC 2.0 tools (protocol 2024-11-05)</p>
          <div className="flex flex-wrap gap-1.5">
            {MCP_TOOLS.map((tool) => (
              <code key={tool} className="rounded bg-muted px-2 py-0.5 text-xs">
                {tool}
              </code>
            ))}
          </div>
        </div>

        <DialogFooter>
          <Button type="button" onClick={() => onOpenChange(false)}>
            Close
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
