export interface OdooContent {
  name: string;
  description: string;
  contact_name: string;
  email_from: string;
  phone: string;
  website: string;
  email_subject: string;
  email_body: string;
}

export interface OdooPreparationItem {
  company_id: string;
  candidate_id: string | null;
  preview_id: string | null;
  status: string;
  blockers: string[];
  duplicates: { id: number; name: string; model: "crm.lead" | "res.partner"; exact_vat?: boolean; active?: boolean | null }[];
  content: OdooContent | null;
  existing_export?: { id: string; batch_id: string; status: string } | null;
  sections?: {
    facts: { source_id: string; verification_status: string; excerpt: string; source_url: string | null }[];
    hypotheses: { campaign: string; hypothesis: string; fact_ids: string[] }[];
    questions: string[];
    missing_information: string[];
  } | null;
}

export interface OdooPreparation {
  id: string;
  status: "pending" | "running" | "completed";
  items: OdooPreparationItem[];
}

export interface OdooBatchItem {
  id: string;
  company_id: string;
  candidate_id: string;
  status: string;
  odoo_id: number | null;
  odoo_url: string | null;
  error: string | null;
}

export interface OdooBatch {
  id: string;
  status: string;
  items: OdooBatchItem[];
}

export interface OdooCompanyStatus {
  company_id: string;
  status: string;
  odoo_id: number | null;
  odoo_url: string | null;
}

export interface OdooExportInput {
  items: { company_id: string; candidate_id: string; preview_id: string; content: OdooContent; approved: true; confirm_duplicate: boolean; duplicate_refs: string[]; confirmed_partner_id?: number }[];
}
