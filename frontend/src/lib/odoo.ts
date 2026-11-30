const statusLabels: Record<string, string> = {
  queued: "En attente",
  sending: "En cours",
  succeeded: "Transféré",
  failed: "Échec",
  uncertain: "Résultat incertain",
  not_exported: "Non transféré",
};

export function odooStatusLabel(status: string) {
  return statusLabels[status] ?? status;
}
