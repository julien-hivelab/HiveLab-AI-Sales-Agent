import { useState } from "react";
import { Building2, Compass, LayoutDashboard, Moon, Search, Sun, UsersRound } from "lucide-react";
import { Toaster } from "./components/ui/sonner";
import { Button, Input } from "./components/ui";
import { useDashboard, useProspect, useProspects, useSession } from "./hooks/useCommercial";
import { useProspectFilters } from "./hooks/useProspectFilters";
import { Dashboard } from "./pages/Dashboard";
import { ProspectDetail } from "./pages/ProspectDetail";
import { ProspectTable } from "./pages/ProspectTable";
import { Discovery } from "./pages/Discovery";
import { ApiError } from "./services/api";
import type { Prospect } from "./types/commercial";
import { OdooExport } from "./components/OdooExport";

export default function App() {
  const [page, setPage] = useState<"dashboard" | "prospects" | "discovery">("dashboard");
  const [selected, setSelected] = useState<string | null>(null);
  const [exportSelection, setExportSelection] = useState<Record<string, Prospect>>({});
  const [exportCompanies, setExportCompanies] = useState<{ id: string; name: string }[]>([]);
  const [exportOpen, setExportOpen] = useState(false);
  const [batchId, setBatchId] = useState<string | null>(() => sessionStorage.getItem("odoo-export-batch"));
  const rememberBatch = (id: string | null) => {
    setBatchId(id);
    if (id) sessionStorage.setItem("odoo-export-batch", id);
    else sessionStorage.removeItem("odoo-export-batch");
  };
  const startExport = (companies: { id: string; name: string }[]) => { setExportCompanies(companies); setExportOpen(true); };
  const [search, setSearch] = useState("");
  const [dark, setDark] = useState(() => localStorage.getItem("theme") === "dark");
  const filters = useProspectFilters(search);
  const session = useSession();
  const dashboard = useDashboard(!!session.data);
  const prospects = useProspects(filters.params, !!session.data && page === "prospects" && !selected);
  const detail = useProspect(session.data ? selected : null);
  const navigate = (next: "dashboard" | "prospects" | "discovery") => { setSelected(null); setPage(next); };
  const toggleTheme = () => {
    const next = !dark;
    setDark(next);
    document.documentElement.classList.toggle("dark", next);
    localStorage.setItem("theme", next ? "dark" : "light");
  };
  if (session.isPending) return <State>Chargement de la session…</State>;
  if (session.error) return <State><h1 className="text-xl font-semibold">Connexion requise</h1><p className="mt-2 text-sm text-muted-foreground">{session.error instanceof ApiError && session.error.status === 403 ? "Connectez-vous avec un compte autorisé à consulter les candidats et les analyses." : `Session indisponible : ${session.error.message}`}</p><a className="mt-4 inline-block text-primary underline" href="/admin/login/?next=/">Se connecter avec Django</a><Button variant="outline" className="ml-4" onClick={() => session.refetch()}>Réessayer</Button></State>;
  const canExportOdoo = session.data.can_export_odoo;
  return <div className="min-h-screen bg-background text-foreground">
    <Toaster richColors position="top-right" theme={dark ? "dark" : "light"} />
    <div className="flex min-h-screen flex-col md:flex-row">
      <aside className="flex shrink-0 flex-col border-b border-border bg-card md:w-60 md:border-b-0 md:border-r">
        <div className="flex items-center gap-3 px-6 py-6"><div className="flex h-9 w-9 items-center justify-center rounded-lg bg-primary text-primary-foreground"><Building2 size={19} /></div><div><div className="font-semibold tracking-tight">Hive Lab</div><div className="text-xs text-muted-foreground">Sales intelligence</div></div></div>
        <nav className="flex gap-1 px-3 pb-3 md:flex-col"><Nav active={page === "dashboard" && !selected} onClick={() => navigate("dashboard")} icon={<LayoutDashboard size={18} />}>Tableau de bord</Nav><Nav active={page === "prospects" || !!selected} onClick={() => navigate("prospects")} icon={<UsersRound size={18} />}>Prospects</Nav><Nav active={page === "discovery"} onClick={() => navigate("discovery")} icon={<Compass size={18} />}>Discovery</Nav></nav>
        <div className="mt-auto hidden border-t border-border p-5 text-xs text-muted-foreground md:block">Revue humaine<br /><span className="mt-1 block">Aucune action commerciale automatique</span></div>
      </aside>
      <div className="min-w-0 flex-1">
        <header className="flex h-20 items-center gap-4 border-b border-border bg-card px-5 lg:px-8"><div className="relative max-w-md flex-1"><Search className="absolute left-3 top-3 text-muted-foreground" size={16} /><Input aria-label="Rechercher un prospect" className="pl-9" placeholder="Rechercher un nom ou un numéro BCE…" value={search} onChange={(e) => { setSearch(e.target.value); filters.setPage(1); if (e.target.value) navigate("prospects"); }} /></div><div className="ml-auto flex items-center gap-3"><Button variant="ghost" aria-label="Changer le thème" onClick={toggleTheme}>{dark ? <Sun size={18} /> : <Moon size={18} />}</Button><div className="hidden text-right text-sm sm:block"><div className="font-medium">{session.data.username}</div><div className="text-xs text-muted-foreground">{session.data.can_review ? "Revue commerciale" : "Lecture seule"}</div></div></div></header>
        <main className="mx-auto max-w-[1600px] p-5 lg:p-8">
          {canExportOdoo && batchId && <Button variant="outline" className="mb-4" onClick={() => setExportOpen(true)}>Suivi export Odoo</Button>}
          {dashboard.isPending ? <Loading /> : dashboard.error ? <ErrorPanel error={dashboard.error} retry={() => dashboard.refetch()} /> : selected ? detail.isPending ? <Loading /> : detail.error ? <ErrorPanel error={detail.error} retry={() => detail.refetch()} /> : detail.data ? <ProspectDetail data={detail.data} session={session.data} onBack={() => setSelected(null)} onExport={canExportOdoo ? () => startExport([{ id: detail.data!.id, name: detail.data!.name }]) : undefined} /> : null : page === "discovery" ? <Discovery session={session.data} /> : page === "dashboard" ? <Dashboard data={dashboard.data} /> : prospects.isPending ? <Loading /> : prospects.error ? <ErrorPanel error={prospects.error} retry={() => prospects.refetch()} /> : prospects.data ? <ProspectTable data={prospects.data} dashboard={dashboard.data} filters={filters} onSelect={setSelected} selection={canExportOdoo ? exportSelection : undefined} onSelectionChange={canExportOdoo ? setExportSelection : undefined} onExport={canExportOdoo ? () => startExport(Object.values(exportSelection)) : undefined} /> : null}
        </main>
      </div>
    </div>
    {canExportOdoo && <OdooExport open={exportOpen} onOpenChange={setExportOpen} companies={exportCompanies} session={session.data} batchId={batchId} onBatchId={rememberBatch} />}
  </div>;
}

function Nav({ active, onClick, icon, children }: { active: boolean; onClick: () => void; icon: React.ReactNode; children: React.ReactNode }) { return <button onClick={onClick} className={`flex items-center gap-3 rounded-lg px-3 py-2.5 text-left text-sm font-medium ${active ? "bg-primary/10 text-primary" : "text-muted-foreground hover:bg-muted"}`}>{icon}{children}</button>; }
function State({ children }: { children: React.ReactNode }) { return <div className="grid min-h-screen place-items-center bg-background p-6 text-foreground"><div className="max-w-md rounded-xl border border-border bg-card p-8 shadow-sm">{children}</div></div>; }
function Loading() { return <p role="status" className="p-8 text-sm text-muted-foreground">Chargement des données…</p>; }
function ErrorPanel({ error, retry }: { error: Error; retry: () => void }) { return <div role="alert" className="rounded-xl border border-border bg-card p-6"><h2 className="font-semibold">Chargement impossible</h2><p className="mt-2 text-sm text-muted-foreground">{error.message}</p><Button variant="outline" className="mt-4" onClick={retry}>Réessayer</Button></div>; }
