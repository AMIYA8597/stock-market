"use client";

import { Link } from "@/i18n/navigation";
import { useEffect, useMemo, useState } from "react";
import { Plus, Bell, Pause, Trash2, Edit, AlertTriangle, Brain, TrendingUp, Newspaper } from "lucide-react";
import {
  Card, CardHeader, CardTitle, Button, Badge, Modal, Input, Select, ListEmptyState, PaginationControls, Skeleton, SkeletonList,
  createOptimisticId, isOptimisticId, optimisticPrepend, optimisticRemoveById, optimisticUpdateById, runOptimistic,
} from "@neuroquant/ui";
import type { AlertType, AlertSeverity } from "@neuroquant/types";
import { alertsApi, ApiError } from "@/lib/api-client";
import { useToastStore } from "@/stores/toast-store";

interface ActiveAlert {
  id: string; name: string; symbol: string; type: AlertType; status: "active" | "triggered" | "paused";
  lastTriggered: string | null; timesTriggered: number;
}

interface HistoryItem {
  id: string; symbol: string; type: AlertType; severity: AlertSeverity; message: string; time: string;
}

const typeIcons: Record<AlertType, typeof Bell> = {
  price: TrendingUp, technical: TrendingUp, ml_signal: Brain,
  sentiment: Newspaper, anomaly: AlertTriangle, news: Newspaper,
};

type AlertCondition = "PRICE_ABOVE" | "PRICE_BELOW" | "PERCENT_UP" | "PERCENT_DOWN";

// Only the conditions the backend evaluator implements are offered.
const CONDITION_LABELS: Record<AlertCondition, string> = {
  PRICE_ABOVE: "Price at or above",
  PRICE_BELOW: "Price at or below",
  PERCENT_UP: "Up % from previous close",
  PERCENT_DOWN: "Down % from previous close",
};

const statusColors = { active: "bull", triggered: "warning", paused: "default" } as const;

