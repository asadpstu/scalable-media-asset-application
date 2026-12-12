import { request } from "@/shared/api/client";
import type { PipelineDetail, PipelineExecution, PipelineSummary } from "@/entities";

export const pipelinesApi = {
  list: (token: string, limit = 100, status?: string, before?: string) =>
    request<PipelineExecution[]>(
      `/pipeline-executions?${new URLSearchParams({ limit: String(limit), ...(status ? { status } : {}), ...(before ? { before } : {}) })}`,
      { token },
    ),
  detail: (token: string, id: string) => request<PipelineDetail>(`/pipeline-executions/${id}`, { token }),
  cancel: (token: string, id: string) => request<PipelineExecution>(`/pipeline-executions/${id}/cancel`, { method: "POST", token }),
  retry: (token: string, id: string) => request<PipelineExecution>(`/pipeline-executions/${id}/retry`, { method: "POST", token }),
  summary: (token: string) => request<PipelineSummary>("/pipeline-statistics", { token }),
};
