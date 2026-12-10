import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";

type SchemaProp = {
  type?: string;
  title?: string;
  description?: string;
  default?: unknown;
  enum?: unknown[];
  minimum?: number;
  maximum?: number;
  items?: { type?: string };
};

type Props = {
  schema?: Record<string, unknown> | null;
  value: Record<string, unknown>;
  onChange: (next: Record<string, unknown>) => void;
  disabled?: boolean;
};

export function ParamsForm({ schema, value, onChange, disabled }: Props) {
  const propsObj = (schema?.properties ?? null) as Record<string, SchemaProp> | null;
  const required = new Set<string>(Array.isArray(schema?.required) ? (schema.required as string[]) : []);
  const propKeys = propsObj ? Object.keys(propsObj) : [];
  const hasSchema = propKeys.length > 0;

  const [rawMode, setRawMode] = useState(!hasSchema);
  const [rawText, setRawText] = useState(() => JSON.stringify(value ?? {}, null, 2));
  const [rawErr, setRawErr] = useState<string | null>(null);

  useEffect(() => {
    setRawText(JSON.stringify(value ?? {}, null, 2));
  }, [value]);

  useEffect(() => {
    if (!hasSchema) setRawMode(true);
  }, [hasSchema]);

  const setField = (key: string, fieldVal: unknown) => {
    onChange({ ...(value ?? {}), [key]: fieldVal });
  };

  if (rawMode || !hasSchema || !propsObj) {
    return (
      <div className="space-y-2">
        {hasSchema && (
          <div className="flex items-center justify-between">
            <span className="text-xs text-muted-foreground">Raw JSON parameters</span>
            <Button type="button" size="sm" variant="outline" onClick={() => setRawMode(false)}>
              Form view
            </Button>
          </div>
        )}
        <Textarea
          rows={5}
          className="font-mono text-xs"
          disabled={disabled}
          value={rawText}
          onChange={(e) => {
            const next = e.target.value;
            setRawText(next);
            try {
              const parsed = next.trim() ? JSON.parse(next) : {};
              if (!parsed || Array.isArray(parsed) || typeof parsed !== "object") {
                setRawErr("Parameters must be a JSON object.");
                return;
              }
              setRawErr(null);
              onChange(parsed as Record<string, unknown>);
            } catch {
              setRawErr("Invalid JSON syntax.");
            }
          }}
        />
        {rawErr && <p className="text-xs text-red-600">{rawErr}</p>}
      </div>
    );
  }

  return (
    <div className="space-y-3">
      <div className="flex items-center justify-between">
        <span className="text-xs text-muted-foreground">Structured parameters</span>
        <Button type="button" size="sm" variant="outline" onClick={() => setRawMode(true)}>
          Raw JSON
        </Button>
      </div>
      <div className="grid gap-3 sm:grid-cols-2">
        {propKeys.map((key) => {
          const prop = propsObj[key] ?? {};
          const label = prop.title || key;
          const cur = key in (value ?? {}) ? value[key] : prop.default;
          const isReq = required.has(key);

          if (prop.type === "boolean") {
            return (
              <label key={key} className="flex items-start gap-2 rounded-md border p-2.5 text-sm">
                <Checkbox
                  checked={Boolean(cur)}
                  disabled={disabled}
                  onCheckedChange={(checked) => setField(key, checked)}
                />
                <span className="space-y-0.5">
                  <span className="font-medium block">
                    {label}
                    {isReq ? " *" : ""}
                  </span>
                  {prop.description && (
                    <span className="text-xs text-muted-foreground block">{prop.description}</span>
                  )}
                </span>
              </label>
            );
          }

          if (Array.isArray(prop.enum) && prop.enum.length > 0) {
            return (
              <div key={key} className="space-y-1">
                <Label>
                  {label}
                  {isReq ? " *" : ""}
                </Label>
                <Select
                  disabled={disabled}
                  value={cur == null ? "" : String(cur)}
                  onValueChange={(v) => setField(key, v)}
                >
                  <SelectTrigger>
                    {cur == null || cur === "" ? (
                      <span className="text-muted-foreground">-- select --</span>
                    ) : (
                      <SelectValue />
                    )}
                  </SelectTrigger>
                  <SelectContent>
                    {prop.enum.map((opt) => (
                      <SelectItem key={String(opt)} value={String(opt)}>
                        {String(opt)}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
                {prop.description && <p className="text-xs text-muted-foreground">{prop.description}</p>}
              </div>
            );
          }

          if (prop.type === "integer" || prop.type === "number") {
            return (
              <div key={key} className="space-y-1">
                <Label>
                  {label}
                  {isReq ? " *" : ""}
                </Label>
                <Input
                  type="number"
                  disabled={disabled}
                  min={prop.minimum}
                  max={prop.maximum}
                  value={cur == null ? "" : String(cur)}
                  onChange={(e) => {
                    const raw = e.target.value;
                    setField(
                      key,
                      raw === "" ? undefined : prop.type === "integer" ? parseInt(raw, 10) : Number(raw),
                    );
                  }}
                />
                {prop.description && <p className="text-xs text-muted-foreground">{prop.description}</p>}
              </div>
            );
          }

          if (prop.type === "array") {
            const arrVal = Array.isArray(cur) ? cur.map(String).join(", ") : "";
            return (
              <div key={key} className="space-y-1">
                <Label>
                  {label} (comma-separated){isReq ? " *" : ""}
                </Label>
                <Input
                  disabled={disabled}
                  placeholder="item1, item2"
                  value={arrVal}
                  onChange={(e) =>
                    setField(
                      key,
                      e.target.value
                        .split(",")
                        .map((s) => s.trim())
                        .filter(Boolean),
                    )
                  }
                />
                {prop.description && <p className="text-xs text-muted-foreground">{prop.description}</p>}
              </div>
            );
          }

          return (
            <div key={key} className="space-y-1">
              <Label>
                {label}
                {isReq ? " *" : ""}
              </Label>
              <Input
                disabled={disabled}
                value={cur == null ? "" : String(cur)}
                onChange={(e) => setField(key, e.target.value)}
              />
              {prop.description && <p className="text-xs text-muted-foreground">{prop.description}</p>}
            </div>
          );
        })}
      </div>
    </div>
  );
}
