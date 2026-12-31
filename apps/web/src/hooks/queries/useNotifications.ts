import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { notificationsApi } from "@/lib/api-client";

export const NOTIFICATIONS_QUERY_KEY = ["notifications"] as const;

type NotificationsResponse = Awaited<ReturnType<typeof notificationsApi.list>>;

export function useNotificationsQuery() {
  return useQuery({
    queryKey: NOTIFICATIONS_QUERY_KEY,
    queryFn: () => notificationsApi.list(),
    refetchInterval: 60 * 1000, // Background polling every minute
  });
}

export function useMarkNotificationReadMutation() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: (notificationId: string) => notificationsApi.markRead(notificationId),
    onMutate: async (notificationId) => {
      await queryClient.cancelQueries({ queryKey: NOTIFICATIONS_QUERY_KEY });
      const previous = queryClient.getQueryData<NotificationsResponse>(NOTIFICATIONS_QUERY_KEY);
      queryClient.setQueryData<NotificationsResponse>(NOTIFICATIONS_QUERY_KEY, (current) => {
        if (!current?.items) return current;
        return {
          ...current,
          items: current.items.map((item) =>
            item.id === notificationId ? { ...item, is_read: true } : item
          ),
        };
      });
      return { previous };
    },
    onError: (_error, _notificationId, context) => {
      if (context?.previous !== undefined) {
        queryClient.setQueryData(NOTIFICATIONS_QUERY_KEY, context.previous);
      }
    },
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: NOTIFICATIONS_QUERY_KEY });
    },
  });
}
