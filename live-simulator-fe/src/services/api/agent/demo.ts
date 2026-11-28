import rootApi from "../../rootApi";

export interface DemoKit {
  seller: { username: string; password: string; shopId: string };
  buyer: { username: string; password: string };
}

export const createDemoKit = async (): Promise<DemoKit> => {
  const response = await rootApi.post("demo/kit");
  return response.data.data;
};

export const createSampleCatalog = async (): Promise<void> => {
  await rootApi.post("demo/sample-catalog");
};
