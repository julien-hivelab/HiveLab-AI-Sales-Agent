import { useEffect, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Button, Input, Textarea } from "./ui";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "./ui/dialog";
import { api } from "../services/api";
import { safeUrl } from "../lib/display";
import { odooStatusLabel } from "../lib/odoo";
import type { OdooContent, OdooExportInput, OdooPreparationItem } from "../types/odoo";
import type { Session } from "../types/commercial";

type Company = { id: string; name: string };

function linkablePartner(item: OdooPreparationItem) {
  const matches = item.duplicates.filter((duplicate) => duplicate.model === "res.partner" && duplicate.exact_vat === true);
  return matches.length === 1 && matches[0].active === true ? matches[0] : undefined;
}

export function OdooExport({ open, onOpenChange, companies, session, batchId, onBatchId }: {
  open: boolean; onOpenChange: (open: boolean) => void; companies: Company[]; session: Session;
  batchId: string | null; onBatchId: (id: string | null) => void;
}) {
  const [items, setItems] = useState<OdooPreparationItem[]>([]);
  const [preparationId, setPreparationId] = useState<string | null>(null);
  const [retryTarget, setRetryTarget] = useState<{ itemId: string; company: Company } | null>(null);
  const [duplicateApproval, setDuplicateApproval] = useState<Record<string, boolean>>({});
  const [partnerApproval, setPartnerApproval] = useState<Record<string, boolean>>({});
  const [approved, setApproved] = useState(false);
  const preparationVersion = useRef(0);
  const completedPreparation = useRef<string | null>(null);
  const lastSelection = useRef<string | null>(null);
  const preparationSelection = useRef<string | null>(null);
  const selectedCompanies = retryTarget ? [retryTarget.company] : companies;
  const selectionKey = JSON.stringify(selectedCompanies.map((company) => company.id).sort());
  const queryClient = useQueryClient();
  const prepare = useMutation({
    mutationFn: ({ ids }: { ids: string[]; version: number }) => api.prepareOdoo(ids, session.csrf_token),
    onSuccess: (data, input) => {
      if (input.version === preparationVersion.current) {
        queryClient.setQueryData(["odoo-preparation", data.id], data);
        setPreparationId(data.id);
      }
    },
  });
  const preparation = useQuery({
    queryKey: ["odoo-preparation", preparationId], queryFn: () => api.odooPreparation(preparationId!), enabled: !!preparationId,
    refetchInterval: (query) => query.state.data?.status !== "completed" ? 2000 : false,
    staleTime: Infinity, refetchOnWindowFocus: false, refetchOnReconnect: false, retry: false,
  });
  const batch = useQuery({
    queryKey: ["odoo-batch", batchId], queryFn: () => api.odooBatch(batchId!), enabled: !!batchId,
    refetchInterval: (query) => ["pending", "running"].includes(query.state.data?.status ?? "") ? 2000 : false,
    retry: false,
  });
  const submit = useMutation({
    mutationFn: () => {
      const updates = exportable.map(exportInput);
      return retryTarget ? api.retryOdoo(batchId!, [retryTarget.itemId], session.csrf_token, updates) : api.exportOdoo({ items: updates }, session.csrf_token);
    },
    onSuccess: (data) => { queryClient.setQueryData(["odoo-batch", data.id], data); setRetryTarget(null); onBatchId(data.id); },
  });
  const retry = useMutation({
    mutationFn: (id: string) => api.retryOdoo(batchId!, [id], session.csrf_token),
    onSuccess: (data) => queryClient.setQueryData(["odoo-batch", data.id], data),
  });
  const existingRetry = useMutation({
    mutationFn: (item: OdooPreparationItem) => api.retryOdoo(item.existing_export!.batch_id, [item.existing_export!.id], session.csrf_token, [exportInput(item)]),
    onSuccess: (data) => { queryClient.setQueryData(["odoo-batch", data.id], data); onBatchId(data.id); },
  });
  useEffect(() => {
    if (open && (!batchId || retryTarget)) {
      setApproved(false);
      if (lastSelection.current !== selectionKey) {
        preparationVersion.current += 1;
        lastSelection.current = selectionKey;
        setItems([]); setPreparationId(null); completedPreparation.current = null; setDuplicateApproval({}); setPartnerApproval({}); prepare.reset(); submit.reset(); existingRetry.reset();
      }
    }
    // A preparation can continue while the dialog is closed, but never applies to a different selection.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, batchId, selectionKey, retryTarget]);
  useEffect(() => {
    if (preparationSelection.current === selectionKey && preparation.data?.status === "completed" && completedPreparation.current !== preparation.data.id) {
      completedPreparation.current = preparation.data.id;
      setItems(preparation.data.items);
      setApproved(false);
      setDuplicateApproval({});
      setPartnerApproval({});
    }
  }, [preparation.data, selectionKey]);
  useEffect(() => {
    if (batch.data && !["pending", "running"].includes(batch.data.status)) {
      void queryClient.invalidateQueries({ queryKey: ["odoo-company"] });
      void queryClient.invalidateQueries({ queryKey: ["prospects"] });
    }
  }, [batch.data, queryClient]);
  const complete = items.length === selectedCompanies.length && new Set(items.map((item) => item.company_id)).size === selectedCompanies.length && selectedCompanies.every((company) => items.some((item) => item.company_id === company.id));
  const eligible = items.filter((item) => item.status === "ready" && item.candidate_id && item.preview_id && item.content && !item.blockers.length && (!item.duplicates.length || duplicateApproval[item.company_id]));
  const exportable = eligible.filter((item) => retryTarget || !item.existing_export);
  const exportInput = (item: OdooPreparationItem): OdooExportInput["items"][number] => {
    const partner = linkablePartner(item);
    return {
      company_id: item.company_id, candidate_id: item.candidate_id!, preview_id: item.preview_id!, content: item.content!,
      approved: true, confirm_duplicate: !!duplicateApproval[item.company_id],
      duplicate_refs: item.duplicates.map((duplicate) => `${duplicate.model}:${duplicate.id}`),
      ...(partner && partnerApproval[item.company_id] ? { confirmed_partner_id: partner.id } : {}),
    };
  };
  const edit = (id: string, field: keyof OdooContent, value: string) => {
    setItems((previous) => previous.map((item) => item.company_id === id && item.content ? { ...item, content: { ...item.content, [field]: value } } : item));
    setApproved(false);
  };
  const openPreparation = () => { setItems([]); setPreparationId(null); preparationSelection.current = selectionKey; completedPreparation.current = null; setApproved(false); submit.reset(); existingRetry.reset(); prepare.mutate({ ids: selectedCompanies.map((company) => company.id), version: ++preparationVersion.current }); };
  const preparing = prepare.isPending || (!!preparationId && preparation.data?.status !== "completed" && !preparation.error);
  const counts = (status: string) => items.filter((item) => item.status === status).length;
  return <Dialog open={open} onOpenChange={onOpenChange}><DialogContent className="max-h-[90vh] w-[min(96vw,900px)] overflow-y-auto">
    <DialogHeader><DialogTitle>Export vers Odoo</DialogTitle><DialogDescription>Prévisualisez et validez les données avant toute création de lead.</DialogDescription></DialogHeader>
    {batchId && !retryTarget ? <>
      {batch.isPending && <p role="status">Chargement du suivi…</p>}
      {batch.error && <div role="alert" className="space-y-2"><p>Suivi indisponible : {batch.error.message}</p><p className="text-sm">Oublier ce suivi ne modifie pas le lot côté serveur. Vérifiez son état avant de créer un autre export.</p><div className="flex flex-wrap gap-2"><Button variant="outline" onClick={() => batch.refetch()}>Réessayer</Button><Button variant="outline" onClick={() => { lastSelection.current = null; onBatchId(null); }}>Oublier ce suivi</Button></div></div>}
      {batch.data && <div className="space-y-3">
        <p role="status" className="text-sm">Lot {batch.data.id} · {batch.data.status} · {batch.data.items.filter((item) => ["succeeded", "failed", "uncertain"].includes(item.status)).length}/{batch.data.items.length} traité(s)</p>
        {batch.data.items.map((item) => {
          const link = item.status === "succeeded" ? safeUrl(item.odoo_url) : undefined;
          return <div key={item.id} className="rounded-lg border border-border p-3 text-sm">
            <p className="font-medium">{companies.find((company) => company.id === item.company_id)?.name ?? item.company_id} · {odooStatusLabel(item.status)}</p>
            {item.error && <p role="alert" className="mt-1 text-destructive">{item.error}</p>}
            {link && <a className="mt-1 inline-block text-primary underline" href={link} target="_blank" rel="noopener noreferrer">Ouvrir dans Odoo</a>}
            {item.status === "queued" && !!item.error && <div className="mt-2"><Button variant="outline" disabled={retry.isPending} onClick={() => retry.mutate(item.id)}>Relancer l’envoi en attente</Button><p className="mt-1 text-xs text-muted-foreground">Cette action relance la distribution du même élément, sans autoriser une seconde création.</p></div>}
            {["failed", "uncertain", "sending"].includes(item.status) && <div className="mt-2"><Button variant="outline" disabled={retry.isPending || (item.status === "failed" && ["pending", "running"].includes(batch.data!.status))} onClick={() => retry.mutate(item.id)}>{item.status === "failed" ? "Réessayer cet élément" : "Réconcilier cet élément"}</Button>{item.status !== "failed" && <p className="mt-1 text-xs text-muted-foreground">La réconciliation vérifie le résultat sans créer de nouveau lead. Pour un envoi en cours, ne l’utilisez qu’en cas de travailleur interrompu.</p>}</div>}
            {item.status === "failed" && <Button variant="outline" className="mt-2" disabled={retry.isPending || ["pending", "running"].includes(batch.data!.status)} onClick={() => { lastSelection.current = null; setRetryTarget({ itemId: item.id, company: { id: item.company_id, name: companies.find((company) => company.id === item.company_id)?.name ?? item.company_id } }); }}>Réviser et réessayer</Button>}
          </div>;
        })}
        {retry.error && <p role="alert" className="text-sm text-destructive">Nouvelle tentative impossible : {retry.error.message}</p>}
        {!["pending", "running"].includes(batch.data.status) && <Button variant="outline" onClick={() => { lastSelection.current = null; onBatchId(null); setItems([]); }}>Nouvelle préparation</Button>}
      </div>}
    </> : <>
      {retryTarget && <Button variant="outline" onClick={() => { setRetryTarget(null); setApproved(false); }}>Retour au suivi du lot</Button>}
      <p className="text-sm text-muted-foreground">{selectedCompanies.length} entreprise(s) choisie(s). Maximum 100 par lot. Les doublons et blocages sont vérifiés avant confirmation.</p>
      <Button variant="outline" disabled={!selectedCompanies.length || selectedCompanies.length > 100 || preparing} onClick={openPreparation}>{preparing ? "Préparation…" : items.length ? "Actualiser la prévisualisation" : "Prévisualiser"}</Button>
      {selectedCompanies.length > 100 && <p role="alert" className="text-sm">Réduisez la sélection à 100 entreprises maximum.</p>}
      {prepare.error && <p role="alert" className="text-sm text-destructive">Préparation impossible : {prepare.error.message}</p>}
      {preparing && <p role="status" className="text-sm">Préparation en cours{preparation.data ? ` : ${preparation.data.items.filter((item) => !["queued", "processing"].includes(item.status)).length}/${selectedCompanies.length} traitée(s)` : "…"} ; aucun lead n’est créé à cette étape.</p>}
      {preparation.error && <div role="alert" className="text-sm">Suivi de la préparation indisponible : {preparation.error.message} <Button variant="outline" onClick={() => preparation.refetch()}>Réessayer le suivi</Button></div>}
      {preparation.data?.status === "completed" && completedPreparation.current === preparation.data.id && !complete && <p role="alert" className="text-sm">Prévisualisation incomplète : aucun export ne peut être confirmé. Actualisez-la.</p>}
      {items.length > 0 && <>
        <p className="text-sm">Prêtes à examiner : {counts("ready")} · Exportables après revue : {exportable.length} · Déjà exportées : {counts("already_exported")} · Incertaines : {counts("uncertain")} · Bloquées : {counts("blocked")} · Doublons possibles : {items.filter((item) => item.duplicates.length).length}</p>
        <p className="text-xs text-muted-foreground">Les éléments bloqués, déjà exportés, incertains ou dont les doublons ne sont pas confirmés ne seront pas envoyés. Les échecs existants se relancent individuellement dans leur lot d’origine.</p>
        {items.map((item) => <div key={item.company_id} className="space-y-3 rounded-lg border border-border p-4">
          <h3 className="font-semibold">{selectedCompanies.find((company) => company.id === item.company_id)?.name ?? item.company_id} · {item.status}</h3>
          {item.candidate_id && <p className="text-xs text-muted-foreground">Élément source à revoir : {item.candidate_id}</p>}
          {item.blockers.map((blocker, index) => <p role="alert" className="text-sm" key={index}>{blocker}</p>)}
          {item.duplicates.length > 0 && <div className="text-sm"><p>Doublons possibles : {item.duplicates.map((duplicate) => `${duplicate.name} (${duplicate.model} #${duplicate.id}${duplicate.model === "res.partner" ? duplicate.active === false ? ", archivé" : duplicate.active !== true ? ", activité inconnue" : "" : ""})`).join(", ")}</p>
            {item.status === "ready" && <label className="mt-2 flex gap-2"><input type="checkbox" checked={!!duplicateApproval[item.company_id]} onChange={(event) => { setDuplicateApproval({ ...duplicateApproval, [item.company_id]: event.target.checked }); setApproved(false); }} /> Je confirme malgré ces doublons possibles</label>}
            {item.status === "ready" && linkablePartner(item) && <><label className="mt-2 flex gap-2"><input type="checkbox" checked={!!partnerApproval[item.company_id]} onChange={(event) => { setPartnerApproval({ ...partnerApproval, [item.company_id]: event.target.checked }); setApproved(false); }} /> Lier explicitement le partenaire Odoo actif correspondant au numéro TVA : {linkablePartner(item)!.name} (#{linkablePartner(item)!.id})</label><p className="mt-1 text-xs text-muted-foreground">Une correspondance TVA ne prouve pas l’identité ; vérifiez-la avant de lier le partenaire.</p></>}
          </div>}
          {item.status === "ready" && !item.content && <p role="alert" className="text-sm">Contenu indisponible : cet élément ne peut pas être exporté.</p>}
          {item.status === "ready" && !item.preview_id && <p role="alert" className="text-sm">Brouillon de prévisualisation indisponible : cet élément ne peut pas être exporté.</p>}
          {!retryTarget && item.existing_export?.status === "failed" && <div className="text-sm"><p>Un export précédent a échoué. Confirmez la revue ci-dessous pour le relancer dans son lot d’origine.</p><Button variant="outline" className="mt-2" disabled={!approved || !complete || !eligible.includes(item) || submit.isPending || existingRetry.isPending || !!existingRetry.error || preparing} onClick={() => existingRetry.mutate(item)}>Relancer cet échec dans son lot</Button></div>}
          {item.content && <>
            {item.status !== "ready" && <p className="text-sm">Ce brouillon est visible à titre de prévisualisation uniquement : cet élément ne sera pas exporté tant que le blocage subsiste. Les modifications locales ne sont pas enregistrées.</p>}
            <p className="text-sm">Lead : {item.content.name} · Contact : {item.content.contact_name || "—"} · Téléphone : {item.content.phone || "—"} · Site : {item.content.website || "—"}</p>
            {item.sections && <details className="rounded-md bg-muted p-3 text-sm"><summary className="cursor-pointer font-medium">Sources et hypothèses incluses dans Odoo (lecture seule)</summary>
              <p className="mt-2 text-xs">Ces éléments seront reconstruits depuis les preuves conservées lors de l’export. Vérifiez-les avant confirmation.</p>
              <h4 className="mt-3 font-medium">Sources</h4>
              {item.sections.facts.map((fact, index) => <p key={index} className="mt-1 break-words">{fact.source_id} · {fact.verification_status} · {fact.excerpt}{fact.source_url && ` · ${fact.source_url}`}</p>)}
              <h4 className="mt-3 font-medium">Hypothèses à vérifier</h4>
              {item.sections.hypotheses.map((hypothesis, index) => <p key={index} className="mt-1">{hypothesis.campaign} : {hypothesis.hypothesis} [{hypothesis.fact_ids.join(", ")}]</p>)}
              <h4 className="mt-3 font-medium">Questions</h4>
              {item.sections.questions.map((question, index) => <p key={index} className="mt-1">{question}</p>)}
              <h4 className="mt-3 font-medium">Informations manquantes</h4>
              {item.sections.missing_information.map((info, index) => <p key={index} className="mt-1">{info}</p>)}
            </details>}
            <label className="block text-sm">Résumé commercial<Textarea className="mt-1" rows={4} value={item.content.description} onChange={(event) => edit(item.company_id, "description", event.target.value)} /></label>
            <label className="block text-sm">Adresse e-mail<Input className="mt-1 w-full" type="email" value={item.content.email_from} onChange={(event) => edit(item.company_id, "email_from", event.target.value)} /></label>
            <label className="block text-sm">Objet de l’e-mail<Input className="mt-1 w-full" value={item.content.email_subject} onChange={(event) => edit(item.company_id, "email_subject", event.target.value)} /></label>
            <label className="block text-sm">Texte de l’e-mail<Textarea className="mt-1" rows={4} value={item.content.email_body} onChange={(event) => edit(item.company_id, "email_body", event.target.value)} /></label>
          </>}
        </div>)}
        <label className="flex items-start gap-2 text-sm"><input type="checkbox" checked={approved} onChange={(event) => setApproved(event.target.checked)} /> J’ai relu les informations et autorise explicitement l’export ou la nouvelle tentative des éléments confirmés.</label>
        <Button disabled={!approved || !complete || !exportable.length || submit.isPending || existingRetry.isPending || !!submit.error || !!existingRetry.error || preparing} onClick={() => submit.mutate()}>{submit.isPending ? "Envoi…" : retryTarget ? "Confirmer la nouvelle tentative" : "Confirmer l’export Odoo"}</Button>
        {submit.error && <p role="alert" className="text-sm text-destructive">Résultat de l’envoi inconnu : {submit.error.message}. Vérifiez les statuts Odoo avant toute nouvelle tentative, puis actualisez la prévisualisation.</p>}
        {existingRetry.error && <p role="alert" className="text-sm text-destructive">Résultat de la nouvelle tentative inconnu : {existingRetry.error.message}. Vérifiez les statuts Odoo avant toute nouvelle tentative, puis actualisez la prévisualisation.</p>}
      </>}
    </>}
  </DialogContent></Dialog>;
}

export function OdooStatus({ companyId }: { companyId: string }) {
  const status = useQuery({ queryKey: ["odoo-company", companyId], queryFn: () => api.odooCompany(companyId), retry: false });
  const link = status.data?.status === "succeeded" ? safeUrl(status.data.odoo_url) : undefined;
  if (status.isPending) return <p role="status" className="text-sm">Statut Odoo : chargement…</p>;
  if (status.error) return <p role="alert" className="text-sm">Statut Odoo indisponible : {status.error.message}</p>;
  return <p className="text-sm">Statut Odoo : {odooStatusLabel(status.data.status)}{link && <> · <a className="text-primary underline" href={link} target="_blank" rel="noopener noreferrer">Ouvrir dans Odoo</a></>}</p>;
}
