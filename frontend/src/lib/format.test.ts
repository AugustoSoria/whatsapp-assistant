import { describe, expect, it } from "vitest";
import { clinicDayKey, formatRelative, formatTime, parseBold } from "./format";

describe("parseBold", () => {
  it("splits bold and plain text", () => {
    expect(parseBold("A *cleaning* costs *$110*.")).toEqual([
      { text: "A ", bold: false },
      { text: "cleaning", bold: true },
      { text: " costs ", bold: false },
      { text: "$110", bold: true },
      { text: ".", bold: false },
    ]);
  });

  it("leaves lone asterisks and line breaks alone", () => {
    expect(parseBold("5 * 3\n*not\nbold*")).toEqual([{ text: "5 * 3\n*not\nbold*", bold: false }]);
  });

  it("keeps markup as plain text, never as HTML", () => {
    expect(parseBold("<img src=x onerror=alert(1)>")).toEqual([{ text: "<img src=x onerror=alert(1)>", bold: false }]);
  });
});

describe("dates in the clinic's time zone", () => {
  it("shows Austin time whatever the visitor's zone", () => {
    // 2027-03-16 14:30 UTC is 9:30 AM in Austin (daylight saving time started on March 14).
    expect(formatTime("2027-03-16T14:30:00Z")).toBe("9:30 AM");
    // 03:00 UTC is still the previous evening in Austin.
    expect(clinicDayKey("2027-01-12T03:00:00Z")).toBe("2027-01-11");
  });

  it("describes recent times", () => {
    const now = new Date("2027-01-01T12:00:00Z");
    expect(formatRelative("2027-01-01T11:59:40Z", now)).toBe("just now");
    expect(formatRelative("2027-01-01T11:15:00Z", now)).toBe("45 min ago");
    expect(formatRelative("2027-01-01T07:00:00Z", now)).toBe("5 h ago");
  });
});
