import { useEffect, useState, type FormEvent } from "react";
import { Navigate, useLocation } from "react-router";
import { Mark } from "@/components/app/shell";
import { ThemeToggle } from "@/components/app/theme-toggle";
import { TooltipProvider } from "@/components/ui/tooltip";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { api, errorText, type Me } from "@/lib/api";
import { useAuth } from "./root";

export function Login() {
  const { me, setMe } = useAuth();
  const location = useLocation();
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [demoEnabled, setDemoEnabled] = useState(false);
  const from = (location.state as { from?: string } | null)?.from ?? "/";

  useEffect(() => {
    let active = true;
    api<{ demo_enabled: boolean }>("GET", "/auth/mode")
      .then((res) => {
        if (active) setDemoEnabled(Boolean(res.demo_enabled));
      })
      .catch(() => {});
    return () => {
      active = false;
    };
  }, []);

  if (me) return <Navigate to={from} replace />;

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    setBusy(true);
    setError(null);
    try {
      setMe(await api<Me>("POST", "/auth/login", { email: form.get("email"), password: form.get("password") }));
    } catch (problem) {
      setError(errorText(problem));
      setBusy(false);
    }
  }

  async function demoLogin() {
    setBusy(true);
    setError(null);
    try {
      setMe(await api<Me>("POST", "/auth/demo-login"));
    } catch (problem) {
      setError(errorText(problem));
      setBusy(false);
    }
  }

  return (
    <main className="m-auto w-full max-w-sm px-4 py-10">
      <div className="mb-8 flex items-start justify-between gap-3">
        <div className="flex items-center gap-3">
          <Mark className="size-8 text-good" />
          <div>
            <h1 className="text-2xl leading-none font-semibold">Vahak</h1>
            <p className="mt-1 text-sm text-muted-foreground">Sign in to run your Vahans.</p>
          </div>
        </div>
        <TooltipProvider>
          <ThemeToggle />
        </TooltipProvider>
      </div>
      <form onSubmit={submit} className="flex flex-col gap-4">
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="email">Email</Label>
          <Input id="email" name="email" type="email" autoComplete="username" required className="h-9" />
        </div>
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="password">Password</Label>
          <Input
            id="password"
            name="password"
            type="password"
            autoComplete="current-password"
            required
            className="h-9"
          />
        </div>
        {error && (
          <p role="alert" className="text-sm text-bad">
            {error}
          </p>
        )}
        <Button type="submit" size="lg" disabled={busy} className="h-9">
          {busy ? "Signing in…" : "Sign in"}
        </Button>
        {demoEnabled && (
          <Button type="button" variant="outline" size="lg" disabled={busy} onClick={demoLogin} className="h-9">
            Try Live Read-Only Demo
          </Button>
        )}
      </form>
      <p className="mt-6 text-sm text-muted-foreground">
        A demo login can look at everything it is shown and change nothing.
      </p>
    </main>
  );
}
