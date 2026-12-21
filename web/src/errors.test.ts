// The message for an error answer of the API: the one of the quota policy of the server if it gives one (`message`
// next to the code), otherwise the text of the code in the current language.
import { afterEach, describe, expect, it } from "vitest";
import { ApiError } from "./api";
import { DEFAULT_LANGUAGE, dictionaries, errorMessage, errorText, policyMessage, setLanguage } from "./i18n";

afterEach(() => setLanguage(DEFAULT_LANGUAGE));

const PLAN = "This plan allows ten requests a minute.";

describe("The message of the quota policy", () => {
  it("is shown instead of the text of the code, in any language of the interface", () => {
    for (const language of ["en", "de"] as const) {
      setLanguage(language);
      expect(errorText("rate_limited", { code: "rate_limited", retryAfter: 30, message: PLAN })).toBe(PLAN);
      expect(errorText("image_too_large", { message: PLAN })).toBe(PLAN);
      expect(errorText(undefined, { message: PLAN })).toBe(PLAN);
    }
  });

  it("names a wait of a minute or more in whole minutes, rounded up", () => {
    setLanguage("en");
    expect(errorText("rate_limited", { code: "rate_limited", retryAfter: 885 })).toBe("Too many attempts. Please try again in 15 minutes.");
    expect(errorText("rate_limited", { code: "rate_limited", retryAfter: 60 })).toBe("Too many attempts. Please try again in 1 minute.");
    expect(errorText("rate_limited", { code: "rate_limited", retryAfter: 59 })).toBe("Too many attempts. Please try again in 59 seconds.");
    setLanguage("de");
    expect(errorText("rate_limited", { code: "rate_limited", retryAfter: 896 })).toBe(dictionaries.de["error.rate_limitedMinutes"].replace("{minutes}", "15"));
  });

  it("is missing without one: the translated text of the code", () => {
    setLanguage("en");
    expect(errorText("rate_limited", { code: "rate_limited", retryAfter: 30 })).toBe(
      dictionaries.en["error.rate_limited"].replace("{seconds}", "30"),
    );
    setLanguage("de");
    expect(errorText("rate_limited", { code: "rate_limited", retryAfter: 30 })).toBe(
      dictionaries.de["error.rate_limited"].replace("{seconds}", "30"),
    );
    expect(errorText("made_up", {})).toBe(dictionaries.de["error.unknown"]);
  });

  it("counts only as a text with content", () => {
    for (const message of ["", "   ", 42, null, ["x"], { text: PLAN }]) {
      expect(policyMessage({ message })).toBeNull();
      expect(errorText("rate_limited", { retryAfter: 5, message })).toBe(
        dictionaries.en["error.rate_limited"].replace("{seconds}", "5"),
      );
    }
    expect(policyMessage({})).toBeNull();
    expect(policyMessage({ message: PLAN })).toBe(PLAN);
  });
});

describe("The message for a failed request", () => {
  it("takes the details of an error answer, with the message of the policy", () => {
    expect(errorMessage(new ApiError(429, "rate_limited", { code: "rate_limited", retryAfter: 9, message: PLAN }))).toBe(PLAN);
    expect(errorMessage(new ApiError(429, "rate_limited", { code: "rate_limited", retryAfter: 9 }))).toBe(
      dictionaries.en["error.rate_limited"].replace("{seconds}", "9"),
    );
  });

  it("is the general one for anything else", () => {
    expect(errorMessage(new TypeError("Failed to fetch"))).toBe(dictionaries.en["error.unknown"]);
    expect(errorMessage(undefined)).toBe(dictionaries.en["error.unknown"]);
  });
});

describe("A password with another authentication than the password", () => {
  it("is refused with a text of its own in both languages", () => {
    const refused = new ApiError(409, "password_sign_in_disabled", { code: "password_sign_in_disabled" });
    setLanguage("en");
    expect(errorMessage(refused)).toBe(dictionaries.en["error.password_sign_in_disabled"]);
    setLanguage("de");
    expect(errorMessage(refused)).toBe(dictionaries.de["error.password_sign_in_disabled"]);
    expect(dictionaries.de["error.password_sign_in_disabled"]).not.toBe(dictionaries.en["error.password_sign_in_disabled"]);
    expect(errorMessage(refused)).not.toBe(dictionaries.de["error.unknown"]);
  });
});

describe("A request with a body above the limit of the server", () => {
  it("is refused with a text of its own in both languages", () => {
    const refused = new ApiError(413, "body_too_large", { code: "body_too_large", limit: 65536 });
    setLanguage("en");
    expect(errorMessage(refused)).toBe(dictionaries.en["error.body_too_large"]);
    setLanguage("de");
    expect(errorMessage(refused)).toBe(dictionaries.de["error.body_too_large"]);
    expect(dictionaries.de["error.body_too_large"]).not.toBe(dictionaries.en["error.body_too_large"]);
    expect(errorMessage(refused)).not.toBe(dictionaries.de["error.unknown"]);
  });
});
