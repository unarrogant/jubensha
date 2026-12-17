import { test } from "node:test";
import assert from "node:assert/strict";
import { acceptsGame, clockText, mergeMessages } from "../src/features/room/roomState.js";

test("the absolute deadline survives background throttling and an extension", () => {
  const end = "2026-12-14T08:05:00Z";
  assert.equal(clockText(end, Date.parse(end) - 300000), "05:00");
  assert.equal(clockText(end, Date.parse(end) - 1234), "00:02");
  assert.equal(clockText(end, Date.parse(end) + 60000), "00:00");
  assert.equal(clockText(null, 0), "--:--");
});

test("stale HTTP responses cannot undo a poll or close a vote", () => {
  const game = { stage_id: "voting", revision: 9, vote_open: true };
  assert.equal(acceptsGame(game, { ...game, revision: 8 }), false);
  assert.equal(acceptsGame(game, { ...game, vote_open: false }), false);
  assert.equal(acceptsGame(game, { ...game, stage_id: "discussion" }), false);
  assert.equal(acceptsGame(game, { ...game, stage_id: "ending", vote_open: false }), true);
});

test("reconnect merges missing history without duplicating push messages", () => {
  const first = { id: "a", created_at: "2026-12-14T08:00:00Z" };
  const last = { id: "b", created_at: "2026-12-14T08:01:00Z" };
  assert.deepEqual(mergeMessages([last], [first, last]), [first, last]);
});
