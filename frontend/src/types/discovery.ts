export interface DiscoveryInput {
  campaigns: string[];
  regions: string[];
  limit: number;
  mode: "simulated" | "real";
  selection_profile: "all" | "pilot_100";
}

export interface DiscoveryRun {
  id: string;
  workflow_type: string;
  created_at: string;
  campaigns: string[];
  selection_profile: string;
  mode: string;
  status: string;
  current_step: string;
  selected: number | null;
  processed: number | null;
  candidates: number | null;
  analyses: number | null;
  duration_seconds: number;
  error: string;
  warnings: string[];
}

export interface DiscoveryData {
  campaigns: { segment: string; name: string }[];
  runs: DiscoveryRun[];
  count: number;
  next: number | null;
  previous: number | null;
  experiment: DiscoveryExperiment | null;
}

export interface DiscoveryExperiment {
  label: string;
  rows: {
    name: string;
    enterprise_number: string;
    candidate_id: string | null;
    previous_status: string;
    campaigns: Record<string, string>;
    evidence_quality: string;
    intent_status: string;
    analysis_status: string;
    opportunities: number;
  }[];
}
