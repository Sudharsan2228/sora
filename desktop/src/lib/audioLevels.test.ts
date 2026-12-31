import { describe, expect, it } from "vitest";

import { normalizeLevels } from "./audioLevels";

describe("normalizeLevels", () => {
  it("collapses frequency bins into normalised bar heights", () => {
    expect(normalizeLevels([0, 0, 255, 255, 128, 0], 3)).toEqual([0, 1, 64 / 255]);
  });

  it("returns zeros for silent input and a fixed number of bars for bad counts", () => {
    expect(normalizeLevels([], 4)).toEqual([0, 0, 0, 0]);
    expect(normalizeLevels([10, 20], 0)).toEqual([]);
    expect(normalizeLevels([10, 20], 5)).toHaveLength(5);
  });

  it("never returns values outside 0..1", () => {
    for (const value of normalizeLevels([0, 64, 300, 255, 12, 99, 200], 7)) {
      expect(value).toBeGreaterThanOrEqual(0);
      expect(value).toBeLessThanOrEqual(1);
    }
  });
});
