import assert from "node:assert/strict";
import test from "node:test";
import worker, { firstLink, quotedDraft } from "../relay/worker.js";

const ENV = { GITHUB_TOKEN: "gh-token", GITHUB_REPO: "owner/repo", TELEGRAM_CHAT_ID: "123", WEBHOOK_SECRET: "s3cret" };

async function send(update, { secret = "s3cret", github = 204, env = ENV } = {}) {
  const calls = [];
  const realFetch = globalThis.fetch;
  globalThis.fetch = async (url, init) => {
    calls.push({ url, auth: init.headers.Authorization, body: JSON.parse(init.body) });
    return new Response(null, { status: github });
  };
  try {
    const response = await worker.fetch(new Request("https://relay.test/", {
      method: "POST", headers: { "X-Telegram-Bot-Api-Secret-Token": secret }, body: JSON.stringify(update),
    }), env);
    const text = await response.text();
    return { status: response.status, reply: text.startsWith("{") ? JSON.parse(text) : null, calls };
  } finally {
    globalThis.fetch = realFetch;
  }
}

const message = (text, extra = {}) => ({ update_id: 1, message: { message_id: 9, chat: { id: 123 }, text, ...extra } });
const button = (data) => ({
  update_id: 77, callback_query: { id: "cb1", data, from: { id: 123 }, message: { chat: { id: 123 } } },
});

test("a link starts the detail-pack workflow and is acknowledged at once", async () => {
  const { status, reply, calls } = await send(message("look https://lab.test/post?a=1 nice"));
  assert.equal(status, 200);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, "https://api.github.com/repos/owner/repo/actions/workflows/telegram.yml/dispatches");
  assert.equal(calls[0].auth, "Bearer gh-token");
  assert.deepEqual(calls[0].body, { ref: "main", inputs: { url: "https://lab.test/post?a=1" } });
  assert.equal(reply.method, "sendMessage");
  assert.equal(reply.chat_id, 123);
  assert.equal(reply.reply_parameters.message_id, 9);
  assert.match(reply.text, /^⏳/);
});

test("links are found in hidden links, captions and bare domains", () => {
  assert.equal(firstLink({ text: "read this", entities: [{ type: "text_link", offset: 0, length: 4, url: "https://a.test/x" }] }),
    "https://a.test/x");
  assert.equal(firstLink({ caption: "pic https://b.test/y", caption_entities: [{ type: "url", offset: 4, length: 16 }] }),
    "https://b.test/y");
  assert.equal(firstLink({ text: "c.test/z", entities: [{ type: "url", offset: 0, length: 8 }] }), "https://c.test/z");
  assert.equal(firstLink({ text: "no link here" }), "");
});

test("a message without a link gets help and starts nothing", async () => {
  const { reply, calls } = await send(message("/start"));
  assert.equal(calls.length, 0);
  assert.match(reply.text, /article link/);
});

test("other chats and wrong secrets are ignored", async () => {
  const stranger = await send(message("https://lab.test/post", { chat: { id: 999 } }));
  assert.deepEqual([stranger.status, stranger.reply, stranger.calls.length], [200, null, 0]);
  const forged = await send(message("https://lab.test/post"), { secret: "guess" });
  assert.deepEqual([forged.status, forged.calls.length], [403, 0]);
  const unset = await send(message("https://lab.test/post"), { secret: "", env: { ...ENV, WEBHOOK_SECRET: "" } });
  assert.equal(unset.status, 403);
});

test("a GitHub failure is reported in the chat", async () => {
  const { status, reply } = await send(message("https://lab.test/post"), { github: 401 });
  assert.equal(status, 200);
  assert.match(reply.text, /401/);
});

test("a leftover button press is answered and starts nothing", async () => {
  const { reply, calls } = await send(button("old-button"));
  assert.equal(calls.length, 0);
  assert.deepEqual([reply.method, reply.callback_query_id], ["answerCallbackQuery", "cb1"]);
});

const KEY = "0123456789abcdef";
const draftButtons = () => [
  [{ text: "🤖 Queue A", callback_data: `xa:${KEY}:A` }, { text: "🤖 Queue B", callback_data: `xa:${KEY}:B` }],
  [{ text: "✅ Post A on X", url: "https://x.com/intent/tweet?text=a" }],
  [{ text: "📖 Read article", url: "https://lab.test/post" }],
];
const tap = (data, keyboard = draftButtons(), chat = 123) => ({
  update_id: 78, callback_query: { id: "cb2", data, from: { id: 123 },
    message: { message_id: 55, chat: { id: chat }, reply_markup: { inline_keyboard: keyboard } } },
});

