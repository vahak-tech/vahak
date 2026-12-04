import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";

export const POLICIES: { value: string; label: string; text: string }[] = [
  { value: "auto", label: "Automatic", text: "Try a swap first, then another source, then wait." },
  { value: "swap", label: "Swap devices", text: "Trade jobs with a device on a different network." },
  { value: "other_source", label: "Another source", text: "Give the blocked device a job from another source." },
  { value: "queue", label: "Back to the queue", text: "Send the job back to the queue and let any device take it." },
  { value: "pause", label: "Pause", text: "Stop until the block is lifted." },
];

const ITEMS = Object.fromEntries(POLICIES.map((p) => [p.value, p.label]));

/** What a source does when a site refuses a device again and again. */
export function BlockPolicyField({
  value,
  onChange,
  disabled,
}: {
  value: string;
  onChange: (value: string) => void;
  disabled?: boolean;
}) {
  const current = POLICIES.find((p) => p.value === value);
  return (
    <div className="flex flex-col gap-1.5">
      <Label htmlFor="block-policy">When a site keeps refusing a device</Label>
      <Select
        items={ITEMS}
        value={value}
        onValueChange={(v) => v && onChange(v as string)}
        disabled={disabled}
      >
        <SelectTrigger id="block-policy">
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          {POLICIES.map((p) => (
            <SelectItem key={p.value} value={p.value}>
              {p.label}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
      <p className="text-xs text-muted-foreground">
        {current?.text} Swapping and the other-source fallback are not built in this release, so a
        blocked device waits until the block is lifted.
      </p>
    </div>
  );
}
