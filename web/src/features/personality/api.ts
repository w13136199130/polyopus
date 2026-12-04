import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { auth } from "@/lib/api/endpoints";

export const personalityKey = ["personality"] as const;

export function usePersonality() {
  return useQuery({
    queryKey: personalityKey,
    queryFn: () => auth.getPersonality(),
  });
}

export function useSetPersonality() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (mbti: string | null) => auth.setPersonality(mbti),
    onSuccess: (data) => {
      client.setQueryData(personalityKey, data);
    },
  });
}
