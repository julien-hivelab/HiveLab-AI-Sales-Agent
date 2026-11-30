const labels: Record<string, string> = {
  pending: "À revoir", accepted: "Accepté", rejected: "Rejeté", needs_research: "À approfondir",
  unreviewed: "Non revu", relevant: "Pertinent", not_relevant: "Non pertinent", needs_review: "À revoir",
  high: "Haute", medium: "Moyenne", low: "Basse", unknown: "Inconnue", unset: "Non définie",
  unverified: "Non vérifié", confirmed: "Confirmé par un humain", contested: "Contesté",
  retail: "Retail", industry: "Industrie", odoo: "Odoo",
  mixed: "Plusieurs",
  to_examine: "À examiner", sector_lead: "Piste sectorielle",
  sufficient: "Suffisante", insufficient: "Insuffisante", ambiguous: "Ambiguë",
  observed: "Observée", not_observed: "Non observée",
  completed: "Terminée", failed: "Échouée", not_eligible: "Non admissible",
  qualified_fit: "Fit qualifié", qualified_opportunity: "Opportunité qualifiée",
  insufficient_evidence: "Preuves insuffisantes",
};
export const label = (value: string | null | undefined) => value ? (labels[value] || value) : "—";
export const date = (value: string | null | undefined) => value ? new Date(value).toLocaleDateString("fr-BE") : "—";
export const dateTime = (value: string | null | undefined) => value ? new Date(value).toLocaleString("fr-BE") : "—";
export function safeUrl(value: string | null): string | undefined {
  if (!value) return undefined;
  try {
    const url = new URL(value);
    return url.protocol === "https:" || url.protocol === "http:" ? url.href : undefined;
  } catch {
    return undefined;
  }
}
