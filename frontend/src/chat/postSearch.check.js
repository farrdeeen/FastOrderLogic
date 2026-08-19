// Runnable check for the picker's ranking: `node src/chat/postSearch.check.js`
import assert from "node:assert/strict";
import { rankPosts } from "./postSearch.js";

const post = (id, caption, extra = "") => ({
  id,
  caption,
  search_text: `${caption} ${extra}`.trim().toLowerCase(),
});

// Server order is newest-first; these are deliberately NOT in relevance order.
const index = [
  post("earring", "Gold earring set for daily wear"),
  post("ring", "Ring collection in silver"),
  post("kurta-old", "Festive wear restock", "cotton kurta"),
  post("kurta", "Cotton Kurta in 5 colours"),
];

// A whole-word hit outranks the same letters buried inside another word.
assert.equal(rankPosts(index, "ring")[0].id, "ring");
// …without dropping the buried one, which is still a real match.
assert.deepEqual(rankPosts(index, "ring").map((p) => p.id), ["ring", "earring"]);

// A caption hit outranks a hit that only lives in the title/product text.
assert.equal(rankPosts(index, "kurta")[0].id, "kurta");

// Every token must appear: typing more words narrows, never widens.
assert.deepEqual(rankPosts(index, "cotton kurta").map((p) => p.id), ["kurta", "kurta-old"]);
assert.deepEqual(rankPosts(index, "kurta earring"), []);

// Half-typed words already match, which is what makes it feel live.
assert.equal(rankPosts(index, "kurt")[0].id, "kurta");

// Case and punctuation are noise.
assert.equal(rankPosts(index, "  COTTON, kurta ")[0].id, "kurta");

// No query means the index as it arrived — recency order, untouched.
assert.deepEqual(rankPosts(index, "").map((p) => p.id), index.map((p) => p.id));

// Equal scores keep the server's recency order (stable sort).
const tied = [post("new", "Silk saree"), post("old", "Silk saree")];
assert.deepEqual(rankPosts(tied, "silk saree").map((p) => p.id), ["new", "old"]);

console.log("postSearch: all ok");
