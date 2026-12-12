// @vitest-environment jsdom
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { PipelineEventsProvider } from "@/entities/pipeline/PipelineEvents";
import { SessionActionsProvider } from "@/entities/session/SessionActions";
import { asset, mockApi, renderWithProviders, searchResponse, USER, type Api } from "@/test/harness";
import { readPreference } from "@/shared/lib/preferences";
import { Shell } from "./App";

let api: Api;
const actions = { signOut: vi.fn(async () => undefined), signOutEverywhere: vi.fn(async () => undefined), adoptToken: vi.fn() };

function renderShell(hash = "#/assets", theme: "light" | "dark" = "light", toggleTheme = vi.fn()) {
  window.location.hash = hash;
  renderWithProviders(
    <PipelineEventsProvider token="t" onOpen={() => undefined}>
      <SessionActionsProvider value={actions}>
        <Shell token="t" user={USER} signOut={actions.signOut} signOutEverywhere={actions.signOutEverywhere} theme={theme} toggleTheme={toggleTheme} />
      </SessionActionsProvider>
    </PipelineEventsProvider>,
  );
  return { toggleTheme };
}

beforeEach(() => {
  api = mockApi();
  api.on("POST", "/api/v1/assets/search", { body: searchResponse([asset({ filename: "arm-run.mp4" })]) });
  api.on("GET", /\/api\/v1\/pipeline-executions/, { body: [] });
});

describe("app shell", () => {
  it("navigates from the sidebar and keeps the breadcrumb and title in step", async () => {
    const user = userEvent.setup();
    renderShell();
    expect(await screen.findByRole("heading", { name: /assets/i, level: 1 })).toBeInTheDocument();
    const nav = screen.getByRole("navigation", { name: "Main" });
    await user.click(within(nav).getByRole("button", { name: "Lineage" }));
    await waitFor(() => expect(window.location.hash).toBe("#/lineage"));
    const crumbs = screen.getByRole("navigation", { name: "Breadcrumb" });
    expect(within(crumbs).getByText("Lineage")).toHaveAttribute("aria-current", "page");
    expect(within(nav).getByRole("button", { name: "Lineage" })).toHaveAttribute("aria-current", "page");
    expect(document.title).toBe("Lineage · Media Asset Console");
  });

  it("shows an entity breadcrumb for deep links and links back to the list", async () => {
    const user = userEvent.setup();
    const item = asset();
    api.on("GET", `/api/v1/assets/${item.id}`, { body: item });
    renderShell(`#/assets/${item.id}`);
    const crumbs = screen.getByRole("navigation", { name: "Breadcrumb" });
    expect(within(crumbs).getByText(/^Asset 00000000…$/)).toHaveAttribute("aria-current", "page");
    await user.click(within(crumbs).getByRole("link", { name: "Assets" }));
    await waitFor(() => expect(window.location.hash).toBe("#/assets"));
  });

  it("collapses the sidebar to a rail and remembers it", async () => {
    const user = userEvent.setup();
    renderShell();
    const toggle = screen.getByRole("button", { name: "Collapse sidebar" });
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    await user.click(toggle);
    expect(document.querySelector(".shell")).toHaveAttribute("data-rail", "true");
    expect(readPreference("sidebar", "expanded", ["expanded", "collapsed"] as const)).toBe("collapsed");
    expect(screen.getByRole("button", { name: "Expand sidebar" })).toHaveAttribute("aria-expanded", "false");
  });

  it("opens the account menu from the keyboard and returns focus on Escape", async () => {
    const user = userEvent.setup();
    renderShell();
    const trigger = screen.getByRole("button", { name: /account menu/i });
    trigger.focus();
    await user.keyboard("{ArrowDown}");
    const menu = await screen.findByRole("menu", { name: "Account" });
    await waitFor(() => expect(within(menu).getByRole("menuitem", { name: "Account & security" })).toHaveFocus());
    await user.keyboard("{ArrowDown}{ArrowDown}{ArrowDown}{ArrowDown}");
    expect(within(menu).getByRole("menuitem", { name: "Account & security" })).toHaveFocus(); // wraps around
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("menu")).not.toBeInTheDocument();
    expect(trigger).toHaveFocus();
  });

  it("toggles the theme from the top bar and the account menu", async () => {
    const user = userEvent.setup();
    const { toggleTheme } = renderShell("#/assets", "dark");
    await user.click(screen.getByRole("button", { name: "Switch to light theme" }));
    await user.click(screen.getByRole("button", { name: /account menu/i }));
    await user.click(await screen.findByRole("menuitem", { name: "Light theme" }));
    expect(toggleTheme).toHaveBeenCalledTimes(2);
  });

  it("opens the command palette with Ctrl+K and jumps to a page", async () => {
    const user = userEvent.setup();
    renderShell();
    await user.keyboard("{Control>}k{/Control}");
    const palette = await screen.findByRole("dialog", { name: "Command palette" });
    await user.type(within(palette).getByRole("combobox", { name: "Search commands" }), "account");
    await user.keyboard("{Enter}");
    await waitFor(() => expect(window.location.hash).toBe("#/account"));
    expect(screen.queryByRole("dialog", { name: "Command palette" })).not.toBeInTheDocument();
  });

  it("offers sign out everywhere from the account menu", async () => {
    const user = userEvent.setup();
    renderShell();
    await user.click(screen.getByRole("button", { name: /account menu/i }));
    await user.click(await screen.findByRole("menuitem", { name: "Sign out everywhere" }));
    expect(actions.signOutEverywhere).toHaveBeenCalled();
  });
});
