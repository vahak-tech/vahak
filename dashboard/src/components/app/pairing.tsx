import { useState, type FormEvent } from "react";
import { Link } from "react-router";
import { AlertTriangle, MoreHorizontal, Pause, Play, Trash2 } from "lucide-react";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { api, errorText, type Device, type IssuedCode } from "@/lib/api";
import { useReadOnly, useSession } from "@/lib/session";
import { toast } from "@/lib/toast";
import { Confirm, CopyButton } from "./helpers";

/** The only time a pairing code is ever shown. The server keeps just a hash of it. */
export function IssuedCodeDialog({ issued, onClose }: { issued: IssuedCode | null; onClose: () => void }) {
  const { me } = useSession();
  const server = typeof window === "undefined" ? "" : window.location.origin;
  const fp = me.pilot_key_fingerprint;
  const command = issued
    ? fp
      ? `vahan pair ${server} --code ${issued.code} --expect-fingerprint ${fp}`
      : `vahan pair ${server} --code ${issued.code}`
    : "";
  return (
    <Dialog open={issued !== null} onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="sm:max-w-lg">
        {issued && (
          <>
            <DialogHeader>
              <DialogTitle>Pairing code for {issued.device_name}</DialogTitle>
              <DialogDescription>
                This is the only time the code is shown. It is case-sensitive and works once
                {issued.expires_at
                  ? `, and expires at ${new Date(issued.expires_at).toLocaleTimeString()}.`
                  : ", and stays valid until it is used or revoked."}
                {issued.send_to ? ` Send it to ${issued.send_to}.` : ""}
              </DialogDescription>
            </DialogHeader>
            {!fp && (
              <Alert variant="warn">
                <AlertTriangle />
                <AlertTitle>No signing key installed yet</AlertTitle>
                <AlertDescription>
                  This server has no pilot key, so a worker paired right now cannot run scripts until
                  you run <code>vahak keys generate</code> (or <code>vahak keys install</code>) and
                  re-pair.
                </AlertDescription>
              </Alert>
            )}
            <p className="rounded-lg bg-muted px-4 py-3 text-center font-mono text-3xl tracking-[0.2em] select-all">
              {issued.code}
            </p>
            <div className="flex flex-col gap-1.5 text-sm">
              <span className="font-medium">Run on the device</span>
              <code className="rounded-md bg-muted px-3 py-2 break-all">{command}</code>
              <div>
                <CopyButton text={command} label="Copy command" />
              </div>
            </div>
            {fp && (
              <div className="flex flex-col gap-1.5 text-sm">
                <span className="font-medium">Your key fingerprint</span>
                <p className="text-muted-foreground">
                  Send it by a different route than the code, such as a call or another app, or
                  include <code>--expect-fingerprint</code> above.
                </p>
                <code className="rounded-md bg-muted px-3 py-2 break-all">{fp}</code>
                <div>
                  <CopyButton text={fp} label="Copy fingerprint" />
                </div>
              </div>
            )}
            <DialogFooter showCloseButton />
          </>
        )}
      </DialogContent>
    </Dialog>
  );
}

export function NewDeviceDialog({
  open,
  onOpenChange,
  onIssued,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onIssued: (issued: IssuedCode) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const name = String(new FormData(event.currentTarget).get("name")).trim();
    if (!name) return;
    setBusy(true);
    setError(null);
    try {
      onIssued(await api<IssuedCode>("POST", "/pairing-codes", { device_name: name }));
      onOpenChange(false);
    } catch (problem) {
      setError(errorText(problem));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <form onSubmit={submit} className="grid gap-4">
          <DialogHeader>
            <DialogTitle>Add a device</DialogTitle>
            <DialogDescription>
              Name the machine, then send its owner the code and your key fingerprint.
            </DialogDescription>
          </DialogHeader>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="device-name">Device name</Label>
            <Input id="device-name" name="name" placeholder="Asha's laptop" maxLength={100} required autoFocus />
          </div>
          {error && (
            <p role="alert" className="text-sm text-bad">
              {error}
            </p>
          )}
          <DialogFooter>
            <Button type="submit" disabled={busy}>
              Create pairing code
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

/** Pause, resume and revoke, with the confirmation revoke needs. */
export function DeviceMenu({ device, onDone }: { device: Device; onDone?: () => void }) {
  const readOnly = useReadOnly();
  const [revoking, setRevoking] = useState(false);
  const paired = device.status === "paired";

  async function toggle() {
    try {
      await api("POST", `/devices/${device.id}/${device.paused ? "resume" : "pause"}`);
      toast.done(device.paused ? `Resuming ${device.name}.` : `Pausing ${device.name}.`);
      onDone?.();
    } catch (problem) {
      toast.fail(errorText(problem));
    }
  }

  return (
    <>
      <DropdownMenu>
        <DropdownMenuTrigger render={<Button variant="ghost" size="icon-sm" aria-label={`Actions for ${device.name}`} />}>
          <MoreHorizontal />
        </DropdownMenuTrigger>
        <DropdownMenuContent>
          <DropdownMenuItem render={<Link to={`/devices/${device.id}`} />}>Open</DropdownMenuItem>
          {paired && !readOnly && (
            <>
              <DropdownMenuItem onClick={toggle}>
                {device.paused ? <Play /> : <Pause />} {device.paused ? "Resume" : "Pause"}
              </DropdownMenuItem>
              <DropdownMenuSeparator />
              <DropdownMenuItem variant="destructive" onClick={() => setRevoking(true)}>
                <Trash2 /> Revoke
              </DropdownMenuItem>
            </>
          )}
        </DropdownMenuContent>
      </DropdownMenu>
      <Confirm
        open={revoking}
        onOpenChange={setRevoking}
        title={`Revoke ${device.name}?`}
        confirm="Revoke device"
        destructive
        onConfirm={async () => {
          try {
            await api("POST", `/devices/${device.id}/revoke`);
            toast.done(`Revoked ${device.name}.`);
            onDone?.();
          } catch (problem) {
            toast.fail(errorText(problem));
          }
        }}
      >
        It will be refused from now on, and its token stops working. Its owner has to pair again to
        rejoin. An attempt it is running is closed as lost.
      </Confirm>
    </>
  );
}
