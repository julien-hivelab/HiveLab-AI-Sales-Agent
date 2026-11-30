import { useState } from "react";
import { ArrowLeft, ExternalLink, FileSearch, Sparkles } from "lucide-react";
import { Badge, Button, Card, Dialog, DialogContent, DialogTrigger, Select, Tabs, TabsContent, TabsList, TabsTrigger, Textarea } from "../components/ui";
import { useReview } from "../hooks/useCommercial";
import { date, dateTime, label, safeUrl } from "../lib/display";
import type { CandidateDetail, HumanPriority, IdentityStatus, ProspectDetail as Detail, ReviewInput, ReviewStatus, Session } from "../types/commercial";
import { OdooStatus } from "../components/OdooExport";

export function ProspectDetail({ data, session, onBack, onExport }: { data: Detail; session: Session; onBack: () => void; onExport?: () => void }) {
  const website = safeUrl(data.website);
  return <section className="space-y-5">
    {data.is_simulated && <div role="status" className="rounded-lg border border-amber-500 bg-amber-50 p-4 text-sm text-amber-900">Simulation : entreprise, site et faits fictifs. Ne pas utiliser pour la prospection.</div>}
    <Button variant="ghost" onClick={onBack} className="-ml-3"><ArrowLeft size={16} />Retour aux entreprises</Button>
    <div><p className="eyebrow">FICHE ENTREPRISE</p><h1 className="mt-1 text-2xl font-semibold tracking-tight">{data.name}</h1><p className="mt-1 text-sm text-muted-foreground">BCE {data.enterprise_number || "non renseigné"} · {data.region || "Région inconnue"}</p>
      <div className="mt-3 flex flex-wrap gap-2">{data.campaigns.map((campaign) => <Badge key={campaign.id}>{label(campaign.segment)}</Badge>)}<Badge>{data.candidates.length} élément(s) source</Badge></div>
    </div>
    {onExport && <div className="flex flex-wrap items-center gap-3"><OdooStatus companyId={data.id} /><Button onClick={onExport}>Préparer l’export Odoo</Button></div>}
    <div className="rounded-lg border border-amber-300/50 bg-amber-50 p-4 text-sm text-amber-900 dark:bg-amber-950/30 dark:text-amber-200">Les extraits sont des textes observés, non des faits indépendamment vérifiés. Les suggestions IA peuvent contenir des prémisses incorrectes et exigent une revue humaine. Les évaluations et historiques restent propres à chaque campagne ou élément source.</div>
    <Card><Tabs defaultValue="company"><TabsList><TabsTrigger value="company">Entreprise</TabsTrigger><TabsTrigger value="facts">Sources observées ({data.candidates.length})</TabsTrigger><TabsTrigger value="analysis">Évaluations et IA</TabsTrigger><TabsTrigger value="review">Décisions humaines</TabsTrigger></TabsList>
      <TabsContent value="company" className="space-y-6 p-5"><div><h2 className="section-title">Identité et contexte</h2><dl className="mt-4 grid gap-5 sm:grid-cols-2 lg:grid-cols-3">
        <Info title="Nom" value={data.name} /><Info title="Numéro BCE" value={data.enterprise_number || "Non renseigné"} /><Info title="Région" value={data.region || "Non renseignée"} /><Info title="Codes NACE" value={data.nace_codes.join(", ") || "Non renseignés"} /><Info title="Statut du registre" value={data.is_active == null ? "Inconnu" : data.is_active ? "Actif" : "Inactif"} />
        <div><dt className="text-xs text-muted-foreground">Site associé</dt><dd className="mt-1 text-sm">{data.is_simulated ? data.website : website ? <a href={website} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 text-primary hover:underline">{data.website}<ExternalLink size={14} /></a> : "Non renseigné ou URL invalide"}</dd></div>
      </dl><p className="mt-5 text-xs text-muted-foreground">Fiche entreprise persistée, non vérifiée indépendamment. Les correspondances ne remplacent pas une revue humaine.</p></div>
        <div><h2 className="section-title">Campagnes évaluées</h2>{data.campaign_assessments.length ? <div className="mt-3 grid gap-3 md:grid-cols-2">{data.campaign_assessments.map((assessment, index) => <Assessment key={`${assessment.segment}-${assessment.candidate_id ?? index}`} assessment={assessment} />)}</div> : <Empty>Aucune évaluation transversale disponible.</Empty>}</div>
      </TabsContent>
      <TabsContent value="facts" className="space-y-5 p-5"><div><h2 className="section-title">Éléments d’origine</h2><p className="mt-1 text-sm text-muted-foreground">Chaque élément conserve sa source, sa campagne, son statut et sa provenance. Les éléments non appariés ne sont pas associés à cette entreprise.</p></div>
        {data.candidates.map((candidate) => <CandidateEvidence key={candidate.id} candidate={candidate} simulated={data.is_simulated} />)}
      </TabsContent>
      <TabsContent value="analysis" className="space-y-6 p-5"><div><h2 className="section-title">Hypothèses commerciales non vérifiées</h2><p className="mt-1 text-sm text-muted-foreground">Les évaluations de campagne et analyses IA sont séparées des décisions humaines.</p></div>
        {data.candidates.map((candidate) => <CandidateAnalyses key={candidate.id} candidate={candidate} solutionCatalog={data.solution_catalog} />)}
      </TabsContent>
      <TabsContent value="review" className="space-y-5 p-5"><div><h2 className="section-title">Décisions humaines par élément source</h2><p className="mt-1 text-sm text-muted-foreground">Les événements historiques ne sont ni fusionnés ni réécrits. Choisissez l’élément adapté avant de laisser une décision.</p></div>
        {data.candidates.map((candidate) => <CandidateReview key={candidate.id} candidate={candidate} session={session} website={data.website} />)}
      </TabsContent>
    </Tabs></Card>
  </section>;
}

function Info({ title, value }: { title: string; value: string }) { return <div><dt className="text-xs text-muted-foreground">{title}</dt><dd className="mt-1 text-sm font-medium">{value}</dd></div>; }
function Empty({ children }: { children: React.ReactNode }) { return <p className="rounded-lg bg-muted p-4 text-sm text-muted-foreground">{children}</p>; }

function Assessment({ assessment }: { assessment: Detail["campaign_assessments"][number] }) {
  const facts = assessment.supporting_facts ?? [];
  return <div className="rounded-lg border border-border p-4"><div className="flex flex-wrap items-center gap-2"><h3 className="font-medium">{label(assessment.segment)}</h3>{assessment.potential != null && <Badge>{typeof assessment.potential === "boolean" ? assessment.potential ? "Potentiel" : "Pas de potentiel" : label(String(assessment.potential))}</Badge>}</div>
    {assessment.reasons?.length ? <ul className="mt-2 list-disc space-y-1 pl-5 text-sm">{assessment.reasons.map((reason, index) => <li key={index}>{reason}</li>)}</ul> : null}
    {facts.length ? <div className="mt-2 space-y-2">{facts.map((item, index) => {
      const fact = item as { excerpt?: string; source_url?: string; verification_status?: string };
      return <p key={index} className="text-sm text-muted-foreground">{fact.excerpt || "Élément de preuve"} {fact.verification_status ? `· ${label(fact.verification_status)}` : ""}{fact.source_url ? <span className="block break-all text-xs">{fact.source_url}</span> : null}</p>;
    })}</div> : null}
    {assessment.candidate_id && <p className="mt-2 text-xs text-muted-foreground">Élément source : {assessment.candidate_id}</p>}
  </div>;
}

function CandidateEvidence({ candidate, simulated }: { candidate: CandidateDetail; simulated: boolean }) {
  const link = safeUrl(candidate.source_url);
  const historicalFit = candidate.provenance_metadata.fit_score;
  return <div className="rounded-lg border border-border p-4"><div className="flex flex-wrap items-center gap-2"><h3 className="font-medium">{candidate.title || candidate.source_key}</h3><Badge>{candidate.campaign ? label(candidate.campaign.segment) : "Transversal"}</Badge><Badge>{label(candidate.discovery_status)}</Badge><Badge>{label(candidate.relevance_status)}</Badge></div>
    <p className="mt-2 text-xs text-muted-foreground">Source : {candidate.source_key} · {candidate.opportunity_type || "sans type"} · {candidate.id}</p>
    {candidate.campaign && typeof historicalFit === "number" && <p className="mt-2 text-sm">Fit initial historique de cet élément : {historicalFit}/100 (pas un score transversal actuel).</p>}
    {candidate.analysis_eligibility !== "not_applicable" && <div className="mt-2"><Badge>{eligibilityLabel(candidate.analysis_eligibility)}</Badge></div>}
    {candidate.observed_facts.length ? <div className="mt-3 space-y-3">{candidate.observed_facts.map((fact, index) => <div key={`${fact.source_id}-${index}`} className="rounded-md bg-muted p-3"><div className="flex flex-wrap gap-2 text-xs text-muted-foreground"><Badge>{fact.category || fact.kind || "Extrait"}</Badge><Badge>{label(fact.verification_status)}</Badge>{fact.source_id}</div><blockquote className="mt-2 border-l-2 border-primary/40 pl-3 text-sm">« {fact.excerpt} »</blockquote>{!simulated && safeUrl(fact.source_url ?? null) && <a className="mt-2 inline-flex items-center gap-1 break-all text-xs text-primary hover:underline" href={safeUrl(fact.source_url ?? null)!} target="_blank" rel="noopener noreferrer">{fact.source_url}<ExternalLink size={12} /></a>}</div>)}</div> : candidate.observed_fact ? <blockquote className="mt-3 border-l-2 border-primary/40 pl-3 text-sm">« {candidate.observed_fact} »</blockquote> : <Empty>Aucun fait observé associé à cet élément.</Empty>}
    {candidate.fact_sources.length > 0 && <div className="mt-4"><h4 className="text-sm font-medium">Sources de contexte</h4><ul className="mt-2 space-y-2">{candidate.fact_sources.map((fact, index) => <li key={`${fact.source_id}-${index}`} className="rounded-md bg-muted/50 p-3 text-sm"><span>{fact.source_id} · {fact.excerpt}</span>{fact.verification_status && <Badge className="ml-2">{label(fact.verification_status)}</Badge>}</li>)}</ul></div>}
    <div className="mt-3 rounded-md bg-muted/50 p-3 text-xs"><span className="font-medium">Provenance :</span> {JSON.stringify(candidate.provenance_metadata)}</div>
    {!simulated && link && <a className="mt-3 inline-flex items-center gap-1 break-all text-xs text-primary hover:underline" href={link} target="_blank" rel="noopener noreferrer">{candidate.source_url}<ExternalLink size={12} /></a>}
  </div>;
}

function CandidateAnalyses({ candidate, solutionCatalog }: { candidate: CandidateDetail; solutionCatalog: Detail["solution_catalog"] }) {
  return <div className="space-y-3 rounded-lg border border-border p-4"><div><h3 className="font-medium">{candidate.title || candidate.source_key}</h3><p className="text-xs text-muted-foreground">{candidate.campaign ? label(candidate.campaign.segment) : "Évaluation transversale"} · {candidate.source_key}</p></div>
    {candidate.analysis_eligibility !== "not_applicable" && <Badge>{eligibilityLabel(candidate.analysis_eligibility)}</Badge>}
    {candidate.campaign_assessments.length > 0 && <div className="grid gap-3 md:grid-cols-2">{candidate.campaign_assessments.map((assessment, index) => <Assessment key={`${assessment.segment}-${index}`} assessment={assessment} />)}</div>}
    {candidate.analyses.map((record) => {
      const hypotheses = record.response_data.commercial_hypotheses;
      const v3 = record.schema_version === "commercial_hypotheses_v3";
      return <div key={`${record.schema_version}-${record.created_at}`} className="space-y-4 rounded-md bg-muted/50 p-4">
        <div role="note" className="rounded-lg border border-amber-500 bg-amber-100 p-4 text-sm font-medium text-amber-950 dark:bg-amber-950/50 dark:text-amber-100">Attention : cette analyse IA peut contenir des affirmations non vérifiées ou incorrectes. Une intention d’achat n’est pas établie. Vérifiez chaque assertion auprès de sa source et faites-la valider par un humain avant toute utilisation commerciale.</div>
        <div className="flex items-start gap-3"><Sparkles className="mt-1 text-primary" size={18} /><div><h4 className="font-medium">{v3 ? "Hypothèses par campagne" : "Analyse commerciale historique v2.1"}</h4><p className="text-xs text-muted-foreground">{record.model} · {date(record.created_at)} · {record.schema_version}</p></div></div>
        {v3 ? <div><h4 className="text-sm font-medium">Opportunités de campagne</h4><p className="mt-1 text-xs text-muted-foreground">Solutions suggérées, non validées. Les libellés proviennent du catalogue actuel et peuvent différer du contexte historique.</p>
          {(hypotheses?.campaign_opportunities ?? []).length ? <ul className="mt-2 space-y-3">{hypotheses!.campaign_opportunities!.map((item, index) => <li key={index} className="rounded-md border border-border p-3 text-sm"><p><strong>{label(item.campaign)}</strong> — {item.hypothesis}</p><p className="mt-2 text-xs text-muted-foreground">Références : {item.fact_ids.join(", ") || "aucune"}</p><div className="mt-2"><strong>Solutions Hive Lab suggérées :</strong> {item.solution_ids.length ? <ul className="mt-1 list-disc pl-5">{item.solution_ids.map((id) => <li key={id}>{solutionLabel(id, solutionCatalog)}</li>)}</ul> : <span> Aucune</span>}</div></li>)}</ul> : <p className="mt-1 text-sm text-muted-foreground">Aucun élément fourni.</p>}</div> : <>
          <List title="Opportunités potentielles" items={(hypotheses?.potential_opportunities ?? []).map((item) => `${item.hypothesis} (références : ${item.fact_ids.join(", ") || "aucune"})`)} />
          <List title="Applications Odoo conditionnelles" items={(hypotheses?.suggested_odoo_apps ?? []).map((item) => `${item.app} — ${item.condition} (références : ${item.fact_ids.join(", ") || "aucune"})`)} />
          {hypotheses?.commercial_priority && <p className="text-sm">Priorité IA : {label(hypotheses.commercial_priority)}</p>}
        </>}
        <List title="Questions de qualification" items={hypotheses?.qualification_questions ?? []} />
        <List title="Informations manquantes" items={hypotheses?.missing_information ?? []} />
      </div>;
    })}
    {!candidate.campaign_assessments.length && !candidate.analyses.length && <Empty>Aucune évaluation ou analyse IA disponible.</Empty>}
  </div>;
}

function List({ title, items }: { title: string; items: string[] }) { return <div><h4 className="text-sm font-medium">{title}</h4>{items.length ? <ul className="mt-1 list-disc space-y-1 pl-5 text-sm">{items.map((item, index) => <li key={index}>{item}</li>)}</ul> : <p className="mt-1 text-sm text-muted-foreground">Aucun élément fourni.</p>}</div>; }

function solutionLabel(id: string, catalog: Detail["solution_catalog"]) {
  if (catalog && Object.prototype.hasOwnProperty.call(catalog.labels, id)) {
    return catalog.labels[id];
  }
  return `${id} (identifiant non reconnu dans le catalogue actuel)`;
}

function eligibilityLabel(value: CandidateDetail["analysis_eligibility"]) {
  if (value === "eligible") return "Analyse v3 éligible";
  if (value === "no_exploitable_website_fact") return "Non éligible : aucun fait de site exploitable";
  return "Éligibilité v3 non vérifiée";
}

function CandidateReview({ candidate, session, website }: { candidate: CandidateDetail; session: Session; website: string }) {
  return <div className="space-y-3 rounded-lg border border-border p-4"><div className="flex flex-wrap items-start justify-between gap-3"><div><h3 className="font-medium">{candidate.title || candidate.source_key}</h3><p className="text-xs text-muted-foreground">{candidate.campaign ? label(candidate.campaign.segment) : "Élément transversal"} · {candidate.source_key}</p><div className="mt-2 flex flex-wrap gap-2"><Badge>Statut : {label(candidate.review.status)}</Badge><Badge>Priorité : {label(candidate.review.priority)}</Badge><Badge>Identité : {label(candidate.review.identity_status)}</Badge></div></div>
      {session.can_review && <ReviewDialog candidate={candidate} session={session} website={website} />}
    </div>
    {candidate.review_history.length ? candidate.review_history.map((event, index) => <div key={`${event.created_at}-${index}`} className="border-l-2 border-border pl-4 text-sm"><div className="font-medium">{event.reviewer} · {dateTime(event.created_at)}</div><p className="mt-1 text-muted-foreground">{label(event.status)} · priorité {label(event.priority)} · identité {label(event.identity_status)}{event.identity_url ? ` (${event.identity_url})` : ""}</p>{event.note && <p className="mt-2 whitespace-pre-wrap">{event.note}</p>}</div>) : <Empty>Aucune décision enregistrée pour cet élément source.</Empty>}
  </div>;
}

function ReviewDialog({ candidate, session, website }: { candidate: CandidateDetail; session: Session; website: string }) {
  const [open, setOpen] = useState(false);
  const [status, setStatus] = useState<ReviewStatus>(candidate.review.status);
  const [priority, setPriority] = useState<HumanPriority>(candidate.review.priority);
  const [identity, setIdentity] = useState<IdentityStatus>(candidate.review.identity_status);
  const [note, setNote] = useState("");
  const mutation = useReview(candidate.id, session.csrf_token);
  const submit = (event: React.FormEvent) => {
    event.preventDefault();
    const input: ReviewInput = {};
    if (status !== candidate.review.status) input.status = status as Exclude<ReviewStatus, "mixed">;
    if (priority !== candidate.review.priority) input.priority = priority as Exclude<HumanPriority, "mixed">;
    if (identity !== candidate.review.identity_status) input.identity_status = identity;
    if (note.trim()) input.note = note.trim();
    if (!Object.keys(input).length) return;
    mutation.mutate(input, { onSuccess: () => { setOpen(false); setNote(""); } });
  };
  return <Dialog open={open} onOpenChange={setOpen}><DialogTrigger asChild><Button><FileSearch size={16} />Revoir cet élément</Button></DialogTrigger><DialogContent title="Décision commerciale"><form onSubmit={submit} className="space-y-4">
    <p className="text-xs text-muted-foreground">Décision attachée uniquement à {candidate.id} ({candidate.source_key}).</p>
    <label className="block text-sm font-medium">Statut<Select className="mt-1 w-full" value={status} onChange={(e) => setStatus(e.target.value as ReviewStatus)}>{["pending", "accepted", "rejected", "needs_research"].map((x) => <option key={x} value={x}>{label(x)}</option>)}</Select></label>
    <label className="block text-sm font-medium">Priorité humaine<Select className="mt-1 w-full" value={priority} onChange={(e) => setPriority(e.target.value as HumanPriority)}>{["unset", "high", "medium", "low"].map((x) => <option key={x} value={x}>{label(x)}</option>)}</Select></label>
    <label className="block text-sm font-medium">Lien BCE / site<Select className="mt-1 w-full" value={identity} onChange={(e) => setIdentity(e.target.value as IdentityStatus)}>{["unverified", "confirmed", "contested"].map((x) => <option key={x} value={x}>{label(x)}</option>)}</Select></label>
    <p className="text-xs text-muted-foreground">Lien soumis à revue : {website || candidate.source_url || "aucun site"}</p>
    <label className="block text-sm font-medium">Note de revue<Textarea value={note} onChange={(e) => setNote(e.target.value)} maxLength={4000} rows={3} className="mt-1" placeholder="Contexte ou justification…" /></label>
    <Button disabled={mutation.isPending} type="submit">{mutation.isPending ? "Enregistrement…" : "Enregistrer la revue"}</Button>
  </form></DialogContent></Dialog>;
}
