import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { ProspectDetail } from "./pages/ProspectDetail";
import { ProspectTable } from "./pages/ProspectTable";
import { Discovery } from "./pages/Discovery";
import { api } from "./services/api";
import type { ProspectDetail as Detail, Session } from "./types/commercial";

afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

const session: Session = { username: "reviewer", can_review: true, can_export_odoo: true, csrf_token: "csrf" };
const detail: Detail = {
  id: "company-123", name: "Example", enterprise_number: "0123456749", region: "Brussels",
  nace_codes: ["12345"], website: "https://example.test/", is_active: null, is_simulated: false,
  record_status: "persisted", campaigns: [{ id: "retail-id", name: "Retail", segment: "retail" }],
  solution_catalog: { version: 1, labels: { retail_pos: "Retail point of sale", erp_crm: "Odoo ERP / CRM" } },
  campaign_assessments: [{ candidate_id: "anchor-id", segment: "retail", potential: "to_examine", reasons: ["Catalogue observed"] }],
  candidates: [
    {
      id: "candidate-123", source_key: "persisted-website-facts", source_url: "https://example.test/",
      title: "Website evidence", observed_fact: "Exact direct source text", opportunity_type: "qualified_fit",
      discovery_status: "pending", relevance_status: "unreviewed",
      campaign: { id: "retail-id", name: "Retail", segment: "retail" }, agent_run_id: null,
      provenance_metadata: { retained_from: "website" }, campaign_assessments: [], evidence_quality: null, intent_status: null,
      has_exploitable_website_fact: null, live_analysis_eligible: null, analysis_eligibility: "not_applicable",
      observed_facts: [{ source_id: "site:1", kind: "website_fact", category: "product_service", excerpt: "Exact source text", source_url: "https://example.test/", verification_status: "unverified" }],
      fact_sources: [],
      analyses: [{
        created_at: "2026-01-01", model: "test", provider: "mock", schema_version: "commercial_hypotheses_v2_1",
        response_data: { schema_version: "commercial_hypotheses_v2_1", observed_facts: [], fact_sources: [], commercial_hypotheses: { potential_opportunities: [{ hypothesis: "Inventory might help", fact_ids: ["site:1"] }], suggested_odoo_apps: [], qualification_questions: ["How?"], missing_information: [], commercial_priority: "high", priority_reason: { criteria: ["product_fit"], fact_ids: ["site:1"] } } },
      }],
      review: { status: "pending", priority: "unset", identity_status: "unverified", identity_url: "", note: "", reviewer: null, created_at: null },
      review_history: [],
    },
    {
      id: "anchor-id", source_key: "s2p19-company", source_url: "https://example.test/",
      title: "Cross-campaign evidence", observed_fact: "Observed catalogue", opportunity_type: "s2p19_evidence",
      discovery_status: "pending", relevance_status: "unreviewed", campaign: null, agent_run_id: "run-id",
      provenance_metadata: { s2p19: { intent_status: "observed" } },
      campaign_assessments: [{ candidate_id: "anchor-id", segment: "retail", potential: "to_examine", supporting_facts: [{ excerpt: "Catalogue evidence" }] }],
      evidence_quality: "sufficient", intent_status: "observed",
      has_exploitable_website_fact: true, live_analysis_eligible: true, analysis_eligibility: "eligible",
      observed_facts: [{ source_id: "candidate:anchor-id", kind: "candidate_evidence", excerpt: "Observed catalogue", source_url: "https://example.test/", verification_status: "unverified" }],
      fact_sources: [],
      analyses: [{
        created_at: "2026-01-02", model: "test-v3", provider: "mock", schema_version: "commercial_hypotheses_v3",
        response_data: { schema_version: "commercial_hypotheses_v3", selected_campaigns: ["retail", "industry"], commercial_hypotheses: { campaign_opportunities: [
          { campaign: "retail", hypothesis: "Inventory might help", fact_ids: ["candidate:anchor-id"], solution_ids: ["retail_pos", "retired_id"] },
          { campaign: "industry", hypothesis: "Processes might benefit", fact_ids: ["site:1"], solution_ids: ["erp_crm"] },
        ], qualification_questions: [], missing_information: [] } },
      }],
      review: { status: "pending", priority: "unset", identity_status: "unverified", identity_url: "", note: "", reviewer: null, created_at: null },
      review_history: [],
    },
  ],
};

