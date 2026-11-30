import { flexRender, getCoreRowModel, useReactTable, type ColumnDef, type SortingState } from "@tanstack/react-table";
import { ArrowDownUp, ChevronLeft, ChevronRight } from "lucide-react";
import { Badge, Button, Card, Select, Table } from "../components/ui";
import { date, label, safeUrl } from "../lib/display";
import { odooStatusLabel } from "../lib/odoo";
import type { Dashboard, Page, Prospect } from "../types/commercial";

const columns: ColumnDef<Prospect>[] = [
  {
    id: "name",
    header: "Entreprise",
    accessorKey: "name",
    cell: ({ row }) => <span className="font-semibold">{row.original.name} {row.original.is_simulated && <Badge>Simulation</Badge>}</span>,
  },
  { id: "enterprise_number", header: "BCE", accessorKey: "enterprise_number" },
  { id: "region", header: "Région", accessorKey: "region" },
  {
    id: "campaign_count",
    header: "Campagnes associées ou évaluées",
    accessorKey: "campaign_count",
    cell: ({ row }) => row.original.campaigns.length
      ? row.original.campaigns.map((campaign) => label(campaign.segment)).join(", ")
      : "Aucune campagne indiquée",
  },
  { id: "candidate_count", header: "Éléments", accessorKey: "candidate_count" },
  { id: "historical_fit_score", header: "Fit initial historique¹", accessorKey: "historical_fit_score", cell: ({ getValue }) => getValue<number | null>() == null ? "—" : `${getValue<number>()}/100` },
  { id: "analysis_count", header: "Analyses enregistrées", accessorKey: "analysis_count" },
  { id: "latest_analysis_at", header: "Dernière analyse", accessorKey: "latest_analysis_at", cell: ({ getValue }) => date(getValue<string | null>()) },
  { id: "human_status", header: "Revue (résumé)", accessorKey: "human_status", cell: ({ getValue }) => <Badge>{label(getValue<string>())}</Badge> },
  { id: "odoo_export", header: "Export Odoo", enableSorting: false, cell: ({ row }) => {
    const exported = row.original.odoo_export;
    if (!exported) return <span className="text-muted-foreground">—</span>;
    const link = exported.status === "succeeded" ? safeUrl(exported.odoo_url) : undefined;
    return <span><Badge>{odooStatusLabel(exported.status)}</Badge>{link && <> · <a className="text-primary hover:underline" href={link} target="_blank" rel="noopener noreferrer" aria-label={`Ouvrir ${row.original.name} dans Odoo`}>Ouvrir dans Odoo</a></>}</span>;
  } },
];

interface Filters {
  sector: string; setSector: (v: string) => void; region: string; setRegion: (v: string) => void;
  status: string; setStatus: (v: string) => void; priority: string; setPriority: (v: string) => void;
  page: number; setPage: (v: number) => void; sorting: SortingState; setSorting: React.Dispatch<React.SetStateAction<SortingState>>;
}

