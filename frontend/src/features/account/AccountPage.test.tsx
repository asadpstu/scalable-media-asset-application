// @vitest-environment jsdom
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { SessionActionsProvider } from "@/entities/session/SessionActions";
import { mockApi, renderWithProviders, USER, type Api } from "@/test/harness";
import { AccountPage } from "./AccountPage";
import { describeDevice } from "./device";

let api: Api;
const actions = { signOut: vi.fn(async () => undefined), signOutEverywhere: vi.fn(async () => undefined), adoptToken: vi.fn() };
const sessions = [
  { id: "s-here", created_at: "2026-12-01T00:00:00Z", last_used_at: "2026-12-12T00:00:00Z", expires_at: "2026-12-20T00:00:00Z", user_agent: "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/131.0 Safari/537.36", client_ip: "10.0.0.5", current: true },
  { id: "s-phone", created_at: "2026-12-02T00:00:00Z", last_used_at: "2026-12-11T00:00:00Z", expires_at: "2026-12-20T00:00:00Z", user_agent: "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) Version/18.0 Mobile Safari/604.1", client_ip: "10.0.0.9", current: false },
];

function renderPage() {
  return renderWithProviders(
    <SessionActionsProvider value={actions}>
      <AccountPage token="t" user={USER} navigate={vi.fn()} />
    </SessionActionsProvider>,
  );
}

beforeEach(() => {
  Object.values(actions).forEach((fn) => fn.mockClear());
  api = mockApi();
  api.on("GET", "/api/v1/auth/sessions", { body: sessions });
});

describe("account & security", () => {
  it("describes devices from their user agent", () => {
    expect(describeDevice(sessions[0].user_agent)).toBe("Chrome on macOS");
    expect(describeDevice(sessions[1].user_agent)).toBe("Safari on iOS");
    expect(describeDevice("python-httpx/0.28")).toBe("API client · python-httpx");
    expect(describeDevice(null)).toBe("Unknown device");
  });

  it("lists sessions with this device first and signs out another one", async () => {
    api.on("DELETE", "/api/v1/auth/sessions/s-phone", { status: 204 });
    const user = userEvent.setup();
    renderPage();
    const list = await screen.findByRole("list", { name: "Signed-in devices" });
    const rows = within(list).getAllByRole("listitem");
    expect(rows[0]).toHaveTextContent("Chrome on macOS");
    expect(rows[0]).toHaveTextContent("This device");
    await user.click(within(list).getByRole("button", { name: "Sign out Safari on iOS" }));
    await user.click(within(await screen.findByRole("dialog", { name: "Sign out Safari on iOS?" })).getByRole("button", { name: "Sign out session" }));
    await waitFor(() => expect(api.callsTo("DELETE", "/api/v1/auth/sessions/s-phone")).toHaveLength(1));
    await waitFor(() => expect(within(list).getAllByRole("listitem")).toHaveLength(1));
  });

  it("validates the password form before sending anything", async () => {
    const user = userEvent.setup();
    renderPage();
    await user.click(screen.getByRole("button", { name: "Change password" }));
    expect(screen.getByText("Enter your current password.")).toBeInTheDocument();
    await user.type(screen.getByLabelText("Current password"), "old-password-123");
    await user.type(screen.getByLabelText("New password"), "short");
    await user.type(screen.getByLabelText("Confirm new password"), "different");
    await user.click(screen.getByRole("button", { name: "Change password" }));
    expect(screen.getByText("Use at least 12 characters.")).toBeInTheDocument();
    expect(screen.getByText("The passwords do not match.")).toBeInTheDocument();
    expect(screen.getByLabelText("New password")).toHaveAttribute("aria-invalid", "true");
    expect(api.callsTo("POST", "/api/v1/auth/password")).toHaveLength(0);
  });

  it("changes the password, adopts the new token and reports server errors", async () => {
    let reject = true;
    api.on("POST", "/api/v1/auth/password", () =>
      reject
        ? { status: 401, body: { title: "Unauthorized", detail: "Current password is incorrect", code: "invalid_credentials" } }
        : { body: { access_token: "new-token", token_type: "bearer", expires_in_seconds: 900, session_id: "s-new", refresh_expires_in_seconds: 1209600 } },
    );
    const user = userEvent.setup();
    renderPage();
    await user.type(screen.getByLabelText("Current password"), "old-password-123");
    await user.type(screen.getByLabelText("New password"), "a-new-password-456");
    await user.type(screen.getByLabelText("Confirm new password"), "a-new-password-456");
    await user.click(screen.getByRole("button", { name: "Change password" }));
    expect(await screen.findByText("Current password is incorrect")).toBeInTheDocument();
    expect(actions.adoptToken).not.toHaveBeenCalled();
    reject = false;
    await user.click(screen.getByRole("button", { name: "Change password" }));
    await waitFor(() => expect(actions.adoptToken).toHaveBeenCalledWith("new-token", 900));
    expect(await screen.findByText("Password changed")).toBeInTheDocument();
    expect(screen.getByLabelText("Current password")).toHaveValue("");
  });

  it("confirms before signing out everywhere", async () => {
    const user = userEvent.setup();
    renderPage();
    await screen.findByRole("list", { name: "Signed-in devices" });
    await user.click(screen.getByRole("button", { name: "Sign out everywhere" }));
    const dialog = await screen.findByRole("dialog", { name: "Sign out everywhere?" });
    expect(dialog).toHaveTextContent("including 1 other device");
    await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
    expect(actions.signOutEverywhere).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Sign out everywhere" }));
    await user.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Sign out everywhere" }));
    await waitFor(() => expect(actions.signOutEverywhere).toHaveBeenCalledTimes(1));
  });
});
