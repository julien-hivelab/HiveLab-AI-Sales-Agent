import { useState } from "react";
import { Play, RefreshCw } from "lucide-react";
import { Badge, Button, Card, Input, Select, Table } from "../components/ui";
import { useDiscovery, useLaunchDiscovery } from "../hooks/useDiscovery";
import { dateTime, label } from "../lib/display";
import type { DiscoveryInput } from "../types/discovery";
import type { Session } from "../types/commercial";

const steps: Record<string, string> = {
  queued: "En attente", selection: "Sélection BCE", bce_import: "Import BCE", website_enrichment: "Collecte web",
  qualification: "Qualification", analysis: "Analyse IA", completed: "Terminée",
};
const statuses: Record<string, string> = {
  pending: "En attente", running: "En cours", completed: "Terminée", failed: "Échec",
};

export function Discovery({ session }: { session: Session }) {
  const [page, setPage] = useState(1);
  const query = useDiscovery(page);
  const launch = useLaunchDiscovery(session.csrf_token);
  const [campaigns, setCampaigns] = useState(["retail", "odoo", "industry"]);
  const [regions, setRegions] = useState(["wallonia", "brussels"]);
  const [limit, setLimit] = useState(10);
  const [mode, setMode] = useState<DiscoveryInput["mode"]>("simulated");
  const [selectionProfile, setSelectionProfile] = useState<DiscoveryInput["selection_profile"]>("all");
  const [authorize, setAuthorize] = useState(false);
  const enabledCampaigns = campaigns.filter((segment) => query.data?.campaigns.some((campaign) => campaign.segment === segment));
  const toggle = (values: string[], set: (next: string[]) => void, value: string) =>
    set(values.includes(value) ? values.filter((x) => x !== value) : [...values, value]);
  const submit = (event: React.FormEvent) => {
    event.preventDefault();
    if (!enabledCampaigns.length || !regions.length || (mode === "real" && !authorize)) return;
    launch.mutate({ campaigns: enabledCampaigns, regions, limit, mode, selection_profile: selectionProfile }, { onSuccess: () => { setAuthorize(false); setPage(1); } });
  };
  if (query.isPending) return <p role="status">Chargement des découvertes…</p>;
  if (query.error) return <div role="alert" className="space-y-3"><p>Chargement impossible : {query.error.message}</p><Button variant="outline" onClick={() => query.refetch()}>Réessayer</Button></div>;
  return <section className="space-y-5">
    <div><p className="eyebrow">PIPELINE COMMERCIAL</p><h1 className="mt-1 text-2xl font-semibold">Discovery</h1><p className="mt-1 text-sm text-muted-foreground">Lancez une découverte et suivez son traitement en arrière-plan.</p></div>
    <Card className="p-5">
      <form className="space-y-5" onSubmit={submit}>
        <div className="grid gap-5 lg:grid-cols-3">
          <fieldset><legend className="mb-2 text-sm font-semibold">Campagnes</legend><div className="space-y-2">{query.data.campaigns.map((campaign) => <label key={campaign.segment} className="flex items-center gap-2 text-sm"><input type="checkbox" checked={campaigns.includes(campaign.segment)} onChange={() => toggle(campaigns, setCampaigns, campaign.segment)} />{campaign.name}</label>)}</div></fieldset>
          <fieldset><legend className="mb-2 text-sm font-semibold">Régions</legend><div className="space-y-2">{[["wallonia", "Wallonie"], ["brussels", "Bruxelles"]].map(([value, name]) => <label key={value} className="flex items-center gap-2 text-sm"><input type="checkbox" checked={regions.includes(value)} onChange={() => toggle(regions, setRegions, value)} />{name}</label>)}</div></fieldset>
          <div className="space-y-3"><label className="block text-sm font-semibold">Nombre maximal d’entreprises<Input className="mt-1" type="number" min={1} max={100} required value={limit} onChange={(event) => setLimit(event.target.valueAsNumber)} /></label><label className="block text-sm font-semibold">Mode<Select className="mt-1 w-full" value={mode} onChange={(event) => { setMode(event.target.value === "real" ? "real" : "simulated"); setAuthorize(false); }}><option value="simulated">Simulation — aucune collecte réelle</option><option value="real">Réel — collecte des sites</option></Select></label></div>
        </div>
        <label className="block text-sm font-semibold">Sélection BCE<Select className="mt-1 w-full" value={selectionProfile} onChange={(event) => setSelectionProfile(event.target.value === "pilot_100" ? "pilot_100" : "all")}><option value="all">Tous les secteurs</option><option value="pilot_100">Pilote 100 : 35 retail / 35 wholesale / 30 industry</option></Select></label>
        {selectionProfile === "pilot_100" && limit !== 100 && <p className="text-sm text-destructive">Le profil pilote nécessite 100 entreprises.</p>}
        <p className="text-sm text-muted-foreground">Chaque entreprise sélectionnée est évaluée pour toutes les campagnes cochées.</p>
        {mode === "simulated" ? <p className="rounded-lg bg-muted p-3 text-sm">La simulation utilise uniquement des entreprises, sites et analyses fictifs. Ils sont identifiés comme tels et exclus des statistiques réelles.</p> : <div className="space-y-2 rounded-lg border border-amber-400 bg-amber-50 p-3 text-sm text-amber-900"><p>Prototype local : les pages publiques seront consultées et Ollama local sera utilisé. Les approbations des droits BCE et des conditions des sites ne sont pas établies. Limites : trois pages par entreprise et 600 requêtes HTTP pour le profil.</p><label className="flex gap-2"><input type="checkbox" checked={authorize} onChange={(event) => setAuthorize(event.target.checked)} />J’autorise le lancement réel de ce prototype.</label></div>}
        {!session.can_review && <p className="text-sm text-muted-foreground">Votre compte est en lecture seule.</p>}
        <Button type="submit" disabled={!session.can_review || launch.isPending || !enabledCampaigns.length || !regions.length || !Number.isInteger(limit) || limit < 1 || limit > 100 || (selectionProfile === "pilot_100" && limit !== 100) || (mode === "real" && !authorize)}><Play size={16} />{launch.isPending ? "Mise en file…" : "Lancer la découverte"}</Button>
      </form>
    </Card>
    <Card><div className="flex items-center justify-between border-b border-border p-5"><div><h2 className="section-title">Exécutions</h2><p className="text-sm text-muted-foreground">{query.data.count} exécution(s) · actualisation automatique</p></div><Button variant="outline" onClick={() => query.refetch()} aria-label="Actualiser"><RefreshCw size={16} /></Button></div>
      <div className="overflow-x-auto"><Table><thead><tr className="text-left text-xs uppercase text-muted-foreground">{["Lancement", "Campagnes", "Mode", "Statut", "Étape", "Entreprises", "Candidats", "Analyses IA", "Durée", "Erreurs"].map((heading) => <th key={heading} className="whitespace-nowrap px-4 py-3">{heading}</th>)}</tr></thead><tbody>
        {query.data.runs.map((run) => <tr key={run.id} className="border-t border-border align-top text-sm"><td className="whitespace-nowrap px-4 py-3">{dateTime(run.created_at)}<div className="text-xs text-muted-foreground">{run.workflow_type}</div></td><td className="px-4 py-3">{run.campaigns.map(label).join(", ") || "—"}</td><td className="px-4 py-3"><Badge>{run.mode === "simulated" ? "Simulation" : run.mode === "real" ? "Réel" : "Historique"}</Badge></td><td className="px-4 py-3">{statuses[run.status] || run.status}</td><td className="px-4 py-3">{steps[run.current_step] || run.current_step || "—"}</td><td className="whitespace-nowrap px-4 py-3">{run.processed ?? "—"} / {run.selected ?? "—"}</td><td className="px-4 py-3">{run.candidates ?? "—"}</td><td className="px-4 py-3">{run.analyses ?? "—"}</td><td className="whitespace-nowrap px-4 py-3">{run.duration_seconds}s</td><td className="min-w-48 px-4 py-3 text-destructive">{run.error || (run.warnings.length ? run.warnings.join("; ") : "—")}</td></tr>)}
      </tbody></Table>{!query.data.runs.length && <p className="p-5 text-sm text-muted-foreground">Aucune exécution.</p>}</div><div className="flex items-center justify-between border-t border-border p-4 text-sm text-muted-foreground"><span>Page {page}</span><div className="flex gap-2"><Button variant="outline" disabled={!query.data.previous} onClick={() => setPage(query.data.previous!)}>Précédente</Button><Button variant="outline" disabled={!query.data.next} onClick={() => setPage(query.data.next!)}>Suivante</Button></div></div>
    </Card>
    {query.data.experiment && <Card>
      <div className="border-b border-border p-5"><h2 className="section-title">{query.data.experiment.label}</h2><p className="text-sm text-muted-foreground">Comparaison automatique sur données existantes, sans nouvelle collecte. Les résultats et hypothèses ne constituent pas une validation commerciale humaine. Recherchez le nom dans Prospects pour ouvrir une fiche disponible.</p></div>
      <div className="overflow-x-auto"><Table><thead><tr className="text-left text-xs uppercase text-muted-foreground">{["Entreprise", "BCE", "Ancienne qualification", "Odoo", "Retail", "Industry", "Informations", "Intention", "Analyse IA", "Hypothèses"].map((heading) => <th key={heading} className="whitespace-nowrap px-4 py-3">{heading}</th>)}</tr></thead><tbody>
        {query.data.experiment.rows.map((row) => <tr key={`${row.name}-${row.enterprise_number}`} className="border-t border-border align-top text-sm"><td className="whitespace-nowrap px-4 py-3">{row.name}{!row.candidate_id && <div className="text-xs text-muted-foreground">Pas de fiche admissible</div>}</td><td className="px-4 py-3">{row.enterprise_number}</td><td className="px-4 py-3">{label(row.previous_status)}</td>{["odoo", "retail", "industry"].map((campaign) => <td key={campaign} className="px-4 py-3">{label(row.campaigns[campaign] || "non évaluée")}</td>)}<td className="px-4 py-3">{label(row.evidence_quality)}</td><td className="px-4 py-3">{label(row.intent_status)}</td><td className="px-4 py-3">{label(row.analysis_status)}</td><td className="px-4 py-3">{row.opportunities}</td></tr>)}
      </tbody></Table></div>
    </Card>}
  </section>;
}
