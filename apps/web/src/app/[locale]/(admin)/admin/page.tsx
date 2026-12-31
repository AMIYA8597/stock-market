"use client";

import { useCallback, useEffect, useState } from "react";
import { ConfirmDialog, PaginationControls, SkeletonTable } from "@neuroquant/ui";
import { adminApi } from "@/lib/api-client";
import { AuthGuard } from "@/components/auth/AuthGuard";
import { useAuth } from "@/hooks/useAuth";
import { isOrgAdmin } from "@/lib/rbac";

type User = {
  id: string;
  email: string;
  full_name: string | null;
  role: string;
  is_active: boolean;
};

export default function AdminRoutePage() {
  return (
    <AuthGuard>
      <AdminRoleGate />
    </AuthGuard>
  );
}

function AdminRoleGate() {
  const { user } = useAuth();

  if (!isOrgAdmin(user?.role)) {
    return (
      <div className="flex h-screen w-full items-center justify-center">
        <div className="text-center">
          <h1 className="text-2xl font-bold text-red-600 mb-2">Access Denied</h1>
          <p className="text-gray-600 dark:text-gray-400">You do not have admin privileges to view this page.</p>
        </div>
      </div>
    );
  }

  return <AdminDashboard />;
}

function AdminDashboard() {
  const [users, setUsers] = useState<User[]>([]);
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(20);
  const [hasNextPage, setHasNextPage] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [updating, setUpdating] = useState<string | null>(null); // userId of the user being updated
  const [pendingRoleChange, setPendingRoleChange] = useState<{
    user: User;
    newRole: "USER" | "ADMIN";
  } | null>(null);

  const fetchUsers = useCallback(async (targetPage = page, targetPageSize = pageSize) => {
    setLoading(true);
    setError(null);
    try {
      const offset = (targetPage - 1) * targetPageSize;
      // Request one extra row to determine if another page exists without changing backend contract.
      const data = await adminApi.listUsers(targetPageSize + 1, offset);
      setHasNextPage(data.length > targetPageSize);
      setUsers(data.slice(0, targetPageSize));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to fetch users");
    } finally {
      setLoading(false);
    }
  }, [page, pageSize]);

  useEffect(() => {
    void fetchUsers(page, pageSize);
  }, [fetchUsers, page, pageSize]);

  const confirmRoleChange = async () => {
    if (!pendingRoleChange) return;
    const { user: targetUser, newRole } = pendingRoleChange;
    setUpdating(targetUser.id);
    setError(null);
    try {
      const updatedUser = await adminApi.updateUserRole(targetUser.id, newRole);
      setUsers((prev) =>
        prev.map((user) => (user.id === targetUser.id ? updatedUser : user))
      );
      setPendingRoleChange(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to update user role");
    } finally {
      setUpdating(null);
    }
  };

  if (loading && users.length === 0) {
    return (
      <div className="p-4 sm:p-8 max-w-7xl mx-auto">
        <SkeletonTable rows={6} columns={6} label="Loading users" />
      </div>
    );
  }

  return (
    <div className="p-4 sm:p-8 max-w-7xl mx-auto">
      <div className="flex flex-wrap justify-between items-center gap-3 mb-6">
        <h1 className="text-2xl sm:text-3xl font-bold text-gray-900 dark:text-white">Admin Dashboard</h1>
        <button
          type="button"
          onClick={() => void fetchUsers(page, pageSize)}
          disabled={loading}
          className="bg-gray-100 hover:bg-gray-200 text-gray-800 font-semibold py-2 px-4 border border-gray-400 rounded shadow disabled:opacity-50 dark:bg-gray-700 dark:hover:bg-gray-600 dark:text-white dark:border-gray-600"
        >
          {loading ? "Refreshing..." : "Refresh"}
        </button>
      </div>

      {error && (
        <div className="bg-red-100 border border-red-400 text-red-700 px-4 py-3 rounded mb-6" role="alert">
          <span className="block sm:inline">{error}</span>
        </div>
      )}

      <div className="bg-white dark:bg-gray-800 shadow-md rounded-lg border dark:border-gray-700 overflow-hidden">
        {/* Desktop & Tablet table with sticky first column */}
        <div className="hidden md:block overflow-x-auto">
          <table className="min-w-full text-left text-sm whitespace-nowrap">
            <thead className="uppercase tracking-wider border-b-2 dark:border-neutral-600 bg-gray-50 dark:bg-gray-700 text-gray-600 dark:text-gray-300">
              <tr>
                <th scope="col" className="sticky left-0 z-10 bg-gray-50 dark:bg-gray-700 px-6 py-4 font-semibold">Email</th>
                <th scope="col" className="px-6 py-4 font-semibold">ID</th>
                <th scope="col" className="px-6 py-4 font-semibold">Full Name</th>
                <th scope="col" className="px-6 py-4 font-semibold">Status</th>
                <th scope="col" className="px-6 py-4 font-semibold">Role</th>
                <th scope="col" className="px-6 py-4 font-semibold text-center">Actions</th>
              </tr>
            </thead>
            <tbody>
              {users.map((user) => (
                <tr
                  key={user.id}
                  className="border-b dark:border-neutral-600 hover:bg-gray-50 dark:hover:bg-gray-700 transition duration-150 text-gray-800 dark:text-gray-200"
                >
                  <td className="sticky left-0 z-10 bg-white dark:bg-gray-800 px-6 py-4 font-medium">{user.email}</td>
                  <td className="px-6 py-4 font-mono text-xs">{user.id}</td>
                  <td className="px-6 py-4">{user.full_name || <span className="text-gray-400 italic">Not provided</span>}</td>
                  <td className="px-6 py-4">
                    <span
                      className={`px-2 inline-flex text-xs leading-5 font-semibold rounded-full ${
                        user.is_active
                          ? "bg-green-100 text-green-800 dark:bg-green-900/30 dark:text-green-400"
                          : "bg-red-100 text-red-800 dark:bg-red-900/30 dark:text-red-400"
                      }`}
                    >
                      {user.is_active ? "Active" : "Inactive"}
                    </span>
                  </td>
                  <td className="px-6 py-4 font-medium">{user.role}</td>
                  <td className="px-6 py-4 text-center">
                    <button
                      type="button"
                      onClick={() =>
                        setPendingRoleChange({
                          user,
                          newRole: user.role === "ADMIN" ? "USER" : "ADMIN",
                        })
                      }
                      disabled={updating === user.id}
                      className={`inline-flex items-center justify-center px-4 py-2 border border-transparent text-sm font-medium rounded-md shadow-sm text-white focus:outline-none focus:ring-2 focus:ring-offset-2 focus:ring-blue-500 disabled:opacity-50 disabled:cursor-not-allowed transition-colors ${
                        user.role === "ADMIN"
                          ? "bg-orange-600 hover:bg-orange-700"
                          : "bg-blue-600 hover:bg-blue-700"
                      }`}
                    >
                      {updating === user.id
                        ? "Updating..."
                        : user.role === "ADMIN"
                        ? "Demote to USER"
                        : "Promote to ADMIN"}
                    </button>
                  </td>
                </tr>
              ))}
              {users.length === 0 && (
                <tr>
                  <td colSpan={6} className="text-center py-8 text-gray-500 dark:text-gray-400">
                    No users found.
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>

        {/* Mobile stacked card view */}
        <div className="divide-y divide-gray-200 dark:divide-neutral-600 md:hidden">
          {users.length === 0 ? (
            <div className="px-4 py-8 text-center text-sm text-gray-500 dark:text-gray-400">
              No users found.
            </div>
          ) : (
            users.map((user) => (
              <div key={user.id} className="space-y-3 p-4 text-sm text-gray-800 dark:text-gray-200">
                <div className="flex items-start justify-between gap-2">
                  <div className="min-w-0">
                    <p className="truncate font-semibold">{user.email}</p>
                    <p className="truncate text-xs text-gray-500 dark:text-gray-400">
                      {user.full_name || "Not provided"}
                    </p>
                  </div>
                  <span
                    className={`shrink-0 px-2 inline-flex text-xs leading-5 font-semibold rounded-full ${
                      user.is_active
                        ? "bg-green-100 text-green-800 dark:bg-green-900/30 dark:text-green-400"
                        : "bg-red-100 text-red-800 dark:bg-red-900/30 dark:text-red-400"
                    }`}
                  >
                    {user.is_active ? "Active" : "Inactive"}
                  </span>
                </div>
                <div className="flex items-center justify-between gap-2 text-xs">
                  <span className="truncate font-mono text-gray-500 dark:text-gray-400">{user.id}</span>
                  <span className="shrink-0 font-semibold">{user.role}</span>
                </div>
                <button
                  type="button"
                  onClick={() =>
                    setPendingRoleChange({
                      user,
                      newRole: user.role === "ADMIN" ? "USER" : "ADMIN",
                    })
                  }
                  disabled={updating === user.id}
                  className={`w-full inline-flex items-center justify-center px-4 py-2 border border-transparent text-sm font-medium rounded-md shadow-sm text-white focus:outline-none focus:ring-2 focus:ring-offset-2 focus:ring-blue-500 disabled:opacity-50 disabled:cursor-not-allowed transition-colors ${
                    user.role === "ADMIN"
                      ? "bg-orange-600 hover:bg-orange-700"
                      : "bg-blue-600 hover:bg-blue-700"
                  }`}
                >
                  {updating === user.id
                    ? "Updating..."
                    : user.role === "ADMIN"
                    ? "Demote to USER"
                    : "Promote to ADMIN"}
                </button>
              </div>
            ))
          )}
        </div>

        <PaginationControls
          page={page}
          pageSize={pageSize}
          currentItemCount={users.length}
          hasNextPage={hasNextPage}
          isLoading={loading}
          itemLabel="users"
          onPageChange={setPage}
          onPageSizeChange={(nextSize) => {
            setPageSize(nextSize);
            setPage(1);
          }}
        />
      </div>

      <ConfirmDialog
        open={pendingRoleChange !== null}
        onOpenChange={(open) => {
          if (!open) setPendingRoleChange(null);
        }}
        title="Confirm role change"
        description={
          pendingRoleChange
            ? `Change ${pendingRoleChange.user.email} from ${pendingRoleChange.user.role} to ${pendingRoleChange.newRole}?`
            : ""
        }
        confirmLabel={
          pendingRoleChange?.newRole === "ADMIN" ? "Promote to ADMIN" : "Demote to USER"
        }
        cancelLabel="Cancel"
        variant="destructive"
        isLoading={updating !== null}
        onConfirm={confirmRoleChange}
      />
    </div>
  );
}
