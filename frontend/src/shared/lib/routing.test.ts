import { formatRoute, parseRoute } from "./routing";

describe("hash routes", () => {
  it("round-trips deep links", () => {
    const route = { page: "lineage" as const, id: "3a27545c-6982-44bc-9e78-e988da556fe4" };
    expect(parseRoute(formatRoute(route))).toEqual(route);
  });

  it("falls back to the overview for unknown pages", () => {
    expect(parseRoute("#/nope")).toEqual({ page: "overview" });
    expect(parseRoute("")).toEqual({ page: "overview" });
  });
});
