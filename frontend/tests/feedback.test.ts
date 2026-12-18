// Feedback's pure helpers (src/feedback.ts). Run with `npm test`.
import assert from "node:assert/strict";
import { describe, it } from "node:test";
import { askConsent, routeTemplate } from "../src/feedback.ts";

describe("routeTemplate", () => {
  it("names each page by its template", () => {
    assert.equal(routeTemplate("/"), "people");
    assert.equal(routeTemplate(""), "people");
    assert.equal(routeTemplate("/circle"), "circle");
    assert.equal(routeTemplate("/consume"), "consume");
    assert.equal(routeTemplate("/advisor"), "advisor");
    assert.equal(routeTemplate("/resources"), "resources");
    assert.equal(routeTemplate("/me"), "me");
    assert.equal(routeTemplate("/requests"), "requests");
    assert.equal(routeTemplate("/usage"), "usage");
    assert.equal(routeTemplate("/models"), "models");
    assert.equal(routeTemplate("/settings/"), "settings");
  });

  it("never gives the slug in a person's path", () => {
    assert.equal(routeTemplate("/people/minh-anh"), "person");
    assert.equal(routeTemplate("/people/minh-anh/"), "person");
    assert.equal(routeTemplate("/people/minh-anh/review"), "review");
    for (const path of ["/people/minh-anh", "/people/minh-anh/review", "/people/minh-anh/photos"]) {
      assert.ok(!routeTemplate(path).includes("minh"));
    }
  });

  it("calls anything else other", () => {
    assert.equal(routeTemplate("/people"), "other");
    assert.equal(routeTemplate("/people/a/b/c"), "other");
    assert.equal(routeTemplate("/minh-anh"), "other");
    assert.equal(routeTemplate("/models/extra"), "other");
  });
});

describe("askConsent", () => {
  it("asks only when feedback is on, undecided and nothing covers the app", () => {
    assert.equal(askConsent({ feedback: true }, { consent: null }, false), true);
    assert.equal(askConsent({ feedback: true }, { consent: true }, false), false);
    assert.equal(askConsent({ feedback: true }, { consent: false }, false), false);
    assert.equal(askConsent({ feedback: true }, { consent: null }, true), false); // the model setup is up
    assert.equal(askConsent({ feedback: false }, { consent: null }, false), false);
    assert.equal(askConsent({}, { consent: null }, false), false); // a server from before feedback
    assert.equal(askConsent(undefined, undefined, false), false);
    assert.equal(askConsent({ feedback: true }, undefined, false), false);
  });
});
