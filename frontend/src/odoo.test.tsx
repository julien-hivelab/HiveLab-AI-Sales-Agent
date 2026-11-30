import { useState } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { OdooExport, OdooStatus } from "./components/OdooExport";
import { ProspectTable } from "./pages/ProspectTable";
import type { Prospect, Session } from "./types/commercial";

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });
const session: Session = { username: "staff", can_review: true, can_export_odoo: true, csrf_token: "token" };
const client = () => new QueryClient({ defaultOptions: { queries: { retry: false } } });
const content = { name: "Lead", description: "Résumé", contact_name: "", email_from: "a@example.test", phone: "", website: "", email_subject: "Objet", email_body: "Brouillon" };
const companies = [{ id: "one", name: "Une" }, { id: "two", name: "Deux" }, { id: "three", name: "Trois" }];

function ExportHarness() {
  const [batchId, setBatchId] = useState<string | null>(null);
  return <OdooExport open onOpenChange={() => {}} companies={companies} session={session} batchId={batchId} onBatchId={setBatchId} />;
}

describe("export Odoo", () => {
  it("previews, edits and explicitly approves only eligible companies, then retries one failure", async () => {
    const fetchMock = vi.fn().mockImplementation((url: string, init?: RequestInit) => {
      if (url.endsWith("/prepare/")) return Promise.resolve({ ok: true, json: async () => ({ id: "prep", status: "completed", items: [
        { company_id: "one", candidate_id: "c1", preview_id: "preview", status: "ready", blockers: [], duplicates: [{ id: 42, name: "Doublon", model: "res.partner", exact_vat: true, active: true }, { id: 42, name: "Lead", model: "crm.lead" }], content, sections: { facts: [{ source_id: "source:1", verification_status: "unverified", excerpt: "Extrait", source_url: "https://example.test" }], hypotheses: [{ campaign: "retail", hypothesis: "Hypothèse", fact_ids: ["source:1"] }], questions: ["Question"], missing_information: ["Manquant"] } },
        { company_id: "two", candidate_id: null, status: "blocked", blockers: ["Identité absente"], duplicates: [], content: null },
        { company_id: "three", candidate_id: "c3", status: "already_exported", blockers: [], duplicates: [], content: null },
      ] }) });
      if (url.endsWith("/retry/")) return Promise.resolve({ ok: true, json: async () => ({ id: "batch", status: "pending", items: [{ id: "item", company_id: "one", candidate_id: "c1", status: "queued", error: "", odoo_id: null, odoo_url: null }] }) });
      if (url.endsWith("/batches/") && init?.method === "POST") return Promise.resolve({ ok: true, json: async () => ({ id: "batch", status: "attention", items: [{ id: "item", company_id: "one", candidate_id: "c1", status: "failed", error: "Échec", odoo_id: null, odoo_url: null }] }) });
      return Promise.resolve({ ok: true, json: async () => ({ id: "batch", status: "attention", items: [{ id: "item", company_id: "one", candidate_id: "c1", status: "failed", error: "Échec", odoo_id: null, odoo_url: null }] }) });
    });
    vi.stubGlobal("fetch", fetchMock);
    render(<QueryClientProvider client={client()}><ExportHarness /></QueryClientProvider>);
    fireEvent.click(screen.getByRole("button", { name: "Prévisualiser" }));
    await screen.findByText(/Identité absente/);
    expect(screen.getByText(/Doublon \(res.partner #42\)/)).toBeTruthy();
    fireEvent.click(screen.getByText(/Sources et hypothèses incluses/));
    expect(screen.getByText(/source:1 · unverified · Extrait/)).toBeTruthy();
    expect(screen.getByText(/Déjà exportées : 1/)).toBeTruthy();
    expect(JSON.parse(fetchMock.mock.calls[0][1].body)).toEqual({ company_ids: ["one", "two", "three"] });
    expect(screen.getByRole("button", { name: "Confirmer l’export Odoo" }).hasAttribute("disabled")).toBe(true);
    fireEvent.click(screen.getByLabelText(/J’ai relu/));
    expect(screen.getByRole("button", { name: "Confirmer l’export Odoo" }).hasAttribute("disabled")).toBe(true);
    expect((screen.getByLabelText(/Lier explicitement le partenaire/) as HTMLInputElement).checked).toBe(false);
    fireEvent.click(screen.getByLabelText(/Lier explicitement le partenaire/));
    expect(screen.getByRole("button", { name: "Confirmer l’export Odoo" }).hasAttribute("disabled")).toBe(true);
    fireEvent.click(screen.getByLabelText(/Je confirme malgré/));
    fireEvent.change(screen.getByLabelText("Résumé commercial"), { target: { value: "Résumé revu" } });
    fireEvent.change(screen.getByLabelText("Texte de l’e-mail"), { target: { value: "Brouillon revu" } });
    expect(screen.getByRole("button", { name: "Confirmer l’export Odoo" }).hasAttribute("disabled")).toBe(true);
    fireEvent.click(screen.getByLabelText(/J’ai relu/));
    fireEvent.click(screen.getByRole("button", { name: "Confirmer l’export Odoo" }));
    await screen.findAllByText(/Échec/);
    const post = fetchMock.mock.calls.find(([url, init]) => url.endsWith("/batches/") && init?.method === "POST")![1];
    expect(post.headers["X-CSRFToken"]).toBe("token");
    expect(JSON.parse(post.body)).toEqual({ items: [{ company_id: "one", candidate_id: "c1", preview_id: "preview", content: { ...content, description: "Résumé revu", email_body: "Brouillon revu" }, approved: true, confirm_duplicate: true, duplicate_refs: ["res.partner:42", "crm.lead:42"], confirmed_partner_id: 42 }] });
    fireEvent.click(screen.getByRole("button", { name: "Réessayer cet élément" }));
    await waitFor(() => expect(fetchMock.mock.calls.some(([url]) => url.endsWith("/retry/"))).toBe(true));
    const retry = fetchMock.mock.calls.find(([url]) => url.endsWith("/retry/"))![1];
    expect(JSON.parse(retry.body)).toEqual({ item_ids: ["item"] });
  });

  it("rejects incomplete previews and never submits them", async () => {
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, json: async () => ({ id: "prep", status: "completed", items: [
      { company_id: "one", candidate_id: "c1", preview_id: "preview", status: "ready", blockers: [], duplicates: [], content },
    ] }) });
    vi.stubGlobal("fetch", fetchMock);
    render(<QueryClientProvider client={client()}><ExportHarness /></QueryClientProvider>);
    fireEvent.click(screen.getByRole("button", { name: "Prévisualiser" }));
    await screen.findByText(/Prévisualisation incomplète/);
    fireEvent.click(screen.getByLabelText(/J’ai relu/));
    expect(screen.getByRole("button", { name: "Confirmer l’export Odoo" }).hasAttribute("disabled")).toBe(true);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("never links a partner without opt-in or offers a choice between multiple exact matches", async () => {
    const fetchMock = vi.fn().mockImplementation((url: string) => {
      if (url.endsWith("/prepare/")) return Promise.resolve({ ok: true, json: async () => ({
        id: "prep", status: "completed", items: companies.map((company, index) => ({
          company_id: company.id, candidate_id: company.id, preview_id: `preview-${index}`, status: index === 2 ? "blocked" : "ready",
          blockers: index === 2 ? ["Bloqué"] : [], content, duplicates: index === 0
            ? [{ id: 8, name: "Unique", model: "res.partner", exact_vat: true, active: true }]
            : [{ id: 9, name: "Premier", model: "res.partner", exact_vat: true, active: true }, { id: 10, name: "Second", model: "res.partner", exact_vat: true, active: false }],
        })),
      }) });
      return Promise.resolve({ ok: true, json: async () => ({ id: "batch", status: "completed", items: [] }) });
    });

    vi.stubGlobal("fetch", fetchMock);
    render(<QueryClientProvider client={client()}><ExportHarness /></QueryClientProvider>);
    fireEvent.click(screen.getByRole("button", { name: "Prévisualiser" }));
    await screen.findByText(/Unique \(res.partner/);
    expect(screen.getAllByLabelText(/Lier explicitement le partenaire/)).toHaveLength(1);
    const first = screen.getByText("Une · ready").parentElement!;
    fireEvent.click(within(first).getByLabelText(/Je confirme malgré/));
    fireEvent.click(screen.getByLabelText(/J’ai relu/));
    fireEvent.click(screen.getByRole("button", { name: "Confirmer l’export Odoo" }));
    await waitFor(() => expect(fetchMock.mock.calls.some(([url]) => url.endsWith("/batches/"))).toBe(true));
    const [, init] = fetchMock.mock.calls.find(([url]) => url.endsWith("/batches/"))!;
    const payload = JSON.parse(init.body);
    expect(payload.items).toHaveLength(1);
    expect(payload.items[0].company_id).toBe("one");
    expect(payload.items[0]).not.toHaveProperty("confirmed_partner_id");
  });

  it("does not offer linking for archived or unknown-activity partners", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: true, json: async () => ({
      id: "prep", status: "completed", items: companies.map((company, index) => ({
        company_id: company.id, candidate_id: company.id, preview_id: `preview-${index}`, status: "ready", blockers: [], content,
        duplicates: [{ id: index + 1, name: company.name, model: "res.partner", exact_vat: true, active: index === 0 ? false : null }],
      })),
    }) }));
    render(<QueryClientProvider client={client()}><ExportHarness /></QueryClientProvider>);
    fireEvent.click(screen.getByRole("button", { name: "Prévisualiser" }));
    expect(await screen.findByText(/res.partner #1, archivé/)).toBeTruthy();
    expect(screen.queryByLabelText(/Lier explicitement le partenaire/)).toBeNull();
  });

  it("shows a blocked draft without permitting export", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: true, json: async () => ({ id: "prep", status: "completed", items: companies.map((company) => ({
      company_id: company.id, candidate_id: company.id, preview_id: "preview", status: "blocked", blockers: ["Revue acceptée requise"], duplicates: [], content,
    })) }) }));
    render(<QueryClientProvider client={client()}><ExportHarness /></QueryClientProvider>);
    fireEvent.click(screen.getByRole("button", { name: "Prévisualiser" }));
    expect(await screen.findAllByText("Revue acceptée requise")).toHaveLength(3);
    expect(screen.getAllByLabelText("Résumé commercial")).toHaveLength(3);
    fireEvent.click(screen.getByLabelText(/J’ai relu/));
    expect(screen.getByRole("button", { name: "Confirmer l’export Odoo" }).hasAttribute("disabled")).toBe(true);
  });

  it("shows a safe company Odoo link", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: true, json: async () => ({ company_id: "one", status: "succeeded", odoo_id: 7, odoo_url: "https://odoo.example.test/web#id=7" }) }));
    render(<QueryClientProvider client={client()}><OdooStatus companyId="one" /></QueryClientProvider>);
    expect((await screen.findByRole("link", { name: "Ouvrir dans Odoo" })).getAttribute("href")).toBe("https://odoo.example.test/web#id=7");
  });

  it("polls a running batch until a result is available", async () => {
    let calls = 0;
    vi.stubGlobal("fetch", vi.fn().mockImplementation(() => {
      calls += 1;
      return Promise.resolve({ ok: true, json: async () => ({
        id: "batch", status: calls === 1 ? "running" : "completed",
        items: [{ id: "item", company_id: "one", candidate_id: "c1", status: calls === 1 ? "sending" : "succeeded", error: "", odoo_id: calls === 1 ? null : 7, odoo_url: calls === 1 ? null : "https://odoo.example.test/web#id=7" }],
      }) });
    }));
    const queryClient = client();
    const invalidations = vi.spyOn(queryClient, "invalidateQueries");
    render(<QueryClientProvider client={queryClient}><OdooExport open onOpenChange={() => {}} companies={companies} session={session} batchId="batch" onBatchId={() => {}} /></QueryClientProvider>);
    expect(await screen.findByText(/En cours/)).toBeTruthy();
    expect(await screen.findByRole("link", { name: "Ouvrir dans Odoo" }, { timeout: 5000 })).toBeTruthy();
    expect(calls).toBeGreaterThanOrEqual(2);
    await waitFor(() => expect(invalidations).toHaveBeenCalledWith({ queryKey: ["prospects"] }));
  });

  it("allows reconciliation of a stuck sending item without creating another lead", async () => {
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, json: async () => ({
      id: "batch", status: "running",
      items: [{ id: "item", company_id: "one", candidate_id: "c1", status: "sending", error: "", odoo_id: null, odoo_url: null }],
    }) });
    vi.stubGlobal("fetch", fetchMock);
    render(<QueryClientProvider client={client()}><OdooExport open onOpenChange={() => {}} companies={companies} session={session} batchId="batch" onBatchId={() => {}} /></QueryClientProvider>);
    fireEvent.click(await screen.findByRole("button", { name: "Réconcilier cet élément" }));
    await waitFor(() => expect(fetchMock.mock.calls.some(([url]) => url.endsWith("/retry/"))).toBe(true));
    const [url, init] = fetchMock.mock.calls.find(([path]) => path.endsWith("/retry/"))!;
    expect(url).toBe("/api/odoo/batches/batch/retry/");
    expect(JSON.parse(init.body)).toEqual({ item_ids: ["item"] });
  });

  it("shows a queued dispatch error and permits an explicit retry of that item", async () => {
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, json: async () => ({
      id: "batch", status: "pending",
      items: [{ id: "item", company_id: "one", candidate_id: "c1", status: "queued", error: "Distribution impossible", odoo_id: null, odoo_url: null }],
    }) });
    vi.stubGlobal("fetch", fetchMock);
    render(<QueryClientProvider client={client()}><OdooExport open onOpenChange={() => {}} companies={companies} session={session} batchId="batch" onBatchId={() => {}} /></QueryClientProvider>);
    expect(await screen.findByText("Distribution impossible")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Relancer l’envoi en attente" }));
    await waitFor(() => expect(fetchMock.mock.calls.some(([url]) => url.endsWith("/retry/"))).toBe(true));
    const [, init] = fetchMock.mock.calls.find(([url]) => url.endsWith("/retry/"))!;
    expect(JSON.parse(init.body)).toEqual({ item_ids: ["item"] });
  });

  it("re-prepares one failed item and sends reviewed changes and duplicate approval with its retry", async () => {
    const fetchMock = vi.fn().mockImplementation((url: string) => {
      if (url.endsWith("/prepare/")) return Promise.resolve({ ok: true, json: async () => ({
        id: "prep", status: "completed", items: [{ company_id: "one", candidate_id: "c1", preview_id: "new-preview", status: "ready", blockers: [], duplicates: [{ id: 8, name: "Nouveau doublon", model: "crm.lead" }, { id: 12, name: "Partenaire", model: "res.partner", exact_vat: true, active: true }], content }],
      }) });
      return Promise.resolve({ ok: true, json: async () => ({ id: "batch", status: "attention", items: [{ id: "item", company_id: "one", candidate_id: "c1", status: "failed", error: "Doublon modifié", odoo_id: null, odoo_url: null }] }) });
    });

    vi.stubGlobal("fetch", fetchMock);
    render(<QueryClientProvider client={client()}><OdooExport open onOpenChange={() => {}} companies={companies} session={session} batchId="batch" onBatchId={() => {}} /></QueryClientProvider>);
    fireEvent.click(await screen.findByRole("button", { name: "Réviser et réessayer" }));
    fireEvent.click(screen.getByRole("button", { name: "Prévisualiser" }));
    await screen.findByText(/Nouveau doublon/);
    fireEvent.change(screen.getByLabelText("Résumé commercial"), { target: { value: "Résumé corrigé" } });
    fireEvent.change(screen.getByLabelText("Texte de l’e-mail"), { target: { value: "E-mail corrigé" } });
    fireEvent.click(screen.getByLabelText(/Je confirme malgré/));
    fireEvent.click(screen.getByLabelText(/Lier explicitement le partenaire/));
    expect(screen.getByRole("button", { name: "Confirmer la nouvelle tentative" }).hasAttribute("disabled")).toBe(true);
    fireEvent.click(screen.getByLabelText(/J’ai relu/));
    fireEvent.click(screen.getByRole("button", { name: "Confirmer la nouvelle tentative" }));
    await waitFor(() => expect(fetchMock.mock.calls.some(([url]) => url.endsWith("/retry/"))).toBe(true));
    const [, init] = fetchMock.mock.calls.find(([url]) => url.endsWith("/retry/"))!;
    expect(JSON.parse(init.body)).toEqual({ item_ids: ["item"], updates: [{
      company_id: "one", candidate_id: "c1", preview_id: "new-preview", content: { ...content, description: "Résumé corrigé", email_body: "E-mail corrigé" },
      approved: true, confirm_duplicate: true, duplicate_refs: ["crm.lead:8", "res.partner:12"], confirmed_partner_id: 12,
    }] });
    expect(init.headers["X-CSRFToken"]).toBe("token");
    expect(fetchMock.mock.calls.some(([url, options]) => url.endsWith("/batches/") && options?.method === "POST")).toBe(false);
  });

  it("routes an existing failed company to its original batch after a fresh preview", async () => {
    const fetchMock = vi.fn().mockImplementation((url: string) => {
      if (url.endsWith("/prepare/")) return Promise.resolve({ ok: true, json: async () => ({
        id: "prep", status: "completed", items: companies.map((company, index) => ({
          company_id: company.id, candidate_id: company.id, preview_id: `preview-${index}`, status: "ready", blockers: [], duplicates: [], content,
          existing_export: index === 0 ? { id: "old-item", batch_id: "old-batch", status: "failed" } : null,
        })),
      }) });
      return Promise.resolve({ ok: true, json: async () => ({ id: "old-batch", status: "pending", items: [] }) });
    });
    vi.stubGlobal("fetch", fetchMock);
    render(<QueryClientProvider client={client()}><ExportHarness /></QueryClientProvider>);
    fireEvent.click(screen.getByRole("button", { name: "Prévisualiser" }));
    await screen.findByText(/Un export précédent a échoué/);
    expect(screen.getByText(/Exportables après revue : 2/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Relancer cet échec dans son lot" }).hasAttribute("disabled")).toBe(true);
    fireEvent.click(screen.getByLabelText(/J’ai relu/));
    fireEvent.click(screen.getByRole("button", { name: "Relancer cet échec dans son lot" }));
    await waitFor(() => expect(fetchMock.mock.calls.some(([url]) => url.endsWith("/retry/"))).toBe(true));
    const [url, init] = fetchMock.mock.calls.find(([path]) => path.endsWith("/retry/"))!;
    expect(url).toBe("/api/odoo/batches/old-batch/retry/");
    expect(JSON.parse(init.body)).toEqual({ item_ids: ["old-item"], updates: [{
      company_id: "one", candidate_id: "one", preview_id: "preview-0", content, approved: true, confirm_duplicate: false, duplicate_refs: [],
    }] });
    expect(fetchMock.mock.calls.some(([path, options]) => path.endsWith("/batches/") && options?.method === "POST")).toBe(false);
  });

  it("waits for asynchronous preparation before allowing approval", async () => {
    const fetchMock = vi.fn().mockImplementation((url: string) => Promise.resolve({ ok: true, json: async () => ({
      id: "prep", status: url.endsWith("/prepare/") ? "pending" : "completed",
      items: companies.map((company) => ({ company_id: company.id, candidate_id: company.id, preview_id: "preview", status: url.endsWith("/prepare/") ? "queued" : "ready", blockers: [], duplicates: [], content })),
    }) }));
    vi.stubGlobal("fetch", fetchMock);
    const queryClient = client();
    const dialog = (open: boolean) => <QueryClientProvider client={queryClient}><OdooExport open={open} onOpenChange={() => {}} companies={companies} session={session} batchId={null} onBatchId={() => {}} /></QueryClientProvider>;
    const { rerender } = render(dialog(true));
    fireEvent.click(screen.getByRole("button", { name: "Prévisualiser" }));
    expect(await screen.findByText(/Préparation en cours/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Confirmer l’export Odoo" })).toBeNull();
    rerender(dialog(false));
    rerender(dialog(true));
    expect(await screen.findAllByLabelText("Résumé commercial", {}, { timeout: 5000 })).toHaveLength(3);
    expect(fetchMock.mock.calls.some(([url]) => url.endsWith("/preparations/prep/"))).toBe(true);
    expect(fetchMock.mock.calls.filter(([url]) => url.endsWith("/prepare/"))).toHaveLength(1);
  });

  it("allows 100 companies and blocks larger preparations", async () => {
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, json: async () => ({ id: "prep", status: "pending", items: [] }) });
    vi.stubGlobal("fetch", fetchMock);
    const queryClient = client();
    const chosen = Array.from({ length: 101 }, (_, index) => ({ id: `company-${index}`, name: `Company ${index}` }));
    const dialog = (entries: typeof chosen) => <QueryClientProvider client={queryClient}><OdooExport open onOpenChange={() => {}} companies={entries} session={session} batchId={null} onBatchId={() => {}} /></QueryClientProvider>;
    const { rerender } = render(dialog(chosen));
    expect(screen.getByRole("button", { name: "Prévisualiser" }).hasAttribute("disabled")).toBe(true);
    expect(screen.getByRole("alert").textContent).toContain("100");
    rerender(dialog(chosen.slice(0, 100)));
    fireEvent.click(screen.getByRole("button", { name: "Prévisualiser" }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
    expect(JSON.parse(fetchMock.mock.calls[0][1].body).company_ids).toHaveLength(100);
  });

  it("does not claim a failed submission was not launched or allow a blind repeat", async () => {
    vi.stubGlobal("fetch", vi.fn().mockImplementation((url: string) => url.endsWith("/prepare/")
      ? Promise.resolve({ ok: true, json: async () => ({ id: "prep", status: "completed", items: companies.map((company) => ({ company_id: company.id, candidate_id: company.id, preview_id: "preview", status: "ready", blockers: [], duplicates: [], content })) }) })
      : Promise.reject(new Error("Réseau indisponible"))));
    render(<QueryClientProvider client={client()}><ExportHarness /></QueryClientProvider>);
    fireEvent.click(screen.getByRole("button", { name: "Prévisualiser" }));
    await screen.findAllByLabelText("Résumé commercial");
    fireEvent.click(screen.getByLabelText(/J’ai relu/));
    fireEvent.click(screen.getByRole("button", { name: "Confirmer l’export Odoo" }));
    expect(await screen.findByText(/Résultat de l’envoi inconnu/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Confirmer l’export Odoo" }).hasAttribute("disabled")).toBe(true);
  });
});

function prospect(id: string): Prospect {
  return { id, name: id, enterprise_number: null, region: "", is_simulated: false, candidate_count: 1, candidate_ids: [id], campaign_count: 0, campaigns: [], campaign_assessments: [], human_status: "pending", human_priority: "unset", analysis_count: 0, latest_analysis_at: null, historical_fit_score: null };
}

it("keeps the selection across pages and selects or clears only the current page", () => {
  function TableHarness() {
    const [page, setPage] = useState(1);
    const [selection, setSelection] = useState<Record<string, Prospect>>({});
    const noop = () => {};
    return <ProspectTable data={{ count: 2, next: page === 1 ? "next" : null, previous: page === 2 ? "prev" : null, results: [prospect(page === 1 ? "Un" : "Deux")] }}
      dashboard={{ companies: 2, candidates: 2, statuses: [], regions: [], sectors: [] }}
      filters={{ sector: "", setSector: noop, region: "", setRegion: noop, status: "", setStatus: noop, priority: "", setPriority: noop, page, setPage, sorting: [], setSorting: noop }}
      onSelect={noop} selection={selection} onSelectionChange={setSelection} />;
  }
  render(<TableHarness />);
  fireEvent.click(screen.getByLabelText("Sélectionner la page"));
  fireEvent.click(screen.getByLabelText("Page suivante"));
  expect(screen.getByText(/1 entreprise\(s\) sélectionnée/)).toBeTruthy();
  fireEvent.click(screen.getByLabelText("Sélectionner la page"));
  expect(screen.getByText(/2 entreprise\(s\) sélectionnée/)).toBeTruthy();
  fireEvent.click(screen.getByLabelText("Sélectionner la page"));
  fireEvent.click(screen.getByLabelText("Page précédente"));
  expect((screen.getByLabelText("Sélectionner Un") as HTMLInputElement).checked).toBe(true);
  expect(screen.getByText(/1 entreprise\(s\) sélectionnée/)).toBeTruthy();
});

it("renders supplied export statuses and only safe transferred links without extra requests", () => {
  const fetchMock = vi.fn();
  vi.stubGlobal("fetch", fetchMock);
  const noop = () => {};
  const results: Prospect[] = [
    { ...prospect("Transférée"), odoo_export: { status: "succeeded", odoo_id: 7, odoo_url: "https://odoo.example.test/web#id=7" } },
    { ...prospect("Lien dangereux"), odoo_export: { status: "succeeded", odoo_id: 8, odoo_url: "javascript:alert(1)" } },
    { ...prospect("Échouée"), odoo_export: { status: "failed", odoo_id: 9, odoo_url: "https://odoo.example.test/web#id=9" } },
    { ...prospect("Sans statut"), odoo_export: null },
  ];
  render(<ProspectTable data={{ count: 4, next: null, previous: null, results }}
    dashboard={{ companies: 4, candidates: 4, statuses: [], regions: [], sectors: [] }}
    filters={{ sector: "", setSector: noop, region: "", setRegion: noop, status: "", setStatus: noop, priority: "", setPriority: noop, page: 1, setPage: noop, sorting: [], setSorting: noop }}
    onSelect={noop} />);
  const transferred = screen.getByText("Transférée").closest("tr")!;
  expect(within(transferred).getByText("Transféré")).toBeTruthy();
  expect(within(transferred).getByRole("link").getAttribute("href")).toBe("https://odoo.example.test/web#id=7");
  expect(within(screen.getByText("Lien dangereux").closest("tr")!).queryByRole("link")).toBeNull();
  const failed = screen.getByText("Échouée").closest("tr")!;
  expect(within(failed).getByText("Échec")).toBeTruthy();
  expect(within(failed).queryByRole("link")).toBeNull();
  expect(fetchMock).not.toHaveBeenCalled();
});
