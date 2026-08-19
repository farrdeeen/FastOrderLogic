// src/chat/postSearch.js
// Ranked matching over the post index, in the browser.
//
// The whole index arrives once when the picker opens — the server has already
// lowercased each post's caption + title + product into `search_text` — so
// typing filters an in-memory array instead of making a request, and needs no
// debounce. Every token must appear (typing narrows, it never resets), but a
// token that lands on a WORD BOUNDARY scores far above one buried mid-word, so
// "ring" ranks a ring post over an earring one instead of treating them alike.
export const POST_RENDER_CAP = 60;

function postTokens(query) {
  return query.toLowerCase().split(/[^0-9a-z]+/).filter(Boolean);
}

function scorePost(post, query, tokens) {
  const caption = (post.caption || "").toLowerCase();
  const hay = post.search_text || caption;
  let score = 0;
  for (const token of tokens) {
    if (!hay.includes(token)) return 0; // token-AND
    const inCaption = caption.includes(token);
    // Tokens come from a [^0-9a-z] split, so they carry no regex metacharacters.
    const onBoundary = new RegExp(`\\b${token}`).test(inCaption ? caption : hay);
    score += (onBoundary ? 20 : 5) * (inCaption ? 1.5 : 1);
  }
  if (caption.includes(query)) score += 100; // the whole phrase, in the caption
  else if (hay.includes(query)) score += 60;
  return score;
}

export function rankPosts(index, rawQuery) {
  const query = rawQuery.trim().toLowerCase();
  const tokens = postTokens(query);
  if (!tokens.length) return index.slice(0, POST_RENDER_CAP);
  return index
    .map((post) => ({ post, score: scorePost(post, query, tokens) }))
    .filter((hit) => hit.score > 0)
    // Array.sort is stable and the server sends newest-first, so posts that
    // score the same stay in recency order.
    .sort((a, b) => b.score - a.score)
    .slice(0, POST_RENDER_CAP)
    .map((hit) => hit.post);
}