function formatRelativeTime(input: string | null): string {
  if (!input) return "Never triggered";
  const date = new Date(input);
  const diffMs = Date.now() - date.getTime();
  if (Number.isNaN(diffMs) || diffMs < 0) return "Recently";

  const minutes = Math.floor(diffMs / 60000);
  if (minutes < 1) return "Just now";
  if (minutes < 60) return `${minutes}m ago`;

  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours}h ago`;

  const days = Math.floor(hours / 24);
  return `${days}d ago`;
}

export function AlertsContent() {
  const [alerts, setAlerts] = useState<ActiveAlert[]>([]);
  const [history, setHistory] = useState<HistoryItem[]>([]);
  const [alertsPage, setAlertsPage] = useState(1);
  const [historyPage, setHistoryPage] = useState(1);
  const ALERTS_PAGE_SIZE = 10;
  const HISTORY_PAGE_SIZE = 10;
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [modalOpen, setModalOpen] = useState(false);
  const [formData, setFormData] = useState({
    symbol: "RELIANCE",
    condition: "PRICE_ABOVE" as AlertCondition,
    threshold: "",
  });
  const [submitting, setSubmitting] = useState(false);

  const loadData = async (): Promise<void> => {
    try {
      setLoading(true);
      setError(null);

      const [definitions, events] = await Promise.all([
        alertsApi.list(),
        alertsApi.getHistory(20),
      ]);

      const mappedAlerts: ActiveAlert[] = definitions.map((item) => ({
        id: item.id,
        name: item.name,
        symbol: item.symbol ?? "NIFTY50",
        type: item.alert_type,
        // Alerts fire once and are then deactivated by the evaluator.
        status: item.is_active ? "active" : item.last_triggered_at ? "triggered" : "paused",
        lastTriggered: formatRelativeTime(item.last_triggered_at),
        timesTriggered: item.times_triggered,
      }));

      const mappedHistory: HistoryItem[] = events.map((event) => ({
        id: event.id,
        symbol: event.symbol,
        type: event.alert_type,
        severity: event.severity,
        message: event.message,
        time: formatRelativeTime(event.triggered_at),
      }));

      setAlerts(mappedAlerts);
      setHistory(mappedHistory);
    } catch (fetchError) {
      const message =
        fetchError instanceof Error ? fetchError.message : "Failed to fetch alerts.";
      setError(message);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void loadData();
  }, []);

  const activeCount = useMemo(
    () => alerts.filter((item) => item.status === "active").length,
    [alerts]
  );

  const paginatedAlerts = useMemo(() => {
    const start = (alertsPage - 1) * ALERTS_PAGE_SIZE;
    return alerts.slice(start, start + ALERTS_PAGE_SIZE);
  }, [alerts, alertsPage]);

  const paginatedHistory = useMemo(() => {
    const start = (historyPage - 1) * HISTORY_PAGE_SIZE;
    return history.slice(start, start + HISTORY_PAGE_SIZE);
  }, [history, historyPage]);

  const submitAlert = async (): Promise<void> => {
    const threshold = Number(formData.threshold);
    const trimmedSymbol = formData.symbol.trim().toUpperCase();
    if (!trimmedSymbol || !Number.isFinite(threshold) || threshold <= 0) {
      setError("Enter a symbol and a threshold greater than 0.");
      return;
    }

    const tempId = createOptimisticId("alert");
    const optimisticAlert: ActiveAlert = {
      id: tempId,
      name: `${trimmedSymbol} ${CONDITION_LABELS[formData.condition]}`,
      symbol: trimmedSymbol,
      type: "price",
      status: "active",
      lastTriggered: null,
      timesTriggered: 0,
    };

    setSubmitting(true);
    setError(null);
    setModalOpen(false);

    await runOptimistic({
      snapshot: () => null,
      apply: () => setAlerts((prev) => optimisticPrepend(prev, optimisticAlert)),
      commit: () =>
        alertsApi.create({
          name: optimisticAlert.name,
          symbol: trimmedSymbol,
          alert_type: "price",
          conditions: { condition: formData.condition, threshold },
          channels: ["in_app"],
          cooldown_minutes: 0,
          is_active: true,
        }),
      rollback: () => {
        setAlerts((prev) => optimisticRemoveById(prev, tempId));
        setModalOpen(true);
      },
      onSuccess: () => {
        void loadData();
      },
      onError: (createError) => {
        const message =
          createError instanceof ApiError && createError.status === 403
            ? "Premium Required: Upgrade to a Pro subscription to create custom alerts."
            : createError instanceof Error
              ? createError.message
              : "Failed to create alert.";
        setError(message);
        useToastStore.getState().pushToast({
          title: "Failed to create alert",
          message,
          tone: "error",
        });
      },
    });

    setSubmitting(false);
  };

  const toggleAlert = async (alert: ActiveAlert): Promise<void> => {
    if (isOptimisticId(alert.id)) return;
    const prevStatus = alert.status;
    const nextActive = prevStatus !== "active";
    const nextStatus: ActiveAlert["status"] = nextActive ? "active" : "paused";

    await runOptimistic({
      snapshot: () => prevStatus,
      apply: () => setAlerts((prev) => optimisticUpdateById(prev, alert.id, { status: nextStatus })),
      commit: () => alertsApi.update(alert.id, { is_active: nextActive }),
      rollback: (previousStatus) =>
        setAlerts((prev) => optimisticUpdateById(prev, alert.id, { status: previousStatus })),
      onError: (updateError) => {
        const message =
          updateError instanceof Error ? updateError.message : "Failed to update alert.";
        setError(message);
        useToastStore.getState().pushToast({
          title: "Failed to update alert",
          message,
          tone: "error",
        });
      },
    });
  };

  const removeAlert = async (alertId: string): Promise<void> => {
    if (isOptimisticId(alertId)) return;
    const removedIndex = alerts.findIndex((item) => item.id === alertId);
    const removedItem = removedIndex >= 0 ? alerts[removedIndex] : undefined;
    if (!removedItem) return;

    await runOptimistic({
      snapshot: () => ({ item: removedItem, index: removedIndex }),
      apply: () => setAlerts((prev) => optimisticRemoveById(prev, alertId)),
      commit: () => alertsApi.delete(alertId),
      rollback: ({ item, index }) =>
        setAlerts((prev) => {
          if (prev.some((existing) => existing.id === item.id)) return prev;
          const next = [...prev];
          next.splice(Math.min(Math.max(0, index), next.length), 0, item);
          return next;
        }),
      onError: (deleteError) => {
        const message =
          deleteError instanceof Error ? deleteError.message : "Failed to delete alert.";
        setError(message);
        useToastStore.getState().pushToast({
          title: "Failed to delete alert",
          message,
          tone: "error",
        });
      },
    });
  };

  return (
    <div className="space-y-6">
      <div className="flex items-center justify-between">
        <h1 className="font-display text-xl font-bold text-nq-text-primary">Smart Alert Center</h1>
        <Button size="sm" onClick={() => setModalOpen(true)} disabled={loading}>
          <Plus className="h-3.5 w-3.5" />
          New Alert
        </Button>
      </div>
      {error ? (
        <div className="rounded-lg border border-[var(--nq-border)] bg-[rgba(239,68,68,0.05)] p-4 text-sm text-[var(--nq-text-primary)]">
          <p className="font-semibold text-[var(--nq-bear)]">{error}</p>
          {error.includes("401") || error.toLowerCase().includes("unauthorized") ? (
            <div className="mt-2 flex flex-col gap-2 sm:flex-row sm:items-center justify-between">
              <span className="text-xs text-[var(--nq-text-secondary)]">Please sign in to configure and monitor real-time smart alerts.</span>
              <Link href="/login">
                <Button size="sm">Sign In</Button>
              </Link>
            </div>
          ) : (
            <span className="text-xs text-[var(--nq-text-secondary)]">There was a problem communicating with the alert service.</span>
          )}
        </div>
      ) : null}

      <div className="grid grid-cols-12 gap-4">
        {/* Active alerts */}
        <div className="col-span-12 lg:col-span-7">
          <Card>
            <CardHeader className="px-4 pt-3">
              <CardTitle>Active Alerts</CardTitle>
              <Badge variant="accent">{loading ? <Skeleton className="h-3.5 w-14" /> : `${activeCount} active`}</Badge>
            </CardHeader>
            {loading ? (
              <div className="p-4">
                <SkeletonList rows={4} withAvatar label="Loading active alerts" />
              </div>
            ) : (
            <>
            <div className="divide-y divide-nq-border">
              {paginatedAlerts.map((alert) => {
                const Icon = typeIcons[alert.type];
                return (
                  <div key={alert.id} className="flex items-center gap-3 px-4 py-3 hover:bg-nq-bg-card/50 transition-colors">
                    <div className="flex h-8 w-8 items-center justify-center rounded-nq bg-nq-bg-elevated">
                      <Icon className="h-4 w-4 text-nq-text-secondary" />
                    </div>
                    <div className="flex-1 min-w-0">
                      <div className="flex items-center gap-2">
                        <span className="text-xs font-semibold text-nq-text-primary">{alert.name}</span>
                        <Badge variant={statusColors[alert.status]}>{alert.status}</Badge>
                      </div>
                      <div className="flex items-center gap-2 mt-0.5">
                        <span className="font-mono text-[10px] text-nq-accent">{alert.symbol}</span>
                        <span className="text-[10px] text-nq-text-tertiary">
                          {alert.lastTriggered ? `Last: ${alert.lastTriggered}` : "Never triggered"}
                        </span>
                        <span className="text-[10px] text-nq-text-tertiary">
                          ({alert.timesTriggered}x)
                        </span>
                      </div>
                    </div>
                    <div className="flex gap-1">
                      <Button
                        variant="ghost"
                        size="icon"
                        className="h-7 w-7"
                        disabled
                        title="Inline alert editing coming soon — pause or delete and recreate"
                        aria-label="Edit alert (unavailable)"
                      >
                        <Edit className="h-3 w-3" />
                      </Button>
                      <Button variant="ghost" size="icon" className="h-7 w-7" onClick={() => void toggleAlert(alert)}>
                        <Pause className="h-3 w-3" />
                      </Button>
                      <Button variant="ghost" size="icon" className="h-7 w-7 text-nq-bear" onClick={() => void removeAlert(alert.id)}>
                        <Trash2 className="h-3 w-3" />
                      </Button>
                    </div>
                  </div>
                );
              })}
              {!loading && alerts.length === 0 ? (
                <div className="p-4">
                  <ListEmptyState
                    icon={<Bell className="h-5 w-5" />}
                    title="No alerts configured yet"
                    description="Set price or percentage thresholds to get notified immediately when markets move."
                    primaryAction={{
                      label: "New Alert",
                      onClick: () => setModalOpen(true),
                      icon: <Plus className="h-3.5 w-3.5" />,
                    }}
                  />
                </div>
              ) : null}
            </div>
            <PaginationControls
              page={alertsPage}
              pageSize={ALERTS_PAGE_SIZE}
              totalItems={alerts.length}
              currentItemCount={paginatedAlerts.length}
              itemLabel="alerts"
              onPageChange={setAlertsPage}
            />
            </>
            )}
          </Card>
        </div>

        {/* Alert history */}
        <div className="col-span-12 lg:col-span-5">
          <Card>
            <CardHeader className="px-4 pt-3">
              <CardTitle>Alert History</CardTitle>
              <Badge>Live</Badge>
            </CardHeader>
            {loading ? (
              <div className="p-4">
                <SkeletonList rows={4} withTrailing={false} label="Loading alert history" />
              </div>
            ) : (
            <>
            <div className="divide-y divide-nq-border max-h-[500px] overflow-y-auto">
              {paginatedHistory.map((item) => {
                const Icon = typeIcons[item.type];
                const severityVar = `severity${item.severity}` as "severity1" | "severity2" | "severity3" | "severity4" | "severity5";
                return (
                  <div key={item.id} className="px-4 py-3 hover:bg-nq-bg-card/50 transition-colors">
                    <div className="flex items-center gap-2 mb-1">
                      <Badge variant={severityVar} className="px-1.5 py-0"><Icon className="h-3 w-3" /></Badge>
                      <span className="font-mono text-[10px] font-semibold text-nq-accent">{item.symbol}</span>
                      <span className="text-[10px] text-nq-text-tertiary ml-auto">{item.time}</span>
                    </div>
                    <p className="text-xs text-nq-text-secondary leading-tight">{item.message}</p>
                  </div>
                );
              })}
              {!loading && history.length === 0 ? (
                <div className="p-4">
                  <ListEmptyState
                    title="No recent alert events"
                    description="Triggered alerts and signal notifications will appear here in real time."
                    compact
                  />
                </div>
              ) : null}
            </div>
            <PaginationControls
              page={historyPage}
              pageSize={HISTORY_PAGE_SIZE}
              totalItems={history.length}
              currentItemCount={paginatedHistory.length}
              itemLabel="events"
              onPageChange={setHistoryPage}
            />
            </>
            )}
          </Card>
        </div>
      </div>

      <Modal open={modalOpen} onOpenChange={setModalOpen} title="Create New Alert" description="Configure alert rules to notify you when market conditions are met.">
        <div className="space-y-4 pt-2">
          <div className="space-y-2">
            <label className="text-sm font-medium text-nq-text-primary">Symbol</label>
            <Input value={formData.symbol} onChange={(e) => setFormData({ ...formData, symbol: e.target.value })} placeholder="E.g. RELIANCE" />
          </div>
          <div className="space-y-2">
            <label className="text-sm font-medium text-nq-text-primary">Condition</label>
            <Select value={formData.condition} onChange={(e) => setFormData({ ...formData, condition: e.target.value as AlertCondition })}>
              {(Object.keys(CONDITION_LABELS) as AlertCondition[]).map((key) => (
                <option key={key} value={key}>{CONDITION_LABELS[key]}</option>
              ))}
            </Select>
          </div>
          <div className="space-y-2">
            <label className="text-sm font-medium text-nq-text-primary">
              {formData.condition.startsWith("PERCENT") ? "Move (%)" : "Price (₹)"}
            </label>
            <Input type="number" min="0" step="any" value={formData.threshold} onChange={(e) => setFormData({ ...formData, threshold: e.target.value })} placeholder={formData.condition.startsWith("PERCENT") ? "E.g. 3" : "E.g. 2500"} />
          </div>
          <p className="text-xs text-nq-text-tertiary">
            Checked about once a minute against the latest stored quote. An alert fires once, appears in your notifications, and is then paused.
          </p>
          <div className="flex justify-end gap-3 mt-6">
            <Button variant="secondary" onClick={() => setModalOpen(false)}>Cancel</Button>
            <Button onClick={() => void submitAlert()} disabled={submitting}>{submitting ? "Saving..." : "Create Alert"}</Button>
          </div>
        </div>
      </Modal>
    </div>
  );
}
