import { Moon, Sun } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { setTheme, useTheme } from "@/lib/theme";

/** One click flips light and dark. "Match system" lives in the account menu. */
export function ThemeToggle() {
  const { dark } = useTheme();
  const next = dark ? "light" : "dark";
  return (
    <Tooltip>
      <TooltipTrigger
        render={
          <Button
            variant="ghost"
            size="icon"
            aria-label={`Switch to ${next} mode`}
            aria-pressed={dark}
            onClick={() => setTheme(next)}
          />
        }
      >
        {dark ? <Sun aria-hidden /> : <Moon aria-hidden />}
      </TooltipTrigger>
      <TooltipContent>{dark ? "Light mode" : "Dark mode"}</TooltipContent>
    </Tooltip>
  );
}
