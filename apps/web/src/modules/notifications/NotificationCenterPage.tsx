"use client";

import { useMemo, useState } from "react";
import { BellRing, Check, MessagesSquare } from "lucide-react";
import {
  Badge, Button, Card, CardContent, CardDescription, CardHeader, CardTitle,
  DashboardEmptyState, ListEmptyState, PaginationControls, Tabs, TabsContent, TabsList, TabsTrigger, cn,
} from "@neuroquant/ui";
import { Link } from "@/i18n/navigation";
import { useMarkNotificationReadMutation, useNotificationsQuery } from "@/hooks/queries/useNotifications";
import { useSignalAlerts } from "@/hooks/useSignalAlerts";
import { useToastStore } from "@/stores/toast-store";

export function NotificationCenterPage(): JSX.Element {
  const { data } = useNotificationsQuery();
  const markReadMutation = useMarkNotificationReadMutation();
  const pushToast = useToastStore((state) => state.pushToast);
  const { alerts } = useSignalAlerts();
  const [page, setPage] = useState(1);
  const [alertsPage, setAlertsPage] = useState(1);
  const PAGE_SIZE = 10;

  const rows = useMemo(() => {
    if (!data?.items) return [];
    return data.items.map((item) => ({
      id: item.id,
      title: item.title,
      detail: item.message,
      isRead: item.is_read,
      tone:
        item.level === "error"
          ? "sell"
          : item.level === "warning"
            ? "neutral"
            : "buy",
      time: new Date(item.created_at).toLocaleTimeString(),
    }));
  }, [data]);

  const unreadCount = useMemo(() => rows.filter((r) => !r.isRead).length, [rows]);
  const paginatedRows = useMemo(() => {
    const start = (page - 1) * PAGE_SIZE;
    return rows.slice(start, start + PAGE_SIZE);
  }, [rows, page]);
  const paginatedAlerts = useMemo(() => {
    const start = (alertsPage - 1) * PAGE_SIZE;
    return alerts.slice(start, start + PAGE_SIZE);
  }, [alerts, alertsPage]);

  const handleMarkRead = (id: string) => {
    markReadMutation.mutate(id, {
      onError: (err) => {
        pushToast({
          tone: "error",
          title: "Could not mark as read",
          message: err instanceof Error ? err.message : "Notification status was restored.",
        });
      },
    });
  };

  return (
    <Card className="bg-[var(--ds-surface-1)]/90">
      <CardHeader>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <CardTitle>Notification Center</CardTitle>
            <CardDescription>
              Unified panel for alerts, platform events, and collaboration
              updates.
            </CardDescription>
          </div>
          {unreadCount > 0 ? (
            <Badge variant="accent">{unreadCount} unread</Badge>
          ) : (
            <Badge variant="secondary">All caught up</Badge>
          )}
        </div>
      </CardHeader>
      <CardContent>
        <Tabs defaultValue="all">
          <TabsList>
            <TabsTrigger value="all">All</TabsTrigger>
            <TabsTrigger value="alerts">Alerts</TabsTrigger>
            <TabsTrigger value="messages">Messages</TabsTrigger>
          </TabsList>
          <TabsContent value="all" className="mt-4 space-y-2">
            {rows.length === 0 ? (
              <DashboardEmptyState
                icon={<BellRing className="h-6 w-6" />}
                title="No notifications yet"
                description="Account updates, triggered alerts, and system events will show up here."
                action={
                  <Link
                    href="/alerts"
                    className="inline-flex h-8 items-center justify-center rounded-[var(--ds-radius-lg)] bg-[var(--ds-color-primary-400)] px-3 text-xs font-semibold text-[var(--ds-text-invert)] transition-colors duration-150 hover:bg-[var(--ds-color-primary-300)]"
                  >
                    Configure alerts
                  </Link>
                }
              />
            ) : null}
            {paginatedRows.map((item) => (
              <div
                key={item.id}
                className={cn(
                  "flex items-start justify-between gap-3 rounded-[var(--ds-radius-lg)] border border-[var(--ds-border-subtle)] p-3 transition-colors duration-150",
                  item.isRead ? "bg-[var(--ds-surface-1)] opacity-75" : "bg-[var(--ds-surface-2)]"
                )}
              >
                <div className="flex items-start gap-2 min-w-0">
                  <BellRing
                    aria-hidden="true"
                    className={cn(
                      "mt-0.5 h-4 w-4 shrink-0",
                      item.isRead ? "text-[var(--ds-text-muted)]" : "text-[var(--ds-color-primary-300)]"
                    )}
                  />
                  <div className="min-w-0">
                    <p className="text-sm font-medium text-[var(--ds-text-primary)]">{item.title}</p>
                    <p className="text-xs text-[var(--ds-text-secondary)]">
                      {item.detail}
                    </p>
                  </div>
                </div>
                <div className="flex shrink-0 flex-col items-end gap-1.5">
                  <div className="flex items-center gap-2">
                    <Badge variant={item.tone as "buy" | "sell" | "neutral"}>
                      {item.isRead ? "Read" : "New"}
                    </Badge>
                    {!item.isRead && (
                      <Button
                        type="button"
                        variant="ghost"
                        size="sm"
                        onClick={() => handleMarkRead(item.id)}
                        className="h-7 px-2 text-xs"
                      >
                        <Check className="mr-1 h-3.5 w-3.5" aria-hidden="true" />
                        Mark read
                      </Button>
                    )}
                  </div>
                  <p className="text-[11px] text-[var(--ds-text-muted)]">
                    {item.time}
                  </p>
                </div>
              </div>
            ))}
            <PaginationControls
              page={page}
              pageSize={PAGE_SIZE}
              totalItems={rows.length}
              currentItemCount={paginatedRows.length}
              itemLabel="notifications"
              onPageChange={setPage}
              className="mt-2 px-0"
            />
          </TabsContent>
          <TabsContent
            value="alerts"
            className="mt-4 space-y-2"
          >
            {alerts.length === 0 ? (
              <ListEmptyState
                icon={<BellRing className="h-5 w-5" />}
                title="No signal alerts yet"
                description="Live model buy/sell signals will stream into this tab during market hours."
                action={
                  <Link
                    href="/terminal"
                    className="inline-flex h-8 items-center justify-center rounded-[var(--ds-radius-lg)] border border-[var(--ds-border-subtle)] bg-[var(--ds-surface-2)] px-3 text-xs font-semibold text-[var(--ds-text-primary)] transition-colors duration-150 hover:bg-[var(--ds-surface-3)]"
                  >
                    Open Terminal
                  </Link>
                }
              />
            ) : null}
            {paginatedAlerts.map((alert, i) => (
              <div
                key={`${alert.timestamp}-${i}`}
                className="flex items-start justify-between gap-3 rounded-[var(--ds-radius-lg)] border border-[var(--ds-border-subtle)] bg-[var(--ds-surface-2)] p-3"
              >
                <div className="flex items-start gap-2">
                  <BellRing aria-hidden="true" className="mt-0.5 h-4 w-4 text-nq-accent" />
                  <div>
                    <p className="text-sm font-medium">{alert.symbol} - {alert.direction}</p>
                    <p className="text-xs text-[var(--ds-text-secondary)]">
                      {alert.message}
                    </p>
                  </div>
                </div>
                <div className="text-right">
                  <Badge variant={alert.direction.includes("BUY") ? "bull" : alert.direction.includes("SELL") ? "bear" : "sideways"}>
                    {(alert.confidence * 100).toFixed(0)}% Conf
                  </Badge>
                  <p className="mt-1 text-[11px] text-[var(--ds-text-muted)]">
                    {new Date(alert.timestamp).toLocaleTimeString()}
                  </p>
                </div>
              </div>
            ))}
            <PaginationControls
              page={alertsPage}
              pageSize={PAGE_SIZE}
              totalItems={alerts.length}
              currentItemCount={paginatedAlerts.length}
              itemLabel="signal alerts"
              onPageChange={setAlertsPage}
              className="mt-2 px-0"
            />
          </TabsContent>
          <TabsContent value="messages" className="mt-4">
            <div className="rounded-[var(--ds-radius-lg)] border border-[var(--ds-border-subtle)] bg-[var(--ds-surface-2)] p-5 text-sm text-[var(--ds-text-secondary)] inline-flex items-center gap-2">
              <MessagesSquare aria-hidden="true" className="h-4 w-4" /> Team messages will appear
              here.
            </div>
          </TabsContent>
        </Tabs>
      </CardContent>
    </Card>
  );
}
