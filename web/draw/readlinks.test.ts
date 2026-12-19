import { describe, expect, it } from "vitest";
import { dayText, EXPIRY_MAX_DAYS, expiryTime } from "./readlinks";

describe("expiry of a new read link", () => {
  const now = new Date(2026, 5, 10, 14, 30);

  it("has none until it is revoked", () => {
    expect(expiryTime("never", "", now)).toBeNull();
  });

  it("counts days from now", () => {
    expect(expiryTime("1", "", now)).toBe(new Date(now.getTime() + 86_400_000).toISOString());
    expect(expiryTime("30", "", now)).toBe(new Date(now.getTime() + 30 * 86_400_000).toISOString());
  });

  it("ends a chosen day at its end in the time zone of the browser", () => {
    expect(expiryTime("date", "2026-06-12", now)).toBe(new Date(2026, 5, 12, 23, 59, 59, 999).toISOString());
    expect(expiryTime("date", "2026-06-10", now)).toBe(new Date(2026, 5, 10, 23, 59, 59, 999).toISOString());
  });

  it("refuses a missing, past, impossible, or too distant day", () => {
    expect(expiryTime("date", "", now)).toBeUndefined();
    expect(expiryTime("date", "2026-06-09", now)).toBeUndefined();
    expect(expiryTime("date", "2026-02-30", now)).toBeUndefined();
    const last = new Date(2026, 5, 10 + EXPIRY_MAX_DAYS);
    expect(expiryTime("date", dayText(last), now)).toBe(new Date(2026, 5, 10 + EXPIRY_MAX_DAYS, 23, 59, 59, 999).toISOString());
    expect(expiryTime("date", dayText(new Date(2026, 5, 11 + EXPIRY_MAX_DAYS)), now)).toBeUndefined();
  });

  it("writes a day as the date input takes it", () => {
    expect(dayText(new Date(2027, 0, 5))).toBe("2027-01-05");
  });
});