describe("commercial review", () => {
  it("shows assessed campaigns on an anchor-only company without claiming opportunities", () => {
    const noop = () => {};
    render(<ProspectTable
      data={{ count: 1, next: null, previous: null, results: [{
        id: "company", name: "Anchor company", enterprise_number: null, region: "Brussels",
        is_simulated: false, candidate_count: 1, candidate_ids: ["anchor"],
        campaign_count: 2, campaigns: [
          { id: "retail", name: "Retail", segment: "retail" },
          { id: "industry", name: "Industry", segment: "industry" },
        ], campaign_assessments: [], human_status: "pending", human_priority: "unset",
        analysis_count: 2, latest_analysis_at: null, historical_fit_score: null,
      }] }}
      dashboard={{ companies: 1, candidates: 1, statuses: [], regions: [], sectors: [] }}
      filters={{ sector: "", setSector: noop, region: "", setRegion: noop, status: "", setStatus: noop,
        priority: "", setPriority: noop, page: 1, setPage: noop, sorting: [], setSorting: noop }}
      onSelect={noop}
    />);
    expect(screen.getByText("Retail, Industrie")).toBeTruthy();
    expect(screen.getByText(/une campagne évaluée ne signifie pas une opportunité confirmée/)).toBeTruthy();
    expect(screen.queryByText("Transversal")).toBeNull();
  });

  it("shows grouped company evidence and keeps v2.1, v3 and campaign assessments distinct", () => {
    render(<QueryClientProvider client={new QueryClient()}><ProspectDetail data={detail} session={session} onBack={() => {}} /></QueryClientProvider>);
    expect(screen.getByRole("heading", { name: "Example" })).toBeTruthy();
    fireEvent.mouseDown(screen.getByRole("tab", { name: /Sources observées/ }), { button: 0 });
    expect(screen.getByText("« Exact source text »")).toBeTruthy();
    expect(screen.getByText(/s2p19-company/)).toBeTruthy();
    expect(screen.getAllByText(/Provenance/)).toHaveLength(2);
    expect(screen.getByText("Analyse v3 éligible")).toBeTruthy();
    fireEvent.mouseDown(screen.getByRole("tab", { name: "Évaluations et IA" }), { button: 0 });
    expect(screen.getAllByRole("note")).toHaveLength(2);
    expect(screen.getAllByText(/Une intention d’achat n’est pas établie/)).toHaveLength(2);
    expect(screen.getByText("Hypothèses par campagne")).toBeTruthy();
    expect(screen.getByText("Analyse commerciale historique v2.1")).toBeTruthy();
    expect(screen.getAllByText(/Inventory might help/).length).toBeGreaterThan(0);
    const retailOpportunity = screen.getAllByText(/Inventory might help/)
      .map((element) => element.closest("li")).find((element) => element?.textContent?.includes("Retail"))!;
    const industryOpportunity = screen.getByText(/Processes might benefit/).closest("li")!;
    expect(within(retailOpportunity).getByText("Retail point of sale")).toBeTruthy();
    expect(within(retailOpportunity).getByText("retired_id (identifiant non reconnu dans le catalogue actuel)")).toBeTruthy();
    expect(within(retailOpportunity).queryByText("Odoo ERP / CRM")).toBeNull();
    expect(within(industryOpportunity).getByText("Odoo ERP / CRM")).toBeTruthy();
    expect(within(industryOpportunity).queryByText("Retail point of sale")).toBeNull();
    fireEvent.mouseDown(screen.getByRole("tab", { name: "Décisions humaines" }), { button: 0 });
    expect(screen.getAllByRole("button", { name: /Revoir cet élément/ })).toHaveLength(2);
  });

  it("falls back to stored solution IDs when the catalog is unavailable", () => {
    render(<QueryClientProvider client={new QueryClient()}><ProspectDetail data={{ ...detail, solution_catalog: null }} session={session} onBack={() => {}} /></QueryClientProvider>);
    fireEvent.mouseDown(screen.getByRole("tab", { name: "Évaluations et IA" }), { button: 0 });
    expect(screen.getByText("retail_pos (identifiant non reconnu dans le catalogue actuel)")).toBeTruthy();
    expect(screen.getByText("erp_crm (identifiant non reconnu dans le catalogue actuel)")).toBeTruthy();
  });

  describe("discovery", () => {
    it("starts simulated discovery with CSRF and requires confirmation for real mode", async () => {
      const fetchMock = vi.fn().mockImplementation((_url, init) => Promise.resolve({
        ok: true,
        json: async () => init?.method === "POST"
          ? { id: "run", status: "pending" }
          : { campaigns: [{ segment: "retail", name: "Retail" }, { segment: "odoo", name: "Odoo" }, { segment: "industry", name: "Industrie" }], runs: [], count: 0, next: null, previous: null, experiment: null },
      }));
      vi.stubGlobal("fetch", fetchMock);
      render(<QueryClientProvider client={new QueryClient()}><Discovery session={session} /></QueryClientProvider>);
      await screen.findByRole("button", { name: "Lancer la découverte" });
      fireEvent.change(screen.getByLabelText("Nombre maximal d’entreprises"), { target: { value: "2" } });
      fireEvent.click(screen.getByRole("button", { name: "Lancer la découverte" }));
      await waitFor(() => expect(fetchMock.mock.calls.some(([, init]) => init?.method === "POST")).toBe(true));
      const post = fetchMock.mock.calls.find(([, init]) => init?.method === "POST")![1];
      expect(post.headers["X-CSRFToken"]).toBe("csrf");
      expect(JSON.parse(post.body)).toMatchObject({ limit: 2, mode: "simulated" });
      fireEvent.change(screen.getByLabelText("Mode"), { target: { value: "real" } });
      expect(screen.getByRole("button", { name: "Lancer la découverte" }).hasAttribute("disabled")).toBe(true);
      fireEvent.click(screen.getByLabelText(/J’autorise le lancement réel/));
      expect(screen.getByRole("button", { name: "Lancer la découverte" }).hasAttribute("disabled")).toBe(false);
    });
  });

  it("posts reviews against the selected candidate without changing other history", async () => {
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, json: async () => ({ status: "accepted" }) });
    vi.stubGlobal("fetch", fetchMock);
    render(<QueryClientProvider client={new QueryClient()}><ProspectDetail data={detail} session={session} onBack={() => {}} /></QueryClientProvider>);
    fireEvent.mouseDown(screen.getByRole("tab", { name: "Décisions humaines" }), { button: 0 });
    const reviewButtons = screen.getAllByRole("button", { name: /Revoir cet élément/ });
    fireEvent.click(reviewButtons[1]);
    fireEvent.change(screen.getByLabelText("Statut"), { target: { value: "accepted" } });
    fireEvent.change(screen.getByLabelText("Note de revue"), { target: { value: "Transversalement vérifié" } });
    fireEvent.click(screen.getByRole("button", { name: "Enregistrer la revue" }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
    expect(fetchMock.mock.calls[0][0]).toContain("anchor-id/reviews/");
    expect(JSON.parse(fetchMock.mock.calls[0][1].body)).toEqual({ status: "accepted", note: "Transversalement vérifié" });
    expect(fetchMock.mock.calls[0][1].headers["X-CSRFToken"]).toBe("csrf");
  });

  it("reports review API errors and includes the CSRF token", async () => {
    const fetchMock = vi.fn().mockResolvedValue({ ok: false, status: 403, json: async () => ({ detail: "Forbidden" }) });
    vi.stubGlobal("fetch", fetchMock);
    await expect(api.review("123", { status: "accepted" }, "token")).rejects.toMatchObject({ status: 403 });
    expect(fetchMock.mock.calls[0][1].headers["X-CSRFToken"]).toBe("token");
    expect(JSON.parse(fetchMock.mock.calls[0][1].body)).toEqual({ status: "accepted" });
  });
});
