import { Activity, Boxes, Building2, GitBranch, LayoutDashboard, Network, Upload, type LucideIcon } from "lucide-react";
import type { Page } from "@/shared/lib/routing";

export interface NavItem {
  page: Page;
  label: string;
  icon: LucideIcon;
  description: string;
  section: "Workspace" | "Platform";
  platformAdminOnly?: boolean;
}

/** Single source of truth for navigation, breadcrumbs and the command palette. */
export const NAVIGATION: NavItem[] = [
  { page: "overview", label: "Overview", icon: LayoutDashboard, description: "Storage, processing and health at a glance", section: "Workspace" },
  { page: "assets", label: "Assets", icon: Boxes, description: "Browse, search and manage every asset", section: "Workspace" },
  { page: "upload", label: "Upload", icon: Upload, description: "Add media with resumable multipart upload", section: "Workspace" },
  { page: "lineage", label: "Lineage", icon: GitBranch, description: "Trace where an asset came from and what it produced", section: "Workspace" },
  { page: "pipelines", label: "Processing", icon: Activity, description: "Live processing runs, stages and outputs", section: "Workspace" },
  { page: "architecture", label: "Architecture", icon: Network, description: "How the platform is built", section: "Platform" },
  { page: "administration", label: "Administration", icon: Building2, description: "Workspaces, quotas and enforcement", section: "Platform", platformAdminOnly: true },
];

export function navItem(page: Page): NavItem {
  return NAVIGATION.find((item) => item.page === page) ?? NAVIGATION[0];
}