export function ProspectTable({ data, dashboard, filters, onSelect, selection, onSelectionChange, onExport }: {
  data: Page<Prospect>; dashboard: Dashboard; filters: Filters; onSelect: (id: string) => void;
  selection?: Record<string, Prospect>; onSelectionChange?: (selection: Record<string, Prospect>) => void; onExport?: () => void;
}) {
  const selectedCount = Object.keys(selection ?? {}).length;
  const pageSelected = data.results.length > 0 && data.results.every((prospect) => !!selection?.[prospect.id]);
  const togglePage = () => {
    const next = { ...selection };
    for (const prospect of data.results) {
      if (pageSelected) delete next[prospect.id];
      else next[prospect.id] = prospect;
    }
    onSelectionChange?.(next);
  };
  const table = useReactTable({
    data: data.results,
    columns,
    getCoreRowModel: getCoreRowModel(),
    manualSorting: true,
    manualPagination: true,
    state: { sorting: filters.sorting },
    onSortingChange: (updater) => { filters.setSorting(updater); filters.setPage(1); },
  });
  const change = (setter: (value: string) => void) => (event: React.ChangeEvent<HTMLSelectElement>) => { setter(event.target.value); filters.setPage(1); };
  return <section className="space-y-5">
    <div><p className="eyebrow">PIPELINE COMMERCIAL</p><h1 className="mt-1 text-2xl font-semibold tracking-tight">Entreprises</h1><p className="mt-1 text-sm text-muted-foreground">Une fiche par entreprise ; une campagne évaluée ne signifie pas une opportunité confirmée. Les analyses enregistrées comptent les analyses v2.1 et v3 achevées des éléments conservés. ¹Fit initial affiché uniquement pour un seul candidat historique, jamais comme score transversal actuel.</p></div>
    <Card>
      {onSelectionChange && <div className="flex flex-wrap items-center gap-3 border-b border-border p-4 text-sm">
        <label className="flex items-center gap-2"><input type="checkbox" checked={pageSelected} disabled={!data.results.length} onChange={togglePage} /> Sélectionner la page</label>
        <span>{selectedCount} entreprise(s) sélectionnée(s), toutes pages confondues</span>
        <Button variant="outline" disabled={!selectedCount} onClick={() => onSelectionChange({})}>Effacer la sélection</Button>
        {onExport && <Button disabled={!selectedCount} onClick={onExport}>Préparer l’export Odoo</Button>}
      </div>}
      <div className="flex flex-wrap gap-2 border-b border-border p-4">
        <Select aria-label="Campagne" value={filters.sector} onChange={change(filters.setSector)}><option value="">Toutes les campagnes</option>{dashboard.sectors.map((x) => <option key={x.campaign__segment} value={x.campaign__segment}>{label(x.campaign__segment)}</option>)}</Select>
        <Select aria-label="Région" value={filters.region} onChange={change(filters.setRegion)}><option value="">Toutes les régions</option>{dashboard.regions.filter((x) => x.region).map((x) => <option key={x.region}>{x.region}</option>)}</Select>
        <Select aria-label="Statut" value={filters.status} onChange={change(filters.setStatus)}><option value="">Tous les statuts</option>{["pending", "accepted", "rejected", "needs_research", "mixed"].map((x) => <option key={x} value={x}>{label(x)}</option>)}</Select>
        <Select aria-label="Priorité humaine" value={filters.priority} onChange={change(filters.setPriority)}><option value="">Toutes les priorités humaines</option>{["unset", "high", "medium", "low", "mixed"].map((x) => <option key={x} value={x}>{label(x)}</option>)}</Select>
      </div>
      <div className="overflow-x-auto"><Table><thead className="bg-muted/50 text-xs uppercase text-muted-foreground">{table.getHeaderGroups().map((group) => <tr key={group.id}>{onSelectionChange && <th className="px-4 py-3">Sélection</th>}{group.headers.map((header) => <th className="whitespace-nowrap px-4 py-3 font-medium" key={header.id}>{header.column.getCanSort() ? <button className="inline-flex items-center gap-1" onClick={header.column.getToggleSortingHandler()}>{flexRender(header.column.columnDef.header, header.getContext())}<ArrowDownUp size={12} /></button> : flexRender(header.column.columnDef.header, header.getContext())}</th>)}</tr>)}</thead>
      <tbody>{table.getRowModel().rows.map((row) => <tr key={row.id} className="border-t border-border hover:bg-muted/50">{onSelectionChange && <td className="px-4 py-4"><input type="checkbox" aria-label={`Sélectionner ${row.original.name}`} checked={!!selection?.[row.original.id]} onChange={(event) => {
        const next = { ...selection };
        if (event.target.checked) next[row.original.id] = row.original;
        else delete next[row.original.id];
        onSelectionChange(next);
      }} /></td>}{row.getVisibleCells().map((cell) => <td key={cell.id} className="whitespace-nowrap px-4 py-4">{cell.column.id === "name" ? <button className="text-left text-primary hover:underline" onClick={() => onSelect(row.original.id)}>{flexRender(cell.column.columnDef.cell, cell.getContext())}</button> : flexRender(cell.column.columnDef.cell, cell.getContext())}</td>)}</tr>)}</tbody></Table>
      {!data.results.length && <p className="p-8 text-center text-sm text-muted-foreground">Aucune entreprise pour ces filtres.</p>}</div>
      <div className="flex items-center justify-between border-t border-border p-4 text-sm text-muted-foreground"><span>{data.count} entreprise(s) · page {filters.page}</span><div className="flex gap-2"><Button variant="outline" aria-label="Page précédente" disabled={!data.previous} onClick={() => filters.setPage(filters.page - 1)}><ChevronLeft size={16} /></Button><Button variant="outline" aria-label="Page suivante" disabled={!data.next} onClick={() => filters.setPage(filters.page + 1)}><ChevronRight size={16} /></Button></div></div>
    </Card>
  </section>;
}