test("Queue starts the X poster and swaps its row for Undo", async () => {
  const { reply, calls } = await send(tap(`xa:${KEY}:B`));
  assert.equal(calls[0].url, "https://api.github.com/repos/owner/repo/actions/workflows/x_post.yml/dispatches");
  assert.deepEqual(calls[0].body.inputs, { action: "approve", key: KEY, choice: "B", message_id: "55" });
  assert.deepEqual([reply.method, reply.chat_id, reply.message_id], ["editMessageReplyMarkup", 123, 55]);
  const rows = reply.reply_markup.inline_keyboard;
  assert.deepEqual(rows[0], [{ text: "⏳ Queued B for X · tap to undo", callback_data: `xc:${KEY}:AB` }]);
  assert.deepEqual(rows.slice(1), draftButtons().slice(1));   // Post on X and Read article stay
});

test("Undo takes it back and brings the Queue buttons back", async () => {
  const queued = [[{ text: "⏳", callback_data: `xc:${KEY}:AB` }], ...draftButtons().slice(1)];
  const { reply, calls } = await send(tap(`xc:${KEY}:AB`, queued));
  assert.deepEqual(calls[0].body.inputs, { action: "cancel", key: KEY, choice: "", message_id: "55" });
  assert.deepEqual(reply.reply_markup.inline_keyboard, draftButtons());
});

test("a failed Queue keeps the buttons and says so", async () => {
  const { reply } = await send(tap(`xa:${KEY}:A`), { github: 403 });
  assert.equal(reply.method, "answerCallbackQuery");
  assert.equal(reply.show_alert, true);
  assert.match(reply.text, /403/);
});

test("Queue taps from other chats or with bad data start nothing", async () => {
  const stranger = await send(tap(`xa:${KEY}:A`, draftButtons(), 999));
  assert.deepEqual([stranger.reply, stranger.calls.length], [null, 0]);
  for (const data of [`xa:${KEY}:Z`, "xa:nothex:A", `xa:${KEY}:A;x`]) {
    const { reply, calls } = await send(tap(data));
    assert.equal(calls.length, 0);
    assert.equal(reply.method, "answerCallbackQuery");
  }
});

test("an old message without buttons is queued and only answered", async () => {
  const { reply, calls } = await send(tap(`xa:${KEY}:A`, []));
  assert.equal(calls.length, 1);
  assert.equal(reply.method, "answerCallbackQuery");
});

test("in a What's hot message only the tapped topic's Queue row changes", async () => {
  const SECOND = "fedcba9876543210";
  const keyboard = [
    [{ text: "🤖 Queue A", callback_data: `xa:${KEY}:A` }, { text: "🤖 Queue B", callback_data: `xa:${KEY}:B` }],
    [{ text: "✅ Post 1A on X", url: "https://x.com/intent/tweet?text=1a" }],
    [{ text: "🤖 Queue A", callback_data: `xa:${SECOND}:A` }, { text: "🤖 Queue B", callback_data: `xa:${SECOND}:B` },
      { text: "🤖 Queue C", callback_data: `xa:${SECOND}:C` }],
    [{ text: "✅ Post 2A on X", url: "https://x.com/intent/tweet?text=2a" }],
  ];
  const { reply, calls } = await send(tap(`xa:${SECOND}:C`, keyboard));
  assert.deepEqual(calls[0].body.inputs, { action: "approve", key: SECOND, choice: "C", message_id: "55" });
  const rows = reply.reply_markup.inline_keyboard;
  assert.deepEqual(rows[2], [{ text: "⏳ Queued C for X · tap to undo", callback_data: `xc:${SECOND}:ABC` }]);
  assert.deepEqual([rows[0], rows[1], rows[3]], [keyboard[0], keyboard[1], keyboard[3]]);
  const undone = await send(tap(`xc:${SECOND}:ABC`, rows));
  assert.deepEqual(undone.reply.reply_markup.inline_keyboard, keyboard);
});

