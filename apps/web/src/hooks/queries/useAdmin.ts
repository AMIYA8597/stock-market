import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { adminApi } from "@/lib/api-client";

export const ADMIN_QUERY_KEY = ["admin"] as const;
export const ADMIN_USERS_QUERY_KEY = [...ADMIN_QUERY_KEY, "users"] as const;

type AdminUserRow = {
  id: string;
  email: string;
  full_name: string | null;
  role: string;
  is_active: boolean;
};

export function useAdminUsersQuery() {
  return useQuery({
    queryKey: ADMIN_USERS_QUERY_KEY,
    queryFn: () => adminApi.listUsers(),
  });
}

export function useAdminContentQuery() {
  return useQuery({
    queryKey: [...ADMIN_QUERY_KEY, "content"],
    queryFn: () => adminApi.getContent(),
  });
}

export function useUpdateUserRoleMutation() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: ({ userId, role }: { userId: string; role: "USER" | "ADMIN" }) =>
      adminApi.updateUserRole(userId, role),
    onMutate: async ({ userId, role }) => {
      await queryClient.cancelQueries({ queryKey: ADMIN_USERS_QUERY_KEY });
      const previous = queryClient.getQueryData<AdminUserRow[]>(ADMIN_USERS_QUERY_KEY);
      queryClient.setQueryData<AdminUserRow[]>(ADMIN_USERS_QUERY_KEY, (current) =>
        current?.map((user) => (user.id === userId ? { ...user, role } : user))
      );
      return { previous };
    },
    onError: (_error, _variables, context) => {
      if (context?.previous !== undefined) {
        queryClient.setQueryData(ADMIN_USERS_QUERY_KEY, context.previous);
      }
    },
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: ADMIN_USERS_QUERY_KEY });
    },
  });
}
