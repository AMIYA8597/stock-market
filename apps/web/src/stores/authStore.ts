import { create } from "zustand";
import { persist } from "zustand/middleware";
import { authApi, ApiError, clearSessionTokenCache } from "@/lib/api-client";
import { clearBrowserQueryClient } from "@/lib/providers";
import { realtime } from "@/lib/realtime";
import { clearPriceFeedCache } from "@/hooks/usePriceFeed";
import { clearSignalFeedCache } from "@/hooks/useSignalFeed";
import { createLogger } from "@neuroquant/ui";
import { createClient } from "@/lib/supabase/client";
import type { UserProfile } from "@neuroquant/types";

const log = createLogger("authStore");

function clearClientCachesAndSockets(): void {
  clearSessionTokenCache();
  realtime.disconnect();
  clearPriceFeedCache();
  clearSignalFeedCache();
  clearBrowserQueryClient();
}

async function clearHttpOnlySessionCookies(): Promise<void> {
  try {
    await fetch("/api/internal/auth/session", {
      method: "DELETE",
      credentials: "include",
      signal: AbortSignal.timeout(5000),
    });
  } catch (e) {
    log.error("Failed to clear HttpOnly session cookies", e);
  }
}

interface AuthState {
  user: UserProfile | null;
  isAuthenticated: boolean;
  isLoading: boolean;
  error: string | null;
  
  // Actions
  setUser: (user: UserProfile | null) => void;
  logout: () => Promise<void>;
  fetchProfile: () => Promise<void>;
}

export const useAuthStore = create<AuthState>()(
  persist(
    (set) => ({
      user: null,
      isAuthenticated: false,
      isLoading: true,
      error: null,

      setUser: (user) => set({ user, isAuthenticated: !!user, isLoading: false }),

      logout: async () => {
        clearClientCachesAndSockets();
        try {
          await authApi.logout();
        } catch (e) {
          log.error("Backend logout failed", e);
        }
        await clearHttpOnlySessionCookies();
        try {
          const supabase = createClient();
          await supabase.auth.signOut();
        } catch (e) {
          log.error("Supabase logout failed", e);
        } finally {
          clearClientCachesAndSockets();
          set({ user: null, isAuthenticated: false, error: null, isLoading: false });
        }
      },

      fetchProfile: async () => {
        set({ isLoading: true, error: null });
        try {
          const supabase = createClient();
          const { data: { session } } = await supabase.auth.getSession();
          if (!session) {
            set({ isAuthenticated: false, isLoading: false, user: null });
            return;
          }
          const profile = await authApi.getProfile();
          set({ user: profile, isAuthenticated: true, isLoading: false });
        } catch (err: unknown) {
          log.error("fetchProfile failed", err);
          if (err instanceof ApiError && err.status === 401) {
            clearClientCachesAndSockets();
            await clearHttpOnlySessionCookies();
            const supabase = createClient();
            await supabase.auth.signOut();
            set({ user: null, isAuthenticated: false, isLoading: false, error: "Session expired. Please log in again." });
          } else {
            set({ isLoading: false, error: "Unable to load profile. Please try again later." });
          }
        }
      },
    }),
    {
      name: "auth-storage",
      partialize: (state) => ({ isAuthenticated: state.isAuthenticated }),
    }
  )
);
