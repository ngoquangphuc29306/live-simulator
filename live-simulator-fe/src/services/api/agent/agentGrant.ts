import rootApi from "../../rootApi";

export type AgentScope =
  | "live.read"
  | "live.comment"
  | "cart.write"
  | "order"
  | "voucher.claim";

export interface AgentLimits {
  maxOrderTotalVnd: number;
  maxOrdersPerDay: number;
  allowedPaymentMethods: string[];
  maxCommentsPerLivePerMinute: number;
}

export interface AuthorizeRequest {
  appId: string;
  scopes: AgentScope[];
  limits: AgentLimits;
  state: string;
}

export interface AgentGrant {
  grantId: string;
  appId: string;
  appName: string;
  scopes: AgentScope[];
  createdAt: string;
  expiresAt: string;
  revokedAt: string | null;
}

// Gateway route /agent-api nằm cùng gốc với /api, nên bỏ hậu tố /api của base URL.
const agentApiBase = `${(process.env.NEXT_PUBLIC_API_BASE_URL ?? "").replace(/\/api\/?$/, "")}/agent-api/v1`;

export const authorizeAgentConnect = async (
  body: AuthorizeRequest,
): Promise<{ redirectUrl: string }> => {
  const response = await rootApi.post(`${agentApiBase}/connect/authorize`, body);
  return response.data.data;
};

export const getAgentGrants = async (): Promise<AgentGrant[]> => {
  const response = await rootApi.get(`${agentApiBase}/connect/grants`);
  return response.data.data?.grants ?? [];
};

export const revokeAgentGrant = async (
  grantId: string,
): Promise<{ grantId: string; revokedAt: string }> => {
  const response = await rootApi.delete(
    `${agentApiBase}/connect/grants/${grantId}`,
  );
  return response.data.data;
};
