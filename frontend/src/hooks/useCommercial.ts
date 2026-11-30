import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { api } from "../services/api";
import type { ReviewInput } from "../types/commercial";

export const useSession = () => useQuery({ queryKey: ["session"], queryFn: api.session, retry: false });
export const useDashboard = (enabled: boolean) => useQuery({ queryKey: ["dashboard"], queryFn: api.dashboard, enabled });
export const useProspects = (params: URLSearchParams, enabled: boolean) =>
  useQuery({ queryKey: ["prospects", params.toString()], queryFn: () => api.prospects(params), enabled });
export const useProspect = (id: string | null) =>
  useQuery({ queryKey: ["prospect", id], queryFn: () => api.prospect(id!), enabled: !!id });

export function useReview(id: string, csrf: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (data: ReviewInput) => api.review(id, data, csrf),
    onSuccess: async () => {
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ["prospect", id] }),
        queryClient.invalidateQueries({ queryKey: ["prospects"] }),
        queryClient.invalidateQueries({ queryKey: ["dashboard"] }),
      ]);
      toast.success("Revue enregistrée");
    },
    onError: (error) => toast.error(`Enregistrement impossible : ${error.message}`),
  });
}