test("numbered Queue buttons of a Takes message work like lettered ones", async () => {
  const keyboard = [[{ text: "🤖 Queue 1", callback_data: `xa:${KEY}:1` }, { text: "🤖 Queue 2", callback_data: `xa:${KEY}:2` }]];
  const { reply, calls } = await send(tap(`xa:${KEY}:2`, keyboard));
  assert.equal(calls[0].body.inputs.choice, "2");
  assert.deepEqual(reply.reply_markup.inline_keyboard[0], [{ text: "⏳ Queued 2 for X · tap to undo", callback_data: `xc:${KEY}:12` }]);
  const undone = await send(tap(`xc:${KEY}:12`, reply.reply_markup.inline_keyboard));
  assert.deepEqual(undone.reply.reply_markup.inline_keyboard, keyboard);
});

// Queueing by replying with a take's letter (from the notification's Reply button).
const pick = (text, extra = {}) => message(text, { date: 1765000000, ...extra });

test("a bare letter queues the newest news draft before the reply", async () => {
  const { reply, calls } = await send(pick(" b "));
  assert.equal(calls[0].url, "https://api.github.com/repos/owner/repo/actions/workflows/x_post.yml/dispatches");
  assert.deepEqual(calls[0].body.inputs,
    { action: "approve", key: "latest", choice: "B", message_id: "", sent_at: "1765000000" });
  assert.equal(reply.method, "sendMessage");
  assert.match(reply.text, /^⏳ Queueing B for X/);
});

test("a letter quoting a draft queues that draft", async () => {
  const quoted = { message_id: 55, date: 1764990000, reply_markup: { inline_keyboard: draftButtons() } };
  const { calls } = await send(pick("A", { reply_to_message: quoted }));
  assert.deepEqual(calls[0].body.inputs,
    { action: "approve", key: KEY, choice: "A", message_id: "55", sent_at: "1764990000" });
});

test("a quoted message without buttons is looked up by its own time", async () => {
  const { calls } = await send(pick("N", { reply_to_message: { message_id: 50, date: 1764980000 } }));
  assert.deepEqual(calls[0].body.inputs,
    { action: "approve", key: "latest", choice: "N", message_id: "", sent_at: "1764980000" });
});

test("letters a draft doesn't have, numbers without a quote and What's hot are refused", async () => {
  const quoted = { message_id: 55, date: 1, reply_markup: { inline_keyboard: draftButtons() } };
  const missing = await send(pick("C", { reply_to_message: quoted }));
  assert.deepEqual([missing.calls.length, /no C/.test(missing.reply.text)], [0, true]);
  const number = await send(pick("2"));
  assert.deepEqual([number.calls.length, /swipe/.test(number.reply.text)], [0, true]);
  const hot = { message_id: 56, date: 1, reply_markup: { inline_keyboard: [
    [{ text: "🤖 Queue A", callback_data: `xa:${KEY}:A` }], [{ text: "🤖 Queue A", callback_data: "xa:fedcba9876543210:A" }]] } };
  const several = await send(pick("A", { reply_to_message: hot }));
  assert.deepEqual([several.calls.length, /several topics/.test(several.reply.text)], [0, true]);
});

test("only a lone letter is a pick; other chats and GitHub failures are handled", async () => {
  for (const text of ["ab", "A B", "Z", "hello"]) {
    const { calls, reply } = await send(pick(text));
    assert.equal(calls.length, 0);
    assert.match(reply.text, /article link/);
  }
  const stranger = await send(pick("A", { chat: { id: 999 } }));
  assert.deepEqual([stranger.reply, stranger.calls.length], [null, 0]);
  const failed = await send(pick("A"), { github: 401 });
  assert.match(failed.reply.text, /Not queued.*401/);
});

test("quotedDraft reads the key and letters from Queue or Undo buttons", () => {
  assert.deepEqual(quotedDraft({ reply_markup: { inline_keyboard: draftButtons() } }), { key: KEY, letters: "AB" });
  assert.deepEqual(quotedDraft({ reply_markup: { inline_keyboard: [[{ text: "⏳", callback_data: `xc:${KEY}:ABC` }]] } }),
    { key: KEY, letters: "ABC" });
  assert.equal(quotedDraft({ text: "no buttons" }), null);
  assert.equal(quotedDraft(undefined), null);
});
