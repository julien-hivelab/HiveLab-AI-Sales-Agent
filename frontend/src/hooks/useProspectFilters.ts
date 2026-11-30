import { useMemo, useState } from "react";
import type { SortingState } from "@tanstack/react-table";

export function useProspectFilters(search: string) {
  const [sector, setSector] = useState("");
  const [region, setRegion] = useState("");
  const [status, setStatus] = useState("");
  const [priority, setPriority] = useState("");
  const [page, setPage] = useState(1);
  const [sorting, setSorting] = useState<SortingState>([]);
  const params = useMemo(() => {
    const result = new URLSearchParams({ page: String(page) });
    if (search) result.set("search", search);
    if (sector) result.set("sector", sector);
    if (region) result.set("region", region);
    if (status) result.set("status", status);
    if (priority) result.set("priority", priority);
    if (sorting[0]) result.set("ordering", `${sorting[0].desc ? "-" : ""}${sorting[0].id}`);
    return result;
  }, [page, priority, region, search, sector, sorting, status]);
  return { sector, setSector, region, setRegion, status, setStatus, priority, setPriority, page, setPage, sorting, setSorting, params };
}
