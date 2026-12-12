import { useState } from "react";
import { UserCheck, UserX, Users } from "lucide-react";
import type { TenantAdmin, UserAdmin } from "@/entities";
import { adminApi } from "@/entities/tenancy/api";
import { errorMessage } from "@/shared/api/client";
import { humanize } from "@/shared/lib/format";
import { useAsync } from "@/shared/lib/useAsync";
import { Alert, Badge, Button, ConfirmDialog, Drawer, EmptyState, SkeletonRows, StatusBadge, useToast } from "@/shared/ui";

/** The users of one workspace, with immediate enable/disable. */
export function WorkspaceUsersDrawer({
  token,
  tenant,
  currentUserId,
  onClose,
}: {
  token: string;
  tenant: TenantAdmin;
  currentUserId?: string;
  onClose: () => void;
}) {
  const toast = useToast();
  const users = useAsync(() => adminApi.users(token, tenant.id), [token, tenant.id]);
  const [disabling, setDisabling] = useState<UserAdmin | null>(null);
  const [busy, setBusy] = useState<string | null>(null);

  const setActive = async (user: UserAdmin, active: boolean) => {
    setBusy(user.id);
    try {
      const updated = await adminApi.setUserActive(token, user.id, active);
      users.setData((current) => (current ?? []).map((item) => (item.id === updated.id ? updated : item)));
      toast.show({
        tone: active ? "success" : "warning",
        title: active ? `${user.email} can sign in again` : `${user.email} was disabled`,
        description: active ? undefined : "Every session and access token of this user stopped working at once.",
      });
    } catch (caught) {
      toast.show({ tone: "danger", title: "Could not update the user", description: errorMessage(caught, "Try again.") });
    } finally {
      setBusy(null);
      setDisabling(null);
    }
  };

  const list = users.data ?? [];
  return (
    <>
      <Drawer open onClose={onClose} title={`Users · ${tenant.name}`} subtitle="Disabling a user signs them out everywhere immediately.">
        {users.error && <Alert tone="danger" title="Could not load users">{users.error}</Alert>}
        {users.loading ? (
          <SkeletonRows rows={3} height={56} />
        ) : !list.length ? (
          <EmptyState icon={Users} title="No users">This workspace has no users yet.</EmptyState>
        ) : (
          <ul className="user-list" aria-label={`Users of ${tenant.name}`}>
            {list.map((user) => {
              const self = user.id === currentUserId;
              return (
                <li key={user.id} className="user-list__item">
                  <span className="user-list__main">
                    <strong className="truncate" title={user.email}>{user.email}</strong>
                    <span className="row" style={{ gap: 6 }}>
                      <Badge>{humanize(user.role)}</Badge>
                      <StatusBadge status={user.is_active ? "active" : "disabled"} />
                      {self && <span className="muted text-sm">You</span>}
                    </span>
                  </span>
                  {user.is_active ? (
                    <Button
                      size="sm"
                      icon={UserX}
                      disabled={self}
                      title={self ? "You cannot disable your own account" : undefined}
                      loading={busy === user.id}
                      onClick={() => setDisabling(user)}
                    >
                      Disable
                    </Button>
                  ) : (
                    <Button size="sm" variant="primary" icon={UserCheck} loading={busy === user.id} onClick={() => void setActive(user, true)}>
                      Enable
                    </Button>
                  )}
                </li>
              );
            })}
          </ul>
        )}
      </Drawer>
      <ConfirmDialog
        open={Boolean(disabling)}
        options={disabling ? {
          title: `Disable ${disabling.email}?`,
          description: "They are signed out of every browser and API client right away and cannot sign in until enabled again. Their assets stay untouched.",
          confirmLabel: "Disable user",
          tone: "danger",
        } : null}
        onCancel={() => setDisabling(null)}
        onConfirm={() => (disabling ? setActive(disabling, false) : undefined)}
      />
    </>
  );
}
