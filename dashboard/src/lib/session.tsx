import { createContext, useContext } from "react";
import type { Me } from "./api";

type Session = { me: Me; readOnly: boolean; signOut: () => Promise<void> };

export const SessionContext = createContext<Session | null>(null);

export function useSession(): Session {
  const session = useContext(SessionContext);
  if (!session) throw new Error("useSession needs a signed-in session");
  return session;
}

export const useReadOnly = () => useSession().readOnly;
