import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";

export const POLICIES: { value: string; label: string; text: string }[] = [
  { value: "auto", label: "Automatic", text: "Pause on that egress IP until the block clears or is lifted." },
  { value: "queue", label: "Back to the queue", text: "Return the page to the queue so another healthy device can take it." },
  { value: "pause", label: "Pause job", text: "Pause the entire job until the block is lifted or you resume it." },
  { value: "swap", label: "Swap on device", text: "Let the device fall through to another job when this one is blocked." },
  { value: "other_source", label: "Switch source", text: "Move the device to work from another source until this host clears." },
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
      <p className="text-xs text-muted-foreground">{current?.text ?? "Wait until the block clears or is lifted."}</p>
    </div>
  );
}
