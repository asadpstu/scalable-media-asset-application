import { describe, expect, it } from "vitest";
import { coerceMetadataValue, parseSearch } from "./metadata";

describe("parseSearch", () => {
  it("separates metadata filters from free text", () => {
    expect(parseSearch("robot:arm-01 grasp")).toEqual({ text: "grasp", metadata: { robot: "arm-01" } });
  });
  it("supports quoted values and typed values", () => {
    expect(parseSearch('task:"pick and place" fps:30 labeled:true')).toEqual({
      text: "",
      metadata: { task: "pick and place", fps: 30, labeled: true },
    });
  });
  it("leaves plain text alone", () => {
    expect(parseSearch("  front camera ")).toEqual({ text: "front camera", metadata: {} });
  });
});

describe("coerceMetadataValue", () => {
  it("keeps long digit strings as text", () => {
    expect(coerceMetadataValue("12345678901234567")).toBe("12345678901234567");
  });
});
