import { createContext, useCallback, useContext, useEffect, useLayoutEffect, useMemo, useState } from "react";
import { Navigate, Outlet, useLocation } from "react-router";
import { AppShell, Banner } from "@/components/app/shell";
import { api, whenSignedOut, type Me } from "@/lib/api";
import { feed } from "@/lib/live";
import { clearCache } from "@/lib/query";
import { SessionContext } from "@/lib/session";

type Auth = { me: Me | null | undefined; setMe: (me: Me | null) => void };
const AuthContext = createContext<Auth | null>(null);
export const useAuth = () => {
  const auth = useContext(AuthContext);
  if (!auth) throw new Error("useAuth outside Root");
  return auth;
};

/** Owns the sign-in state. The banner sits here so every page, signed in or not, carries it. */
export function Root() {
  // undefined while we ask, null when signed out.
  const [me, setMe] = useState<Me | null | undefined>(undefined);

  useEffect(() => {
    whenSignedOut(() => {
      clearCache();
      setMe(null);
    });
    api<Me>("GET", "/me")
      .then(setMe)
      .catch(() => setMe(null));
  }, []);

  const value = useMemo(() => ({ me, setMe }), [me]);
  return (
    <AuthContext.Provider value={value}>
      <div className="flex h-dvh flex-col">
        <Banner />
        {me === undefined ? (
          <p className="m-auto text-sm text-muted-foreground" role="status">
            Opening the dashboard…
          </p>
        ) : (
          <Outlet />
        )}
      </div>
    </AuthContext.Provider>
  );
}

/** Everything behind the sign-in. */
export function Protected() {
  const { me, setMe } = useAuth();
  const location = useLocation();

  const signOut = useCallback(async () => {
    await api("POST", "/auth/logout").catch(() => {});
    clearCache();
    setMe(null);
  }, [setMe]);

  // A layout effect runs before the screens' first reads, so those reads count as newer than
  // the connection and need no second reload when it opens.
  useLayoutEffect(() => {
    if (!me) return;
    feed.start();
    return () => feed.stop();
  }, [me]);

  const session = useMemo(
    () => (me ? { me, readOnly: me.user.read_only, signOut } : null),
    [me, signOut],
  );

  if (!me || !session) {
    return <Navigate to="/login" replace state={{ from: location.pathname + location.search }} />;
  }
  return (
    <SessionContext.Provider value={session}>
      <AppShell />
    </SessionContext.Provider>
  );
}
