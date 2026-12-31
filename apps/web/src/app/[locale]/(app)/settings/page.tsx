"use client";

import { AuthGuard } from "@/components/auth/AuthGuard";
import { useUIStore } from "@/stores/ui-store";
import { Card, CardContent, CardHeader, CardTitle, CardDescription, Button } from "@neuroquant/ui";
import { Settings, Moon, Sun, Bell, ShieldAlert } from "lucide-react";
import { TeamInvitations } from "@/components/settings/TeamInvitations";

export default function SettingsPage() {
  const themeMode = useUIStore((s) => s.themeMode);
  const setThemeMode = useUIStore((s) => s.setThemeMode);

  return (
    <AuthGuard>
      <div className="mx-auto max-w-4xl p-4 sm:p-6 lg:p-8">
        <div className="mb-8 flex items-center gap-3">
          <Settings className="h-6 w-6 text-[var(--nq-accent)]" />
          <div>
            <h1 className="text-2xl font-bold tracking-tight text-[var(--nq-text-primary)]">Settings</h1>
            <p className="text-sm text-[var(--nq-text-secondary)]">Manage your application preferences and integrations.</p>
          </div>
        </div>

        <div className="grid gap-6">
          <Card className="bg-[var(--bg-surface)] border-[var(--border-subtle)]">
            <CardHeader>
              <CardTitle className="text-lg">Appearance</CardTitle>
              <CardDescription>Customize the look and feel of your terminal.</CardDescription>
            </CardHeader>
            <CardContent>
              <div className="flex flex-wrap gap-4">
                <Button
                  variant={themeMode === "light" ? "default" : "outline"}
                  onClick={() => setThemeMode("light")}
                  className={themeMode === "light" ? "bg-[var(--nq-accent)] text-black" : ""}
                >
                  <Sun className="mr-2 h-4 w-4" /> Light
                </Button>
                <Button
                  variant={themeMode === "dark" ? "default" : "outline"}
                  onClick={() => setThemeMode("dark")}
                  className={themeMode === "dark" ? "bg-[var(--nq-accent)] text-black" : ""}
                >
                  <Moon className="mr-2 h-4 w-4" /> Dark
                </Button>
              </div>
            </CardContent>
          </Card>

          <Card className="bg-[var(--bg-surface)] border-[var(--border-subtle)]">
            <CardHeader>
              <CardTitle className="text-lg">Notifications</CardTitle>
              <CardDescription>Configure how you want to be alerted about market events.</CardDescription>
            </CardHeader>
            <CardContent className="space-y-4">
              <div className="flex items-center justify-between rounded-lg border border-[var(--border-subtle)] p-4">
                <div className="flex items-center gap-4">
                  <Bell className="h-5 w-5 text-[var(--nq-text-secondary)]" />
                  <div>
                    <p className="font-medium text-[var(--nq-text-primary)]">Trade Alerts</p>
                    <p className="text-xs text-[var(--nq-text-secondary)]">A triggered price alert creates an in-app notification.</p>
                  </div>
                </div>
                {/* There is no push-notification channel or saved preference yet;
                    the old toggle only flipped local state. Say what actually happens. */}
                <span className="text-right text-xs text-[var(--nq-text-secondary)]">
                  In-app only · push not available yet
                </span>
              </div>
              <div className="flex items-center justify-between rounded-lg border border-[var(--border-subtle)] p-4">
                <div className="flex items-center gap-4">
                  <ShieldAlert className="h-5 w-5 text-[var(--nq-text-secondary)]" />
                  <div>
                    <p className="font-medium text-[var(--nq-text-primary)]">Risk Warnings</p>
                    <p className="text-xs text-[var(--nq-text-secondary)]">Mandatory alerts when positions exceed limits.</p>
                  </div>
                </div>
                <Button variant="outline" disabled>
                  Always On
                </Button>
              </div>
            </CardContent>
          </Card>

          <Card className="bg-[var(--bg-surface)] border-[var(--border-subtle)]">
            <CardHeader>
              <CardTitle className="text-lg">Broker Integrations</CardTitle>
              <CardDescription>Manage keys to execute real trades securely.</CardDescription>
            </CardHeader>
            <CardContent>
              <div className="rounded-md bg-white/5 p-4 border border-[var(--border-subtle)]">
                <p className="text-sm text-[var(--nq-text-secondary)] mb-4">
                  Your account is in Paper Trading mode. Live (real-money) trading is disabled on this platform and
                  broker integrations cannot be added yet.
                </p>
                <Button variant="outline" disabled>
                  Broker integration — not available yet
                </Button>
              </div>
            </CardContent>
          </Card>

          <TeamInvitations />
        </div>
      </div>
    </AuthGuard>
  );
}
