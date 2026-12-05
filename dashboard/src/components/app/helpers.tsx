import { useCallback, useState, type ReactNode } from "react";
import { Check, Copy } from "lucide-react";
import {
  AlertDialog,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { ago, absolute } from "@/lib/utils";
import { errorText } from "@/lib/api";
import { invalidateAll, useNow } from "@/lib/query";
import { toast } from "@/lib/toast";
import { useReadOnly } from "@/lib/session";

/** Runs a change, shows a toast for the result, and says whether it is still running. */
export function useAction() {
  const [busy, setBusy] = useState(false);
  const run = useCallback(async <T,>(work: () => Promise<T>, done?: string): Promise<T | undefined> => {
    setBusy(true);
    try {
      const result = await work();
      // Show the effect now rather than when the live change arrives.
      invalidateAll();
      if (done) toast.done(done);
      return result;
    } catch (problem) {
      toast.fail(errorText(problem));
      return undefined;
    } finally {
      setBusy(false);
    }
  }, []);
  return { busy, run };
}

/** A relative time that keeps itself true, with the exact time on hover. */
export function Ago({ value, empty = "never" }: { value: string | null | undefined; empty?: string }) {
  const now = useNow();
  if (!value) return <span className="text-muted-foreground">{empty}</span>;
  return (
    <time dateTime={value} title={absolute(value)} className="whitespace-nowrap">
      {ago(value, now)}
    </time>
  );
}

export function CopyButton({ text, label = "Copy" }: { text: string; label?: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <Button
      variant="outline"
      size="sm"
      onClick={async () => {
        try {
          await navigator.clipboard.writeText(text);
          setCopied(true);
          window.setTimeout(() => setCopied(false), 1600);
        } catch {
          toast.fail("Copying is blocked here. Select the text and copy it by hand.");
        }
      }}
    >
      {copied ? <Check /> : <Copy />}
      {copied ? "Copied" : label}
    </Button>
  );
}

/** Confirms before a change that is hard to undo. */
export function Confirm({
  open,
  onOpenChange,
  title,
  children,
  confirm,
  destructive = false,
  onConfirm,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: string;
  children: ReactNode;
  confirm: string;
  destructive?: boolean;
  onConfirm: () => Promise<unknown> | unknown;
}) {
  const [busy, setBusy] = useState(false);
  return (
    <AlertDialog open={open} onOpenChange={onOpenChange}>
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>{title}</AlertDialogTitle>
          <AlertDialogDescription>{children}</AlertDialogDescription>
        </AlertDialogHeader>
        <AlertDialogFooter>
          <AlertDialogCancel>Cancel</AlertDialogCancel>
          <Button
            variant={destructive ? "destructive" : "default"}
            disabled={busy}
            onClick={async () => {
              setBusy(true);
              try {
                await onConfirm();
              } finally {
                setBusy(false);
                onOpenChange(false);
              }
            }}
          >
            {confirm}
          </Button>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}

/** A button that read-only logins see disabled, with the reason on hover. */
export function WriteButton({
  children,
  ...props
}: React.ComponentProps<typeof Button>) {
  const readOnly = useReadOnly();
  if (!readOnly) return <Button {...props}>{children}</Button>;
  return (
    <Tooltip>
      <TooltipTrigger render={<span className="inline-flex" />}>
        <Button {...props} disabled>
          {children}
        </Button>
      </TooltipTrigger>
      <TooltipContent>This login can only read.</TooltipContent>
    </Tooltip>
  );
}

/** Wraps a key fingerprint: monospace, wrapped, with a copy button. */
export function Fingerprint({ value, compare }: { value: string; compare?: string | null }) {
  const same = compare == null ? null : compare === value;
  return (
    <span className="inline-flex flex-wrap items-center gap-2">
      <code className="break-all">{value}</code>
      {same === true && <span className="text-xs text-good">matches your key</span>}
      {same === false && <span className="text-xs font-medium text-bad">not your key</span>}
    </span>
  );
}
