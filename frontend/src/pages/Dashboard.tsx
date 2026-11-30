import { Building2, CircleCheck, CircleX, Clock3, UsersRound } from "lucide-react";
import { Card } from "../components/ui";
import { label } from "../lib/display";
import type { Dashboard as DashboardData } from "../types/commercial";

export function Dashboard({ data }: { data: DashboardData }) {
  const count = (status: string) => data.statuses.find((item) => item.human_status === status)?.count ?? 0;
  const stats = [
    { title: "Entreprises persistées", value: data.companies, icon: Building2 },
    { title: "Entreprises avec éléments", value: data.candidates, icon: UsersRound },
    { title: "À revoir", value: count("pending"), icon: Clock3 },
    { title: "Acceptés", value: count("accepted"), icon: CircleCheck },
    { title: "Rejetés", value: count("rejected"), icon: CircleX },
  ];
  return <section className="space-y-5">
    <div><p className="eyebrow">VUE D’ENSEMBLE</p><h1 className="mt-1 text-2xl font-semibold tracking-tight">Tableau de bord</h1><p className="mt-1 text-sm text-muted-foreground">Vos données persistées, prêtes pour une revue humaine.</p></div>
    <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-5">{stats.map(({ title, value, icon: Icon }) => <Card key={title} className="p-5">
      <div className="flex items-center justify-between"><span className="text-sm text-muted-foreground">{title}</span><Icon className="text-primary" size={18} /></div>
      <div className="mt-4 text-3xl font-semibold">{value}</div>
    </Card>)}</div>
    <div className="grid gap-4 md:grid-cols-2">
      <Breakdown title="Campagnes associées ou évaluées" subtitle="Une entreprise peut apparaître dans plusieurs campagnes ; aucune opportunité n’est confirmée." items={data.sectors.map((x) => [label(x.campaign__segment), x.count])} />
      <Breakdown title="Répartition par région" subtitle="Entreprises uniques par région" items={data.regions.map((x) => [x.region || "Non renseignée", x.count])} />
    </div>
  </section>;
}

function Breakdown({ title, subtitle, items }: { title: string; subtitle: string; items: [string, number][] }) {
  const total = items.reduce((sum, [, count]) => sum + count, 0);
  return <Card className="p-5"><h2 className="font-semibold">{title}</h2><p className="mt-1 text-xs text-muted-foreground">{subtitle}</p>
    <div className="mt-5 space-y-4">{items.length ? items.map(([name, count]) => <div key={name}>
      <div className="mb-1.5 flex justify-between text-sm"><span>{name}</span><span className="font-medium">{count}</span></div>
      <div className="h-1.5 rounded-full bg-muted"><div className="h-full rounded-full bg-primary" style={{ width: `${total ? count / total * 100 : 0}%` }} /></div>
    </div>) : <p className="text-sm text-muted-foreground">Aucune donnée disponible.</p>}</div>
  </Card>;
}
