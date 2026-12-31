"use client";

import { useEffect, useState } from "react";
import { Select } from "@neuroquant/ui";
import { Building, User } from "lucide-react";
import { organizationsApi, type OrganizationSummary } from "@/lib/api-client";

interface OrgOption {
  id: string;
  name: string;
  type: "personal" | "company";
  role: string;
}

const PERSONAL_WORKSPACE: OrgOption = {
  id: "personal",
  name: "Personal Workspace",
  type: "personal",
  role: "owner",
};

interface OrgSwitcherProps {
  collapsed?: boolean;
}

export function OrgSwitcher({ collapsed }: OrgSwitcherProps) {
  const [organizations, setOrganizations] = useState<OrgOption[]>([PERSONAL_WORKSPACE]);
  const [activeOrg, setActiveOrg] = useState<string>(PERSONAL_WORKSPACE.id);

  useEffect(() => {
    let active = true;
    organizationsApi
      .list()
      .then((orgs: OrganizationSummary[]) => {
        if (!active || !Array.isArray(orgs) || orgs.length === 0) return;
        const mapped: OrgOption[] = orgs.map((o) => ({
          id: o.id,
          name: o.name,
          type: "company",
          role: (o.role || "member").toLowerCase(),
        }));
        setOrganizations([PERSONAL_WORKSPACE, ...mapped]);
      })
      .catch(() => {
        // Stay on personal workspace when unauthenticated or unavailable.
      });
    return () => {
      active = false;
    };
  }, []);

  const currentOrg = organizations.find((o) => o.id === activeOrg) ?? PERSONAL_WORKSPACE;

  if (collapsed) {
    return (
      <div className="flex h-10 w-10 items-center justify-center rounded-nq mx-auto my-2 border border-nq-border bg-nq-bg-card" title={currentOrg.name}>
        {currentOrg.type === "company" ? <Building className="h-4 w-4 text-nq-text-secondary" aria-hidden="true" /> : <User className="h-4 w-4 text-nq-text-secondary" aria-hidden="true" />}
      </div>
    );
  }

  return (
    <div className="flex flex-col gap-1 px-4 py-3 border-b border-nq-border">
      <div className="flex items-center gap-2">
        <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded bg-nq-bg-card border border-nq-border">
          {currentOrg.type === "company" ? <Building className="h-4 w-4 text-nq-text-secondary" aria-hidden="true" /> : <User className="h-4 w-4 text-nq-text-secondary" aria-hidden="true" />}
        </div>
        <Select
          aria-label="Active workspace"
          value={activeOrg}
          onChange={(e) => setActiveOrg(e.target.value)}
          className="h-8 py-1 text-sm bg-transparent border-none flex-1 px-1 cursor-pointer font-medium"
        >
          {organizations.map((org) => (
            <option key={org.id} value={org.id}>
              {org.name}
            </option>
          ))}
        </Select>
      </div>
      <div className="text-xs text-nq-text-tertiary px-10">
        Role: <span className="font-medium text-nq-text-secondary capitalize">{currentOrg.role}</span>
      </div>
    </div>
  );
}
