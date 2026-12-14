/** Group-based resource sharing hooks. */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { groups, resourceGrants } from "@/lib/api/endpoints";

export const grantKeys = {
  options: ["group-options"] as const,
  resource: (resourceType: string, resourceKey: string) =>
    ["resource-grants", resourceType, resourceKey] as const,
};

export function useGroupOptions(enabled = true) {
  return useQuery({
    queryKey: grantKeys.options,
    queryFn: groups.options,
    enabled,
  });
}

export function useResourceGrants(
  resourceType: string,
  resourceKey: string | null,
  enabled = true,
) {
  return useQuery({
    queryKey: grantKeys.resource(resourceType, resourceKey ?? ""),
    queryFn: () => resourceGrants.list(resourceType, resourceKey as string),
    enabled: Boolean(resourceKey) && enabled,
  });
}

export function useSetResourceGrants() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (input: {
      resourceType: string;
      resourceKey: string;
      groupIds: string[];
    }) => resourceGrants.set(
      input.resourceType, input.resourceKey, input.groupIds,
    ),
    onSuccess: (_data, input) => {
      void client.invalidateQueries({
        queryKey: grantKeys.resource(input.resourceType, input.resourceKey),
      });
    },
  });
}
