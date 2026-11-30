import type { Dashboard, Page, Prospect, ProspectDetail, Review, ReviewInput, Session } from "../types/commercial";
import type { DiscoveryData, DiscoveryInput, DiscoveryRun } from "../types/discovery";
import type { OdooBatch, OdooCompanyStatus, OdooExportInput, OdooPreparation } from "../types/odoo";

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

async function request<T>(url: string, init?: RequestInit): Promise<T> {
  const response = await fetch(url, { credentials: "same-origin", ...init });
  if (!response.ok) {
    const body: unknown = await response.json().catch(() => null);
    throw new ApiError(response.status, body ? JSON.stringify(body) : `Erreur HTTP ${response.status}`);
  }
  return response.json() as Promise<T>;
}

export const api = {
  session: () => request<Session>("/api/commercial/session/"),
  dashboard: () => request<Dashboard>("/api/commercial/dashboard/"),
  prospects: (params: URLSearchParams) => request<Page<Prospect>>(`/api/commercial/prospects/?${params}`),
  prospect: (id: string) => request<ProspectDetail>(`/api/commercial/prospects/${encodeURIComponent(id)}/`),
  prepareOdoo: (companyIds: string[], csrf: string) => request<OdooPreparation>("/api/odoo/prepare/", {
    method: "POST", headers: { "Content-Type": "application/json", "X-CSRFToken": csrf },
    body: JSON.stringify({ company_ids: companyIds }),
  }),
  odooPreparation: (id: string) => request<OdooPreparation>(`/api/odoo/preparations/${encodeURIComponent(id)}/`),
  exportOdoo: (input: OdooExportInput, csrf: string) => request<OdooBatch>("/api/odoo/batches/", {
    method: "POST", headers: { "Content-Type": "application/json", "X-CSRFToken": csrf }, body: JSON.stringify(input),
  }),
  odooBatch: (id: string) => request<OdooBatch>(`/api/odoo/batches/${encodeURIComponent(id)}/`),
  retryOdoo: (id: string, itemIds: string[], csrf: string, updates?: OdooExportInput["items"]) => request<OdooBatch>(`/api/odoo/batches/${encodeURIComponent(id)}/retry/`, {
    method: "POST", headers: { "Content-Type": "application/json", "X-CSRFToken": csrf }, body: JSON.stringify({ item_ids: itemIds, ...(updates ? { updates } : {}) }),
  }),
  odooCompany: (id: string) => request<OdooCompanyStatus>(`/api/odoo/companies/${encodeURIComponent(id)}/`),
  discovery: (page: number) => request<DiscoveryData>(`/api/commercial/discovery/?page=${page}`),
  launchDiscovery: (data: DiscoveryInput, csrf: string) =>
    request<DiscoveryRun>("/api/commercial/discovery/", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRFToken": csrf },
      body: JSON.stringify(data),
    }),
  review: (id: string, data: ReviewInput, csrf: string) =>
    request<Review>(`/api/commercial/prospects/${encodeURIComponent(id)}/reviews/`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRFToken": csrf },
      body: JSON.stringify(data),
    }),
};
