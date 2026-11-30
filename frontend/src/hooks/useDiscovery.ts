import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { api } from "../services/api";
import type { DiscoveryInput } from "../types/discovery";

export function useDiscovery(page: number) {
  return useQuery({
    queryKey: ["discovery", page],
    queryFn: () => api.discovery(page),
    refetchInterval: (query) => query.state.data?.runs.some(
      (run) => run.workflow_type === "discovery_control" && ["pending", "running"].includes(run.status)
    ) ? 3000 : 15000,
  });
}

export function useLaunchDiscovery(csrf: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (data: DiscoveryInput) => api.launchDiscovery(data, csrf),
    onSuccess: async () => {
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ["discovery"] }),
        queryClient.invalidateQueries({ queryKey: ["prospects"] }),
      ]);
      toast.success("Découverte mise en file");
    },
    onError: (error) => toast.error(`Lancement impossible : ${error.message}`),
  });
}
