import { createContext, useContext, useMemo } from "react";

import { canUseFeature } from "./accessControl";

const EMPTY_ACCESS = {
  allowedPages: [],
  features: [],
  isAdmin: false,
  isManager: false,
  isSuperAdmin: false,
  isDemo: false,
};

const AccessContext = createContext(EMPTY_ACCESS);

/** Makes the resolved Clerk access available to deeply nested dashboard widgets
 *  (period pickers, tabs) without threading props through every layer. */
export function AccessProvider({ access, children }) {
  const value = useMemo(() => access || EMPTY_ACCESS, [access]);
  return <AccessContext.Provider value={value}>{children}</AccessContext.Provider>;
}

export function useAccess() {
  return useContext(AccessContext);
}

/** True when the current user may use `featureId` (super admins always may). */
export function useFeature(featureId) {
  const access = useAccess();
  return canUseFeature(access, featureId);
}
