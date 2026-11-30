export type ReviewStatus = "pending" | "accepted" | "rejected" | "needs_research" | "mixed";
export type HumanPriority = "unset" | "high" | "medium" | "low" | "mixed";
export type IdentityStatus = "unverified" | "confirmed" | "contested";

export interface Session {
  username: string;
  can_review: boolean;
  can_export_odoo: boolean;
  csrf_token: string;
}

export interface Campaign {
  id: string;
  name: string;
  segment: string;
}

export interface CampaignAssessment {
  candidate_id?: string;
  campaign_id?: string | null;
  segment: string;
  potential?: string | boolean | null;
  supporting_facts?: unknown[];
  reasons?: string[];
  [key: string]: unknown;
}

export interface Prospect {
  id: string;
  name: string;
  enterprise_number: string | null;
  region: string;
  is_simulated: boolean;
  candidate_count: number;
  candidate_ids: string[];
  campaign_count: number;
  campaigns: Campaign[];
  campaign_assessments: CampaignAssessment[];
  human_status: ReviewStatus;
  human_priority: HumanPriority;
  analysis_count: number;
  latest_analysis_at: string | null;
  historical_fit_score: number | null;
  odoo_export?: { status: string; odoo_id: number | null; odoo_url: string | null } | null;
}

export interface Fact {
  source_id: string;
  category?: string;
  excerpt: string;
  source_url?: string | null;
  retrieved_at?: string | null;
  verification_status: string;
  kind?: string;
}

export interface AnalysisRecord {
  created_at: string;
  provider: string;
  model: string;
  schema_version: string;
  response_data: {
    schema_version?: string;
    selected_campaigns?: string[];
    observed_facts?: Fact[];
    fact_sources?: Fact[];
    commercial_hypotheses?: {
      potential_opportunities?: { hypothesis: string; fact_ids: string[] }[];
      suggested_odoo_apps?: { app: string; condition: string; fact_ids: string[] }[];
      campaign_opportunities?: {
        campaign: string;
        hypothesis: string;
        fact_ids: string[];
        solution_ids: string[];
      }[];
      qualification_questions?: string[];
      missing_information?: string[];
      commercial_priority?: string;
      priority_reason?: { criteria: string[]; fact_ids: string[] };
    };
  };
}

export interface Review {
  status: Exclude<ReviewStatus, "mixed">;
  priority: Exclude<HumanPriority, "mixed">;
  identity_status: IdentityStatus;
  identity_url: string;
  note: string;
  reviewer: string | null;
  created_at: string | null;
}

export interface CandidateDetail {
  id: string;
  source_key: string;
  source_url: string;
  title: string;
  observed_fact: string;
  opportunity_type: string;
  discovery_status: string;
  relevance_status: string;
  campaign: Campaign | null;
  agent_run_id: string | null;
  provenance_metadata: Record<string, unknown>;
  campaign_assessments: CampaignAssessment[];
  evidence_quality: string | null;
  intent_status: string | null;
  has_exploitable_website_fact: boolean | null;
  live_analysis_eligible: boolean | null;
  analysis_eligibility: "eligible" | "no_exploitable_website_fact" | "not_checked" | "not_applicable";
  observed_facts: Fact[];
  fact_sources: Fact[];
  analyses: AnalysisRecord[];
  review: Review;
  review_history: Review[];
}

export interface ProspectDetail {
  id: string;
  name: string;
  enterprise_number: string | null;
  region: string;
  nace_codes: string[];
  website: string;
  is_active: boolean | null;
  is_simulated: boolean;
  record_status: string;
  campaigns: Campaign[];
  campaign_assessments: CampaignAssessment[];
  candidates: CandidateDetail[];
  solution_catalog: { version: number; labels: Record<string, string> } | null;
}

export interface Dashboard {
  companies: number;
  candidates: number;
  statuses: { human_status: ReviewStatus; count: number }[];
  regions: { region: string; count: number }[];
  sectors: { campaign__segment: string; count: number }[];
}

export interface Page<T> {
  count: number;
  next: string | null;
  previous: string | null;
  results: T[];
}

export type ReviewInput = Partial<Pick<Review, "status" | "priority" | "identity_status" | "note">>;
