// Follow-up dates and Google Calendar links (src/followUp.ts). Run with `npm test`.
import assert from "node:assert/strict";
import { describe, it } from "node:test";
import {
  addDays,
  addMonths,
  daysBetween,
  describeDue,
  endTime,
  eventDates,
  eventTitle,
  type FollowUpFields,
  googleCalendarUrl,
  namesPerson,
  quickDates,
} from "../src/followUp.ts";

const checkIn = (extra: Partial<FollowUpFields> = {}): FollowUpFields => ({
  kind: "check-in",
  title: "Coffee with Linh",
  date: "2026-12-05",
  start: "10:00",
  end: "10:30",
  note: "",
  ...extra,
});

describe("dates", () => {
  it("adds days and months on the calendar, across months and leap years", () => {
    assert.equal(addDays("2026-12-30", 3), "2027-01-02");
    assert.equal(addDays("2026-03-29", 1), "2026-03-30"); // a DST change in Europe
    assert.equal(addMonths("2026-01-31", 1), "2026-02-28");
    assert.equal(addMonths("2028-01-31", 1), "2028-02-29");
    assert.equal(addMonths("2026-12-15", 1), "2027-01-15");
    assert.equal(daysBetween("2026-12-30", "2027-01-02"), 3);
    assert.equal(daysBetween("2026-12-05", "2026-12-01"), -4);
  });

  it("offers quick dates from today", () => {
    assert.deepEqual(quickDates("2026-11-30"), [
      { label: "Tomorrow", date: "2026-12-01" },
      { label: "In 3 days", date: "2026-12-03" },
      { label: "Next week", date: "2026-12-07" },
      { label: "In 2 weeks", date: "2026-12-14" },
      { label: "Next month", date: "2026-12-30" },
    ]);
  });

  it("ends a check-in on the same day or not at all", () => {
    assert.equal(endTime("10:00", 90), "11:30");
    assert.equal(endTime("23:30", 30), null);
  });

  it("says when a follow-up is due", () => {
    const today = "2026-11-30";
    const due = (date: string | null, extra = {}) => describeDue({ date, start: null, end: null, ...extra }, today, "en-GB");
    assert.deepEqual(due("2026-12-05", { start: "10:00", end: "10:30" }), {
      date: "Sat 5 Dec",
      time: "10:00–10:30",
      relative: "in 5 days",
      short: "Sat 5 Dec",
      overdue: false,
      days: 5,
    });
    assert.equal(due("2026-11-30").short, "Today");
    assert.equal(due("2026-12-01").short, "Tomorrow");
    assert.equal(due("2026-12-28").relative, "in 4 weeks");
    assert.match(due("2027-03-01").date, /^Mon,? 1 Mar 2027$/); // another year: with the year
    assert.equal(due("2027-03-01").relative, "in 3 months");
    const late = due("2026-11-27");
    assert.equal(late.relative, "3 days overdue");
    assert.equal(late.short, "Overdue");
    assert.ok(late.overdue);
    assert.equal(due("2026-11-29", { done: true }).relative, "yesterday");
    assert.equal(due("2026-11-29", { done: true }).overdue, false);
    assert.equal(due(null).date, "No date");
  });
});

describe("calendar events", () => {
  it("knows when a title already names the person", () => {
    assert.ok(namesPerson("Coffee with Linh", "Linh Tran"));
    assert.ok(namesPerson("Cà phê với Lan", "Nguyễn Thị Lan"));
    assert.ok(namesPerson("Call bé na", "Trương Bảo Ngọc", ["Bé Na"]));
    assert.ok(!namesPerson("Ôn thi", "Nguyễn Thị Lan")); // a middle name alone is an ordinary word
    assert.ok(!namesPerson("Coffee", "Linh Tran"));
  });

  it("titles the event so it says who it is with", () => {
    assert.equal(eventTitle(checkIn(), "Linh Tran"), "Coffee with Linh");
    assert.equal(eventTitle(checkIn({ title: " Coffee " }), "Linh Tran"), "Coffee · Linh Tran");
    assert.equal(eventTitle({ kind: "promise", title: "Send the book" }, "Linh Tran"), "Promise to Linh Tran: Send the book");
    assert.equal(eventTitle({ kind: "promise", title: "Send Linh the book" }, "Linh Tran"), "Promise: Send Linh the book");
  });

  it("writes Google's dates: local times, all-day ends the next day", () => {
    assert.equal(eventDates(checkIn()), "20261205T100000/20261205T103000");
    assert.equal(eventDates(checkIn({ end: null })), "20261205T100000/20261205T103000"); // 30 min
    assert.equal(eventDates({ kind: "promise", date: "2026-12-31", start: "23:50", end: null }), "20261231T235000/20270101T000500");
    assert.equal(eventDates(checkIn({ start: null, end: null, date: "2026-12-31" })), "20261231/20270101");
  });

  it("fills in Google Calendar's new-event page", () => {
    const url = new URL(
      googleCalendarUrl(
        checkIn({ note: "Ask about the new job & the move" }),
        { name: "Linh Tran", profileUrl: "http://localhost:5173/people/linh-tran", guest: "linh@example.com" },
        "Asia/Ho_Chi_Minh",
      ),
    );
    assert.equal(url.origin + url.pathname, "https://calendar.google.com/calendar/render");
    assert.equal(url.search.includes("+"), false); // spaces as %20
    assert.deepEqual(Object.fromEntries(url.searchParams), {
      action: "TEMPLATE",
      text: "Coffee with Linh",
      dates: "20261205T100000/20261205T103000",
      ctz: "Asia/Ho_Chi_Minh",
      details: "Ask about the new job & the move\n\nLinh Tran in Shōgai: http://localhost:5173/people/linh-tran",
      add: "linh@example.com",
    });
  });

  it("invites no one to a promise and sends no time zone for all-day events", () => {
    const url = new URL(
      googleCalendarUrl(
        { kind: "promise", title: "Send the book", date: "2026-12-10", start: null, end: null, note: "" },
        { name: "Linh Tran", guest: "linh@example.com" },
        "Asia/Ho_Chi_Minh",
      ),
    );
    assert.deepEqual(Object.fromEntries(url.searchParams), {
      action: "TEMPLATE",
      text: "Promise to Linh Tran: Send the book",
      dates: "20261210/20261211",
    });
  });
});
