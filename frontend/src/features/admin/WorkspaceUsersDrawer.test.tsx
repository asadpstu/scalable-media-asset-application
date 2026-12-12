// @vitest-environment jsdom
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { TenantAdmin } from "@/entities";
import { mockApi, renderWithProviders, USER, type Api } from "@/test/harness";
import { WorkspaceUsersDrawer } from "./WorkspaceUsersDrawer";

let api: Api;
const tenant = { id: USER.tenant_id, name: "Robotics Lab" } as TenantAdmin;
const users = [
  { id: USER.id, email: USER.email, role: "admin", is_active: true, tenant_id: USER.tenant_id },
  { id: "u-2", email: "member@example.com", role: "member", is_active: true, tenant_id: USER.tenant_id },
  { id: "u-3", email: "former@example.com", role: "member", is_active: false, tenant_id: USER.tenant_id },
];

beforeEach(() => {
  api = mockApi();
  api.on("GET", `/api/v1/admin/tenants/${USER.tenant_id}/users`, { body: users });
  api.on("PATCH", /\/api\/v1\/admin\/users\/.+/, (call) => {
    const id = call.path.split("/").pop()!;
    return { body: { ...users.find((u) => u.id === id)!, ...(call.body as object) } };
  });
});

describe("workspace users", () => {
  it("disables a user only after confirmation, never the administrator themself", async () => {
    const user = userEvent.setup();
    const onClose = vi.fn();
    renderWithProviders(<WorkspaceUsersDrawer token="t" tenant={tenant} currentUserId={USER.id} onClose={onClose} />);
    const list = await screen.findByRole("list", { name: "Users of Robotics Lab" });
    const [self, member] = within(list).getAllByRole("listitem");
    expect(within(self).getByRole("button", { name: "Disable" })).toBeDisabled();
    await user.click(within(member).getByRole("button", { name: "Disable" }));
    const dialog = await screen.findByRole("dialog", { name: "Disable member@example.com?" });
    await user.click(within(dialog).getByRole("button", { name: "Disable user" }));
    await waitFor(() => expect(api.callsTo("PATCH", "/api/v1/admin/users/u-2")[0]?.body).toEqual({ is_active: false }));
    expect(await within(member).findByRole("button", { name: "Enable" })).toBeInTheDocument();
    expect(within(member).getByText("Disabled")).toBeInTheDocument();
  });

  it("re-enables a disabled user directly and closes with Escape", async () => {
    const user = userEvent.setup();
    const onClose = vi.fn();
    renderWithProviders(<WorkspaceUsersDrawer token="t" tenant={tenant} currentUserId={USER.id} onClose={onClose} />);
    const list = await screen.findByRole("list", { name: "Users of Robotics Lab" });
    await user.click(within(within(list).getAllByRole("listitem")[2]).getByRole("button", { name: "Enable" }));
    await waitFor(() => expect(api.callsTo("PATCH", "/api/v1/admin/users/u-3")[0]?.body).toEqual({ is_active: true }));
    await user.keyboard("{Escape}");
    expect(onClose).toHaveBeenCalled();
  });
});
